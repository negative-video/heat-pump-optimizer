"""Twin ledger: day accumulation, per-day twin results and every twin statistic.

Pure Python, no Home Assistant imports. Design of record:
``docs/internal/TWIN_STATS_SPEC.md`` sections 3, 5 and 8.

The coordinator feeds ``record_cycle`` once per update. When the local date
changes the finished ``DayInputs`` comes back, and ``close_day`` folds it into
the twin house fit, simulates every arm with the model of the other fold,
classifies aux and stores a compact per-day record. All statistics read those
records. Nothing here changes control or feeds the lifetime savings ledger.

A caution on the reference figure in heating season (section 5.2): earlier
simulation work on this house found the sign of the night setback's effect is
not robust (between -8% and +13% of winter kWh across model variants), because
deep recoveries pull in strip heat. It is the least certain number here; the
band exists for that reason.
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta, tzinfo
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

from ..dashboard_archive import fit_runtime_to_weather
from ..engine.moving_air import AirTracker, MovingAir, blown
from ..engine.start_timing import StartWatch
from ..engine.twin import (
    DEFAULT_REFERENCE_COOL_F,
    DEFAULT_REFERENCE_HEAT_F,
    LATER_STEP_MINUTES,
    SETBACK_DEPTHS,
    STEP_MINUTES,
    DayInputs,
    DayResult,
    RunTracker,
    StageClock,
    Watts,
    append_row,
    arm_schedules,
    build_typical_schedule,
    can_simulate,
    classify_aux,
    comfort_miss_hours,
    depth_schedule,
    early_pace,
    early_starts,
    energy_kwh,
    hourly_kwh,
    later_schedule,
    learn_preheat,
    replay_schedule,
    resolve_watts,
    run_scenario,
    setback_program,
    setpoint_row,
    typical_slots,
    weighted_mean,
)
from ..engine.twin_house import HouseModel, TwinFit, carry_stored, follow, hour_value, stored_at_start

# ── Tunables (section 5) ─────────────────────────────────────────────

WINDOW_DAYS = 30
INPUTS_KEEP_DAYS = 60
RESULTS_KEEP_DAYS = 800
DAILY_DAYS = 60
VALID_COVERED_MIN = 1200
VALID_OUTDOOR_FRAC = 0.8

GRADE_MIN_DAYS = 7
GRADE_IDLE_KWH = 10.0
GRADE_GOOD_GAIN = 0.10
GRADE_GOOD_ERROR = 0.20
GRADE_FAIR_GAIN = 0.25
GRADE_FAIR_ERROR = 0.35
AUX_GAIN_MIN_H = 2.0
# Strip hours swing by half from one day to the next even in a twin that has the
# winter right, so they are judged over this many days with strips, real or simulated.
AUX_GAIN_MIN_DAYS = 10
AUX_DAY_MIN_H = 0.05  # less than this is not a day with strips
TRUSTED_GRADES = ("good", "fair")

GAIN_CLAMP = (0.67, 1.5)
BAND_MIN = 0.10
BAND_MAX = 0.50

DEGREE_FIT_DAYS = 120
DEGREE_BIN_F = 5
DEGREE_MIN_BIN_DAYS = 2
K_MIN_DAYS = 10
K_MIN_R2 = 0.5
# A degree over a month: the mean of the last WINDOW_DAYS days, times this.
MONTH_DAYS = 30
DEGREE_MONTH_MIN_DAYS = 7

# Setback depth: the stored days it is run over, and the fewest that count.
DEPTH_DAYS = 21
DEPTH_MIN_DAYS = 7
# What-ifs: how much further down the strip lockout is tried.
WHATIF_STRIP_CUT_F = 5.0
HEAT_BALANCE_RANGE = range(45, 71)
COOL_BALANCE_RANGE = range(60, 81)

WATTS_WINDOW_DAYS = 30
_SUM_KEYS = ("heat_wh", "heat_h", "cool_wh", "cool_h")
CYCLE_MAX_GAP_MIN = 15.0
# Season to date counts from this month (July 1: a whole winter, then a
# whole summer up to the next July).
SEASON_START_MONTH = 7

YOY_MIN_DAYS = 10
YOY_MIN_PRIOR = 20
YOY_PRIOR_MIN_AGE = 300
YOY_PRIOR_MAX_AGE = 430
YOY_MIN_R2 = 0.6
YOY_D_RANGE = range(0, 21)

# Checkpoints: the old-house arm a new-era day carries, and when the change
# since a checkpoint counts as settled.
BEFORE_KEY = "before"
ERA_MIN_DAYS = 14
# A checkpoint entered late leaves days of the new house inside the old
# house's model. Past this many, that model is not used for the comparison.
ERA_MAX_MIXED_DAYS = 7
OLD_MODEL_KEY = "old_model"
_BASE_ATTRS = ("heat_differential", "cool_differential", "heat_balance_point", "rated_power_watts", "aux_power_watts")
ERA_BAND_MIN = 0.05
ERA_BAND_UNKNOWN = 0.35
ERA_RANGE_MARGIN_F = 3.0

ARM_ORDER = ("reference", "schedule", "plan", "warmer", "setback", "replay")
ARM_LABELS = {
    "replay": "Twin, your setpoints",
    "reference": "Holding the reference",
    "warmer": "1° warmer",
    "setback": "1° cooler",
    "plan": "Optimizer plan",
    "schedule": "Your usual schedule",
}
ARM_SHORT = {
    "replay": "Twin",
    "reference": "Hold ref",
    "warmer": "+1°",
    "setback": "-1°",
    "plan": "Plan",
    "schedule": "Schedule",
}


def _arm_label(key: str, cooling: bool, ref_heat: float, ref_cool: float, short: bool = False) -> str:
    # "warmer" is a degree more comfort and "setback" a degree less, so in
    # cooling season their words swap. The degree is the user's own unit.
    if cooling and key in ("warmer", "setback") and not short:
        return "1° cooler" if key == "warmer" else "1° warmer"
    if key == "reference":
        ref = ref_cool if cooling else ref_heat
        return f"Hold {ref:g}" if short else f"Holding {ref:g} F"
    return (ARM_SHORT if short else ARM_LABELS)[key]


SCHEMA_VERSION = 2

_LOGGER = logging.getLogger(__name__)
# Bumped when the house model or the simulated thermostat's strip or early start logic changes, so stored days run again.
RULE_VERSION = 6


def _r(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(float(value), digits)


# ── Live day accumulation (section 3.1) ──────────────────────────────


class _LiveDay:
    """One local day being accumulated from coordinator cycles."""

    def __init__(self, local_date: date, tz: tzinfo) -> None:
        midnight = datetime(local_date.year, local_date.month, local_date.day, tzinfo=tz)
        nxt = local_date + timedelta(days=1)
        next_midnight = datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz)
        self.date = local_date.isoformat()
        self.start = midnight.astimezone(UTC)
        self.hours = max(1, round((next_midnight.astimezone(UTC) - self.start).total_seconds() / 3600))
        n = self.hours
        self.out_sum = [0.0] * n
        self.out_n = [0] * n
        self.in_sum = [0.0] * n
        self.in_n = [0] * n
        self.off_sum = [0.0] * n
        self.off_n = [0] * n
        self.co2_sum = [0.0] * n
        self.co2_n = [0] * n
        self.price_sum = [0.0] * n
        self.price_n = [0] * n
        self.wh = [0.0] * n
        self.wh_any = [False] * n
        self.cloud_sum = [0.0] * n
        self.cloud_n = [0] * n
        self.hum_sum = [0.0] * n
        self.hum_n = [0] * n
        self.sun_up: list[bool | None] = [None] * n
        self.sun_dist = [99.0] * n
        self.top: list[float | None] = [None] * n
        self.air_top: list[list[float] | None] = [None] * n
        self.air_end: list[float] | None = None
        self.heat = [0.0] * n
        self.cool = [0.0] * n
        self.aux = [0.0] * n
        self.alone = [0.0] * n
        self.setpoints: list[list] = []
        self.plan: list[list] = []
        self.indoor_start: float | None = None
        self.covered = 0.0
        self.controlled = 0.0
        self.metered_wh = 0.0
        self.metered_any = False
        # Compressor-on, aux-off cycles with a real power reading (3.4).
        self.watt = {"heat_wh": 0.0, "heat_h": 0.0, "cool_wh": 0.0, "cool_h": 0.0}
        self.aux_runs: list[list] = []
        self.run: list | None = None  # [start, end, out_sum, out_n, comp_before, gap, staged]
        self.runs = RunTracker()
        self.air = AirTracker()

    def add(
        self,
        now: datetime,
        dt: float,
        *,
        indoor: float | None,
        outdoor: float | None,
        mode: str,
        offset: float | None = None,
        co2: float | None = None,
        price: float | None = None,
        heat_sp: float | None,
        cool_sp: float | None,
        action: str | None,
        aux_active: bool,
        power_watts: float | None,
        power_measured: bool,
        controlled: bool,
        cloud: float | None,
        sun_elevation: float | None,
        plan: tuple | None,
        heat_run_min: float,
        humidity: float | None = None,
        air_top: list[float] | None = None,
        locked_out: bool = False,
        staged_min: float | None = None,
    ) -> None:
        minute = (now - self.start).total_seconds() / 60.0
        h = int(minute // 60)
        if h < 0 or h >= self.hours:
            return
        self.covered += dt
        if controlled:
            self.controlled += dt
        if indoor is not None:
            if self.indoor_start is None:
                self.indoor_start = indoor
            self.in_sum[h] += indoor
            self.in_n[h] += 1
            if self.top[h] is None and minute - h * 60 < STEP_MINUTES:
                self.top[h] = indoor
                self.air_top[h] = air_top
        if offset is not None:
            self.off_sum[h] += offset
            self.off_n[h] += 1
        if co2 is not None:
            self.co2_sum[h] += co2
            self.co2_n[h] += 1
        if price is not None:
            self.price_sum[h] += price
            self.price_n[h] += 1
        if outdoor is not None:
            self.out_sum[h] += outdoor
            self.out_n[h] += 1
        if cloud is not None:
            self.cloud_sum[h] += cloud
            self.cloud_n[h] += 1
        if humidity is not None:
            self.hum_sum[h] += humidity
            self.hum_n[h] += 1
        if sun_elevation is not None:
            dist = abs(minute - h * 60 - 30)
            if dist < self.sun_dist[h]:
                self.sun_dist[h] = dist
                self.sun_up[h] = sun_elevation > 0

        heating = action == "heating" or (aux_active and action != "cooling")
        self.runs.note(
            dt,
            heating=action == "heating",
            cooling=action == "cooling",
            aux=aux_active,
            reading=None if indoor is None else indoor + (offset or 0.0),
            heat_sp=heat_sp if mode in ("heat", "heat_cool") else None,
            cool_sp=cool_sp if mode in ("cool", "heat_cool") else None,
            outdoor=outdoor,
        )
        self.air.note(dt, action=action, aux=aux_active, reading=indoor, outdoor=outdoor)
        if heating:
            self.heat[h] += dt
        elif action == "cooling":
            self.cool[h] += dt
        if aux_active:
            self.aux[h] += dt
            if locked_out and heating:
                self.alone[h] += dt
            if self.run is not None and minute - self.run[1] <= dt + 1e-6:
                self.run[1] = minute + dt
            else:
                self._close_run()
                # How far below its heat setpoint the thermostat read when strips came on.
                gap = None
                if heat_sp is not None and indoor is not None and mode in ("heat", "heat_cool"):
                    gap = round(heat_sp - (indoor + (offset or 0.0)), 2)
                self.run = [minute, minute + dt, 0.0, 0, heat_run_min, gap, staged_min]
            if outdoor is not None:
                self.run[2] += outdoor
                self.run[3] += 1
        else:
            self._close_run()

        if power_measured and power_watts is not None:
            self.metered_any = True
            self.metered_wh += power_watts * dt / 60.0
            self.wh[h] += power_watts * dt / 60.0
            self.wh_any[h] = True
            if not aux_active and action in ("heating", "cooling"):
                key = "heat" if action == "heating" else "cool"
                self.watt[f"{key}_wh"] += power_watts * dt / 60.0
                self.watt[f"{key}_h"] += dt / 60.0

        single = cool_sp if mode == "cool" else heat_sp
        m, hsp, csp = setpoint_row(mode, single, heat_sp, cool_sp)
        append_row(self.setpoints, int(round(minute)), m, hsp, csp)
        if plan is not None:
            pm, phsp, pcsp = plan
            append_row(self.plan, int(round(minute)), pm, phsp, pcsp)

    def _close_run(self) -> None:
        if self.run is None:
            return
        self.aux_runs.append(self._run_row(self.run))
        self.run = None

    @staticmethod
    def _run_row(run: list) -> list:
        """``[start_minute, end_minute, mean_outdoor, comp_before_min, gap_f, staged_min]``."""
        start, end, osum, on, comp_before, gap, *rest = run
        staged = rest[0] if rest else None  # a run left open by an earlier version has none
        row = [int(round(start)), int(round(end)), round(osum / on, 2) if on else None, round(comp_before, 1), gap]
        return [*row, None if staged is None else round(staged, 1)]

    def finish(self, hours: int | None = None) -> DayInputs:
        """The day as ``DayInputs``; ``hours`` truncates it (today so far)."""
        runs = list(self.aux_runs)
        if self.run is not None:
            runs.append(self._run_row(self.run))
        n = self.hours if hours is None else max(1, min(hours, self.hours))
        minutes = n * 60
        return DayInputs(
            date=self.date,
            start_utc=self.start.isoformat(),
            hours=n,
            outdoor=[round(self.out_sum[h] / self.out_n[h], 2) if self.out_n[h] else None for h in range(n)],
            cloud=[round(self.cloud_sum[h] / self.cloud_n[h], 3) if self.cloud_n[h] else None for h in range(n)],
            sun_up=self.sun_up[:n],
            indoor_start=self.indoor_start,
            indoor=[round(self.in_sum[h] / self.in_n[h], 2) if self.in_n[h] else None for h in range(n)],
            setpoints=[list(r) for r in self.setpoints if r[0] < minutes] or [list(r) for r in self.setpoints[:1]],
            plan=[list(r) for r in self.plan if r[0] < minutes],
            heat_min=[round(v, 2) for v in self.heat[:n]],
            cool_min=[round(v, 2) for v in self.cool[:n]],
            aux_min=[round(v, 2) for v in self.aux[:n]],
            alone_min=[round(v, 2) for v in self.alone[:n]] if any(self.alone[:n]) else [],
            aux_runs=[r for r in runs if r[0] < minutes],
            controlled=round(self.controlled / self.covered, 3) if self.covered else 0.0,
            covered_min=round(self.covered, 1),
            metered_kwh=round(self.metered_wh / 1000.0, 3) if self.metered_any else None,
            source="live",
            heat_runs=(
                self.runs.finish() | self.air.finish() if hours is None else self.runs.snapshot() | self.air.snapshot()
            ),
            indoor_top=self.top[:n],
            air_top=[*self.air_top[:n], self.air_end],
            offset=[round(self.off_sum[h] / self.off_n[h], 2) if self.off_n[h] else None for h in range(n)],
            co2=[round(self.co2_sum[h] / self.co2_n[h], 1) if self.co2_n[h] else None for h in range(n)],
            price=[round(self.price_sum[h] / self.price_n[h], 5) if self.price_n[h] else None for h in range(n)],
            metered_wh=[round(self.wh[h], 1) if self.wh_any[h] else None for h in range(n)],
            humidity=(
                [round(self.hum_sum[h] / self.hum_n[h], 1) if self.hum_n[h] else None for h in range(n)]
                if any(self.hum_n[:n])
                else []
            ),
        )

    def to_dict(self) -> dict:
        d = {k: v for k, v in self.__dict__.items() if k not in ("start", "runs", "air")}
        d["start"] = self.start.isoformat()
        d["runs"] = self.runs.to_dict()
        d["air"] = self.air.to_dict()
        return d

    @classmethod
    def from_dict(cls, data: dict, tz: tzinfo) -> _LiveDay:
        out = cls(date.fromisoformat(data["date"]), tz)
        for k, v in data.items():
            if k in ("date", "start", "hours"):
                continue
            if k == "runs":
                out.runs = RunTracker.from_dict(v)
                continue
            if k == "air":
                out.air = AirTracker.from_dict(v)
                continue
            if hasattr(out, k):
                setattr(out, k, v)
        return out


# ── Fitted watts for one day ─────────────────────────────────────────


def fitted_watts(
    power_fit: Any, inputs: DayInputs | None, outdoor_mean: float | None = None
) -> tuple[float | None, float | None, float | None]:
    """``(heat, cool, strip)`` watts from the whole-home meter fit for one day.

    The compressor's draw moves with outdoor temperature, so a day's figure
    is weighted by the hours it actually ran in. A day with no runtime in a
    mode (its arms may still have some) takes the draw at its mean outdoor
    temperature. All None without a fit.
    """
    if power_fit is None:
        return None, None, None
    if inputs is not None and outdoor_mean is None:
        outdoor_mean = inputs.outdoor_mean
    out: list[float | None] = []
    for mode in ("heat", "cool"):
        minutes = (inputs.heat_min if mode == "heat" else inputs.cool_min) if inputs is not None else []
        if any(m > 0 for m in minutes):
            out.append(power_fit.day_watts(mode, minutes, inputs.outdoor))
        else:
            at_mean = power_fit.watts(mode, outdoor_mean) if outdoor_mean is not None else None
            out.append(at_mean if at_mean is not None else power_fit.watts(mode, None))
    return out[0], out[1], power_fit.strip_watts


def _watts_dict(watts: Watts) -> dict:
    return {
        "heat": round(watts.heat, 1),
        "cool": round(watts.cool, 1),
        "aux": round(watts.aux, 1),
        "heat_source": watts.heat_source,
        "cool_source": watts.cool_source,
        "aux_source": watts.aux_source,
    }


# ── Per-day record helpers ───────────────────────────────────────────


def _watts_of(rec: dict) -> Watts:
    w = rec.get("watts") or {}
    return Watts(
        float(w.get("heat", 3500.0)),
        float(w.get("cool", 3500.0)),
        float(w.get("aux", 10000.0)),
        w.get("heat_source", "rated"),
        w.get("cool_source", "rated"),
        w.get("aux_source", "assumed"),
    )


def actual_e(rec: dict, watts: Watts | None = None) -> float:
    a = rec["actual"]
    return energy_kwh(a["heat_h"], a["cool_h"], a["aux_h"], watts or _watts_of(rec))


def arm_e(rec: dict, arm: str, watts: Watts | None = None) -> float | None:
    r = rec.get("arms", {}).get(arm)
    if r is None:
        return None
    return energy_kwh(r["heat_h"], r["cool_h"], r["aux_h"], watts or _watts_of(rec))


def _add_priced(
    total: float | None, rec: dict, arm: str, e_arm: float, e_replay: float, gc: float, key: str, fallback: float | None
) -> float | None:
    """Add one day's gain-corrected difference in money (or grams) to ``total``; None once any day lacks a price."""
    if total is None:
        return None
    p_arm = rec["arms"][arm].get(key)
    p_rep = rec["arms"]["replay"].get(key)
    p_arm = fallback if p_arm is None else p_arm
    p_rep = fallback if p_rep is None else p_rep
    if p_arm is None or p_rep is None:
        return None
    return total + (e_arm * p_arm - e_replay * p_rep) / gc


def is_valid(rec: dict) -> bool:
    """Section 5 valid day."""
    if not rec.get("simulated") or rec.get("warmup"):
        return False
    a = rec["actual"]
    return a.get("covered", 0.0) >= VALID_COVERED_MIN and a.get("out_frac", 0.0) >= VALID_OUTDOOR_FRAC


def _era_season(rec: dict, before: dict) -> str:
    """Which season a day counts toward in a before-and-after comparison.

    A day the system never ran has no season of its own: it takes the one the
    old house would have needed, so a mild December day the old house would
    have heated on is a heating day, not a cooling one.
    """
    a = rec["actual"]
    if a["heat_h"] + a["aux_h"] + a["cool_h"] == 0:
        heat = before.get("heat_h", 0.0) + before.get("aux_h", 0.0)
        cool = before.get("cool_h", 0.0)
        if heat or cool:
            return "heat" if heat >= cool else "cool"
    return "heat" if is_heating_day(rec) else "cool"


def is_heating_day(rec: dict) -> bool:
    """Heating day: more heating than cooling runtime (section 5.3). A day
    with no runtime at all counts as heating when it averaged below 60 F."""
    a = rec["actual"]
    heat = a["heat_h"] + a["aux_h"]
    if heat == 0 and a["cool_h"] == 0:
        return (a.get("out") if a.get("out") is not None else 50.0) < 60.0
    return heat > a["cool_h"]


def heating_season(recs: list[dict]) -> bool:
    """Whether most of these days are heating days (ties go to heating)."""
    return sum(is_heating_day(r) for r in recs) * 2 >= len(recs) if recs else True


def grade(
    n: int,
    ea: float,
    g: float | None,
    w: float | None,
    comp: float | None = None,
    aux: float | None = None,
    aux_open: bool = False,
) -> str:
    """Section 5.1 grade, with the compressor and aux gain conditions.

    ``aux_open``: strips ran, but on too few days to judge. The rest can still
    earn a fair, but not a good.
    """
    if n < GRADE_MIN_DAYS:
        return "warming_up"
    if ea < GRADE_IDLE_KWH or g is None or w is None:
        return "idle"
    gains = [x for x in (g, comp, aux) if x is not None]
    if not aux_open and all(abs(x - 1) <= GRADE_GOOD_GAIN for x in gains) and w <= GRADE_GOOD_ERROR:
        return "good"
    if all(abs(x - 1) <= GRADE_FAIR_GAIN for x in gains) and w <= GRADE_FAIR_ERROR:
        return "fair"
    return "poor"


def accuracy(recs: list[dict]) -> dict:
    """Section 5.1 over a list of valid day records."""
    ea = er = err = 0.0
    comp_a = comp_r = aux_a = aux_r = 0.0
    aux_days = 0
    mae_sum = 0.0
    mae_n = 0
    for rec in recs:
        a = actual_e(rec)
        r = arm_e(rec, "replay") or 0.0
        ea += a
        er += r
        err += abs(r - a)
        act = rec["actual"]
        rep = rec["arms"]["replay"]
        comp_a += act["heat_h"] + act["cool_h"]
        comp_r += rep["heat_h"] + rep["cool_h"]
        aux_a += act["aux_h"]
        aux_r += rep["aux_h"]
        aux_days += max(act["aux_h"], rep["aux_h"]) >= AUX_DAY_MIN_H
        s, n = act.get("mae", [0.0, 0])
        mae_sum += s
        mae_n += n
    g = er / ea if ea > 0 else None
    w = err / ea if ea > 0 else None
    comp = comp_r / comp_a if comp_a > 0 else None
    aux = aux_r / aux_a if aux_a >= AUX_GAIN_MIN_H and aux_days >= AUX_GAIN_MIN_DAYS else None
    aux_open = aux is None and max(aux_a, aux_r) >= AUX_GAIN_MIN_H
    return {
        "days": len(recs),
        "e_actual": ea,
        "e_replay": er,
        "gain": g,
        "daily_error": w,
        "comp_gain": comp,
        "aux_gain": aux,
        "aux_days": aux_days,
        "aux_open": aux_open,
        "indoor_mae": mae_sum / mae_n if mae_n else None,
        "grade": grade(len(recs), ea, g, w, comp, aux, aux_open),
    }


def _band(g: float | None, k: float | None) -> float:
    b = max(BAND_MIN, abs(g - 1) if g is not None else 0.0, abs(k - 1) if k is not None else 0.0)
    return min(b, BAND_MAX)


def _gain_clamped(g: float | None) -> float:
    if g is None:
        return 1.0
    return max(GAIN_CLAMP[0], min(GAIN_CLAMP[1], g))


# ── The ledger ───────────────────────────────────────────────────────


class TwinLedger:
    """Accumulates days, runs the twin at day close, computes the statistics."""

    def __init__(self, tz: tzinfo | str, lat: float = 0.0, lon: float = 0.0) -> None:
        self.tz = ZoneInfo(tz) if isinstance(tz, str) else tz
        self.inputs: dict[str, DayInputs] = {}
        self.records: dict[str, dict] = {}
        self.fit = TwinFit(lat, lon)
        self._open: _LiveDay | None = None
        self._last_sample: datetime | None = None
        self._heat_run_min = 0.0
        self._stage = StageClock()  # the count toward strips, beside it
        self.starts = StartWatch()  # how the published start times have done
        self.air = MovingAir()  # how far blown air has the sensors reading from the house
        self._blowing: str | None = None
        self._today_cache: tuple[str, dict] | None = None
        self._preheat_cache: tuple[tuple[int, str], bool] | None = None
        self._early_cache: tuple[tuple[int, str], list[tuple[str, float]]] | None = None
        # The thermostat's own thresholds, as the owner entered them
        # (``twin_house.thermostat_rule``). Live and recorder days are run
        # with them; an imported day keeps the rule its own starts taught,
        # since the thermostat may have been set differently then.
        self.thermostat: dict = {}
        # Metered compressor watt sums of days finished but not yet closed.
        self._pending_watts: dict[str, dict[str, float]] = {}
        # Set once stored days have had their metered watts filled from the
        # recorder (days kept before the backfill read the power sensor).
        self.metered_backfilled = False
        # One degree of the user's scale in F: 1, or 1.8 for °C.
        self.degree_step = 1.0
        # The last ``setback_depths`` result. Not stored: it is run again
        # from the kept days after a restart and after each day closes.
        self.depth: dict | None = None
        # The last ``what_ifs`` result, kept the same way.
        self.whatifs: dict | None = None
        # The household's typical schedule by season, kept from the last time
        # there were enough uncontrolled days to build it, so the optimizer's
        # effect can still be measured after months of control.
        self.typical: dict[str, dict] = {}
        # Checkpoints (learning/checkpoints.py): the house or its equipment
        # changed on a known date. Days from ``era_start`` on belong to the
        # house as it is now and are the only ones the fit and the statistics
        # use. Days from ``era_checkpoint`` up to ``era_start`` are the work
        # window, in neither era. ``prior_fit`` is the model of the house
        # before the change, kept to simulate "the old house" on new days;
        # ``prior`` is how well that model was checked and what it drew.
        self.era_start: str | None = None
        self.era_checkpoint: str | None = None
        self.prior_fit: TwinFit | None = None
        self.prior: dict = {}
        # Set by an equipment checkpoint: earlier days keep the watts they had.
        self.watts_frozen_before: str | None = None

    # -- eras (checkpoints) ------------------------------------------------

    def in_era(self, day: str) -> bool:
        """Whether ``day`` belongs to the house as it is now."""
        return self.era_start is None or day >= self.era_start

    def _prior_watts(self) -> Watts | None:
        w = (self.prior or {}).get("watts")
        return _watts_of({"watts": w}) if w else None

    def start_era(self, checkpoint: str, era_start: str, *, freeze_watts: bool, base_model: Any = None) -> dict:
        """Begin a new era at a checkpoint. Returns what was known of the old house.

        The fit's sums are undated, so they cannot be split at a date: the old
        fit is kept whole as ``prior_fit`` and a new one starts from the days
        on or after ``era_start`` that still have their inputs. Stored days
        from the new era lose the runs the old model gave them and are
        simulated again once the new fit is ready.
        """
        # The old house is graded on its own days only.
        acc = accuracy([r for r in self.valid_records() if r["date"] < checkpoint][-WINDOW_DAYS:])
        old = [r for r in self.valid_records(include_import=True) if r["date"] < checkpoint]
        ranges: dict[str, list[float]] = {}
        for rec in old:
            out = rec["actual"].get("out")
            if out is None:
                continue
            key = "heat" if is_heating_day(rec) else "cool"
            lo, hi = ranges.get(key, [out, out])
            ranges[key] = [min(lo, out), max(hi, out)]
        last = [r for _, r in sorted(self.records.items()) if r["date"] < checkpoint]
        self.prior = {
            "gain": acc["gain"],
            "daily_error": acc["daily_error"],
            "grade": acc["grade"],
            "days": acc["days"],
            "watts": dict(last[-1]["watts"]) if last and freeze_watts else None,
            "out": ranges,
            # Days of the new house the old fit had already taken in.
            "mixed_days": sum(1 for d in self.fit.dates if d >= checkpoint),
            # The thermostat settings the old model's accuracy was measured with.
            "base": {
                k: getattr(base_model, k) for k in _BASE_ATTRS if isinstance(getattr(base_model, k, None), (int, float))
            },
        }
        self.prior_fit = self.fit
        self.fit = TwinFit(self.prior_fit.lat, self.prior_fit.lon)
        self.era_checkpoint = checkpoint
        self.era_start = era_start
        self.watts_frozen_before = checkpoint if freeze_watts else None
        self.fit.add_days(sorted((i for d, i in self.inputs.items() if d >= era_start), key=lambda i: i.date))
        self.share_recent()
        for d, rec in self.records.items():
            if d < checkpoint:
                continue
            rec.pop(BEFORE_KEY, None)
            if d in self.inputs:
                rec["simulated"] = False
                rec["warmup"] = False
                rec["arms"] = {}
                rec.pop("replay_hourly", None)
            else:
                # Cannot be run again: its old runs stay for the long-run
                # totals, and are kept out of the new house's own figures.
                rec[OLD_MODEL_KEY] = True
        self.refresh_before(base_model)
        self._today_cache = None
        return dict(self.prior)

    def adopt_era(self, other: TwinLedger) -> None:
        """Take another ledger's era state (a working copy built for a replay or an import)."""
        self.era_start = other.era_start
        self.era_checkpoint = other.era_checkpoint
        self.watts_frozen_before = other.watts_frozen_before
        self.prior_fit = other.prior_fit
        self.prior = other.prior
        self.thermostat = dict(other.thermostat)

    def undo_era(self, earlier: dict | None = None) -> None:
        """Take the latest checkpoint back: the old fit returns and gains the days since.

        ``earlier`` is the era state from before that checkpoint (an older
        checkpoint's dates and its own prior model), None when there was none.
        """
        earlier = earlier or {}
        checkpoint = self.era_checkpoint or ""
        if self.prior_fit is not None:
            self.fit = self.prior_fit
        self.prior_fit = (
            TwinFit.from_dict(earlier["prior_fit"], lat=self.fit.lat, lon=self.fit.lon)
            if earlier.get("prior_fit")
            else None
        )
        self.prior = earlier.get("prior") if isinstance(earlier.get("prior"), dict) else {}
        self.era_start = earlier.get("era_start") or None
        self.era_checkpoint = earlier.get("era_checkpoint") or None
        self.watts_frozen_before = earlier.get("watts_frozen_before") or None
        self.fit.add_days(
            sorted(
                (i for d, i in self.inputs.items() if d >= checkpoint and d not in self.fit.dates), key=lambda i: i.date
            )
        )
        self.share_recent()
        kept = earlier.get("records") if isinstance(earlier.get("records"), dict) else {}
        for d in list(self.records):
            rec = self.records[d]
            rec.pop(BEFORE_KEY, None)
            rec.pop(OLD_MODEL_KEY, None)
            if d < checkpoint:
                continue
            if d in kept:
                # The runs this day had before the checkpoint come back as they were.
                self.records[d] = kept[d]
            elif d in self.inputs:
                rec["simulated"] = False
                rec["arms"] = {}
        self.refresh_before()
        self._today_cache = None

    def _before_run(self, inputs: DayInputs, prev: DayInputs | None, base_model: Any, watts: Watts) -> dict | None:
        """The old house on this day: the prior model, the day's real setpoints and weather."""
        if self.prior_fit is None or not self.in_era(inputs.date):
            return None
        if not can_simulate(inputs) or inputs.indoor_start is None:
            return None
        base = (self.prior or {}).get("base")
        model = self.prior_fit.model_for(
            inputs, SimpleNamespace(**base) if base else base_model, self._thermostat_for(inputs)
        )
        if model is None:
            return None
        prev_date = (date.fromisoformat(inputs.date) - timedelta(days=1)).isoformat()
        start, stored = _start_of((self.records.get(prev_date) or {}).get(BEFORE_KEY), inputs, prev)
        sched = arm_schedules(inputs, tz=self.tz, step=self.degree_step)["replay"]
        res = run_scenario(
            model,
            inputs,
            sched,
            start,
            self.prior_fit.sun_for(inputs, prev),
            preheat=self.preheat,
            early_pace=self.early_pace_on(inputs.date),
            stored=stored,
        )
        return None if res is None else _arm_summary(res, inputs, self._prior_watts() or watts)

    def refresh_before(self, base_model: Any = None) -> int:
        """Run the old-house arm for new-era days that still have their inputs. Returns how many."""
        done = 0
        for d in sorted(self.inputs):
            rec = self.records.get(d)
            if rec is None or not self.in_era(d):
                continue
            prev = self.inputs.get((date.fromisoformat(d) - timedelta(days=1)).isoformat())
            run = self._before_run(self.inputs[d], prev, base_model, _watts_of(rec))
            if run is not None:
                rec[BEFORE_KEY] = run
                done += 1
        return done

    def era_change(self, rate: float | None = None, co2: float | None = None) -> dict | None:
        """What the house uses now against what the old house would have, same days.

        For each new-era day the old model is run with the day's real
        setpoints and weather, corrected by how far that model ran from the
        meter while it was current, and set against what the house actually
        used. Heating and cooling days are judged apart, and only days whose
        outdoor mean the old house was seen at count. ``rate`` and ``co2``
        price both sides alike, so a change in tariff is not read as a change
        in the house.
        """
        if self.prior_fit is None or self.era_start is None:
            return None
        gc = _gain_clamped(self.prior.get("gain"))
        err = self.prior.get("daily_error")
        prior_watts = self._prior_watts()
        ranges = self.prior.get("out") or {}
        out: dict[str, Any] = {
            "since": self.era_start,
            "trusted": self.prior.get("grade") in TRUSTED_GRADES
            and int(self.prior.get("mixed_days") or 0) <= ERA_MAX_MIXED_DAYS,
            "mixed_days": int(self.prior.get("mixed_days") or 0),
            # How well the old house's model matched the meter while it was current.
            "prior_gain": _r(self.prior.get("gain"), 3),
            "prior_days": self.prior.get("days"),
        }
        for key in ("heat", "cool"):
            before = actual = 0.0
            n = skipped = 0
            for d, rec in sorted(self.records.items()):
                run = rec.get(BEFORE_KEY)
                if run is None or not self.in_era(d):
                    continue
                a = rec["actual"]
                if a.get("covered", 0.0) < VALID_COVERED_MIN or a.get("out_frac", 0.0) < VALID_OUTDOOR_FRAC:
                    continue
                if _era_season(rec, run) != key:
                    continue
                seen = ranges.get(key)
                if (
                    seen
                    and a.get("out") is not None
                    and not (seen[0] - ERA_RANGE_MARGIN_F <= a["out"] <= seen[1] + ERA_RANGE_MARGIN_F)
                ):
                    skipped += 1
                    continue
                before += energy_kwh(run["heat_h"], run["cool_h"], run["aux_h"], prior_watts or _watts_of(rec)) / gc
                actual += actual_e(rec)
                n += 1
            if not n and not skipped:
                continue
            saved = before - actual
            pct = saved / before if before > 0 else None
            # Day-to-day scatter on both sides: these days, and the days the old model's correction came from.
            prior_n = max(1, int(self.prior.get("days") or 1))
            band = (
                max(ERA_BAND_MIN, (err if err is not None else ERA_BAND_UNKNOWN) * math.sqrt(1.0 / n + 1.0 / prior_n))
                if n
                else None
            )
            out[key] = {
                "days": n,
                "outside_range": skipped,
                "before_kwh": _r(before, 1),
                "actual_kwh": _r(actual, 1),
                "saved_kwh": _r(saved, 1),
                "saved_cost": None if rate is None else _r(saved * rate, 2),
                "saved_co2_g": None if co2 is None else _r(saved * co2, 0),
                "pct": _r(pct, 3),
                "band": _r(band, 3),
                "settled": bool(n >= ERA_MIN_DAYS and pct is not None and band is not None and abs(pct) > band),
                "days_needed": max(0, ERA_MIN_DAYS - n),
            }
        return out

    def _typical_for(self, inputs: DayInputs) -> dict | None:
        season = "heat" if inputs.heat_h >= inputs.cool_h else "cool"
        fresh = build_typical_schedule(self.inputs.values(), inputs.date, self.tz)
        if fresh is not None:
            self.typical[season] = fresh
            return fresh
        return self.typical.get(season)

    def set_location(self, lat: float, lon: float) -> None:
        self.fit.lat = float(lat)
        self.fit.lon = float(lon)

    # -- per-cycle feed ----------------------------------------------------

    def record_cycle(
        self,
        now: datetime,
        *,
        indoor_temp: float | None,
        outdoor_temp: float | None,
        hvac_mode: str | None,
        offset: float | None = None,
        co2: float | None = None,
        price: float | None = None,
        target_temp: float | None = None,
        target_low: float | None = None,
        target_high: float | None = None,
        hvac_action: str | None = None,
        aux_active: bool = False,
        power_watts: float | None = None,
        power_measured: bool = False,
        controlled: bool = False,
        cloud: float | None = None,
        sun_elevation: float | None = None,
        plan: tuple | None = None,
        outdoor_humidity: float | None = None,
    ) -> tuple[DayInputs, float | None] | None:
        """Feed one coordinator cycle.

        ``indoor_temp`` is H, the house temperature, and ``offset`` this
        cycle's thermostat-minus-house reading when it is a clean one
        (engine/indoor_signal.py).

        Returns ``(finished_day, next_top)`` when this cycle starts a new
        local day: the previous day's inputs, and this sample's indoor
        temperature when it sits in the new day's first 5 minutes (the fit's
        last-hour end point). Otherwise None.
        """
        if now.tzinfo is None:
            now = now.replace(tzinfo=UTC)
        local_day = now.astimezone(self.tz).date()
        finished: DayInputs | None = None
        # What ran since the last sample is what that sample said was running.
        if self._last_sample is not None:
            since = (now - self._last_sample).total_seconds() / 60.0
            self.air.step(max(since, 0.0), self._blowing)
        self._blowing = blown(hvac_action, bool(aux_active))
        if self._open is not None:
            self._open.air_end = self.air.top()
        if self._open is not None and self._open.date != local_day.isoformat():
            finished = self._open.finish()
            self._pending_watts[finished.date] = dict(self._open.watt)
            self._open = None
        if self._open is None:
            self._open = _LiveDay(local_day, self.tz)

        if self._last_sample is None:
            dt = float(STEP_MINUTES)
        else:
            dt = (now - self._last_sample).total_seconds() / 60.0
            if dt <= 0:
                return None
            dt = min(dt, CYCLE_MAX_GAP_MIN)
        self._last_sample = now

        mode = hvac_mode if hvac_mode in ("heat", "cool", "heat_cool", "off") else "off"
        self.starts.note(now, hvac_action, mode)
        if mode == "heat_cool":
            heat_sp, cool_sp = target_low, target_high
        elif mode == "cool":
            heat_sp, cool_sp = None, target_temp
        else:
            heat_sp, cool_sp = target_temp, None
        self._open.add(
            now,
            dt,
            indoor=indoor_temp,
            outdoor=outdoor_temp,
            mode=mode,
            offset=offset,
            co2=co2,
            price=price,
            heat_sp=heat_sp,
            cool_sp=cool_sp,
            action=hvac_action,
            aux_active=bool(aux_active),
            power_watts=power_watts,
            power_measured=bool(power_measured),
            controlled=bool(controlled),
            cloud=cloud,
            sun_elevation=sun_elevation,
            plan=plan,
            heat_run_min=self._heat_run_min,
            humidity=outdoor_humidity,
            air_top=self.air.top(),
            locked_out=self._locked_out(outdoor_temp, sun_elevation),
            staged_min=self._stage.note(
                dt,
                heating=hvac_action == "heating",
                aux=bool(aux_active),
                heat_sp=heat_sp if mode in ("heat", "heat_cool") else None,
            ),
        )
        self._heat_run_min = self._heat_run_min + dt if hvac_action == "heating" else 0.0
        if finished is None:
            return None
        minute = (now - self._open.start).total_seconds() / 60.0
        next_top = indoor_temp if minute < STEP_MINUTES else None
        return finished, next_top

    def _locked_out(self, outdoor: float | None, sun_elevation: float | None) -> bool:
        """Whether the thermostat's own setting keeps the compressor off in this cold."""
        t = self.thermostat or {}
        limit = t.get("comp_min_outdoor_f")
        if limit is None or outdoor is None:
            return False
        dark = sun_elevation is not None and sun_elevation <= 0
        return outdoor - (float(t.get("outdoor_night_offset_f") or 0.0) if dark else 0.0) < float(limit)

    # -- day close ---------------------------------------------------------

    def _measured_watt_sums(self, before: str) -> dict[str, float]:
        cutoff = date.fromisoformat(before) - timedelta(days=WATTS_WINDOW_DAYS)
        sums = dict.fromkeys(_SUM_KEYS, 0.0)
        frozen = self.watts_frozen_before
        for d, rec in self.records.items():
            if frozen is not None and d < frozen <= before:
                continue  # the old equipment's draw says nothing of the new
            if cutoff <= date.fromisoformat(d) <= date.fromisoformat(before):
                for k, v in (rec.get("metered") or {}).items():
                    if k in sums:
                        sums[k] += v
        return sums

    def close_day(
        self,
        inputs: DayInputs,
        *,
        base_model: Any = None,
        next_top: float | None = None,
        rated_heat: float = 3500.0,
        rated_cool: float = 3500.0,
        aux_kw: float | None = None,
        ref_heat: float = DEFAULT_REFERENCE_HEAT_F,
        ref_cool: float = DEFAULT_REFERENCE_COOL_F,
        aux_threshold: float | None = None,
        watt_sums: dict[str, float] | None = None,
        arms: tuple[str, ...] | None = None,
        power_fit: Any = None,
        use_metered: bool = True,
    ) -> dict:
        """Fold a finished day into the fit, simulate its arms, store a record.

        ``power_fit`` is the whole-home meter fit, if there is one.
        ``use_metered`` is False when no power sensor is configured, so sums
        an earlier sensor left behind are not taken for measurements.
        """
        prev = self.inputs.get((date.fromisoformat(inputs.date) - timedelta(days=1)).isoformat())
        self.inputs[inputs.date] = inputs
        carry_stored([prev, inputs] if prev is not None else [inputs])
        if self.in_era(inputs.date):
            self.fit.add_day(inputs, prev, next_top)
        self.share_recent()
        if watt_sums is None:
            watt_sums = self._pending_watts.pop(inputs.date, None)
        sums = self._measured_watt_sums(inputs.date) if use_metered else dict.fromkeys(_SUM_KEYS, 0.0)
        if watt_sums and use_metered:
            for k, v in watt_sums.items():
                sums[k] = sums.get(k, 0.0) + v
        fit_heat, fit_cool, fit_aux = fitted_watts(power_fit, inputs)
        watts = resolve_watts(
            rated_heat=rated_heat,
            rated_cool=rated_cool,
            measured_heat_kwh=sums["heat_wh"] / 1000.0,
            measured_heat_h=sums["heat_h"],
            measured_cool_kwh=sums["cool_wh"] / 1000.0,
            measured_cool_h=sums["cool_h"],
            aux_kw_configured=aux_kw,
            model_aux_watts=getattr(base_model, "aux_power_watts", 10000.0) if base_model is not None else 10000.0,
            fitted_heat=fit_heat,
            fitted_cool=fit_cool,
            fitted_aux=fit_aux,
        )
        typical = self._typical_for(inputs)
        rec = self._simulate(inputs, prev, base_model, watts, ref_heat, ref_cool, aux_threshold, typical, arms)
        rec["metered"] = {k: round(v, 3) for k, v in (watt_sums or {}).items()}
        self.records[inputs.date] = rec
        self._today_cache = None
        self.prune()
        return rec

    def _simulate(
        self,
        inputs: DayInputs,
        prev: DayInputs | None,
        base_model: Any,
        watts: Watts,
        ref_heat: float,
        ref_cool: float,
        aux_threshold: float | None,
        typical: dict | None,
        arms: tuple[str, ...] | None,
        pace: float | None = None,
    ) -> dict:
        out_frac = sum(1 for v in inputs.outdoor if v is not None) / inputs.hours if inputs.hours else 0.0
        aux_classes = classify_aux(inputs, aux_threshold)
        aux_bins: dict[str, float] = defaultdict(float)
        for run in inputs.aux_runs:
            if run[2] is not None:
                b = int(math.floor(float(run[2]) / DEGREE_BIN_F) * DEGREE_BIN_F)
                aux_bins[str(b)] += max(0.0, float(run[1]) - float(run[0])) / 60.0
        rec: dict[str, Any] = {
            "date": inputs.date,
            "source": inputs.source,
            "simulated": False,
            "warmup": False,
            "actual": {
                "heat_h": round(inputs.heat_h, 3),
                "cool_h": round(inputs.cool_h, 3),
                "aux_h": round(inputs.aux_h, 3),
                "out": _r(inputs.outdoor_mean),
                "in": _r(inputs.indoor_mean),
                "controlled": inputs.controlled,
                "covered": inputs.covered_min,
                "out_frac": round(out_frac, 3),
                "metered_kwh": inputs.metered_kwh,
                "mae": [0.0, 0],
                # Priced on the meter where it has readings, else on runtime.
                **_priced(
                    [
                        (inputs.metered_wh[h] / 1000.0)
                        if h < len(inputs.metered_wh) and inputs.metered_wh[h] is not None
                        else v
                        for h, v in enumerate(hourly_kwh(inputs.heat_min, inputs.cool_min, inputs.aux_min, watts))
                    ],
                    inputs,
                ),
            },
            "arms": {},
            "aux": {k: round(v, 3) for k, v in aux_classes.items()},
            "aux_bins": {k: round(v, 3) for k, v in aux_bins.items()},
            "watts": {
                "heat": round(watts.heat, 1),
                "cool": round(watts.cool, 1),
                "aux": round(watts.aux, 1),
                "heat_source": watts.heat_source,
                "cool_source": watts.cool_source,
                "aux_source": watts.aux_source,
            },
            "ref": [ref_heat, ref_cool],
            "step": self.degree_step,
        }
        before = self._before_run(inputs, prev, base_model, watts)
        if before is not None:
            rec[BEFORE_KEY] = before
        # A day from before the latest checkpoint (an import, say) is run on the house it belonged to.
        fit = self.fit if self.in_era(inputs.date) or self.prior_fit is None else self.prior_fit
        model = fit.model_for(inputs, base_model, self._thermostat_for(inputs))
        if model is None or not can_simulate(inputs) or inputs.indoor_start is None:
            return rec
        prev_date = (date.fromisoformat(inputs.date) - timedelta(days=1)).isoformat()
        prev_rec = self.records.get(prev_date)
        prev_ends = prev_rec["arms"] if prev_rec and prev_rec.get("simulated") else {}
        continuing = "replay" in prev_ends
        rec["warmup"] = not continuing
        preheat = self.preheat
        rec["preheat"] = preheat
        pace = self.early_pace_on(inputs.date) if pace is None else pace
        rec["rule"] = self._rule_signature()
        sun = fit.sun_for(inputs, prev)
        schedules = arm_schedules(
            inputs, ref_heat=ref_heat, ref_cool=ref_cool, typical=typical, tz=self.tz, step=self.degree_step
        )
        for arm, sched in schedules.items():
            if arms is not None and arm not in arms:
                continue
            start, stored = _start_of(prev_ends.get(arm, prev_ends.get("replay")), inputs, prev)
            res = run_scenario(
                model,
                inputs,
                sched,
                start,
                sun,
                # The plan's setpoints would be written as holds, which a thermostat does not start early for.
                preheat=preheat and arm != "plan",
                early_pace=pace,
                stored=stored,
            )
            if res is None:
                continue
            rec["arms"][arm] = _arm_summary(res, inputs, watts)
            if arm == "replay":
                rec["replay_hourly"] = {
                    "heat": [round(v, 1) for v in res.heat_min_hourly],
                    "cool": [round(v, 1) for v in res.cool_min_hourly],
                }
                mae_sum, mae_n = 0.0, 0
                # Both on the thermostat's scale (H + b).
                for act, sim in zip(inputs.observed_indoor(), res.indoor_hourly, strict=False):
                    if act is not None:
                        mae_sum += abs(sim - act)
                        mae_n += 1
                rec["actual"]["mae"] = [round(mae_sum, 3), mae_n]
        rec["simulated"] = "replay" in rec["arms"]
        return rec

    def fill_metered(
        self,
        watt_sums_by_day: dict[str, dict[str, float]],
        *,
        base_model: Any = None,
        rated_heat: float = 3500.0,
        rated_cool: float = 3500.0,
        aux_kw: float | None = None,
        power_fit: Any = None,
        use_metered: bool = True,
        **_ignored: Any,
    ) -> int:
        """Give stored days the metered watt sums they were closed without.

        Days closed before the recorder backfill read the power sensor carry
        zero metered sums, so the twin kept converting runtime with rated
        watts. Fills only days with no metered compressor hours, then
        re-resolves every day's watt constants in date order, as close_day
        would have. Returns how many days were filled.
        """
        filled = 0
        for d, sums in watt_sums_by_day.items():
            rec = self.records.get(d)
            if rec is None or not sums:
                continue
            metered = rec.get("metered") or {}
            # A day closed without a power reading still carries zeroed sums
            if (metered.get("heat_h") or 0.0) + (metered.get("cool_h") or 0.0) > 0.0:
                continue
            if sums.get("heat_h", 0.0) + sums.get("cool_h", 0.0) <= 0.0:
                continue
            rec["metered"] = {k: round(v, 3) for k, v in sums.items()}
            filled += 1
        if filled:
            self.reprice(
                base_model=base_model,
                rated_heat=rated_heat,
                rated_cool=rated_cool,
                aux_kw=aux_kw,
                power_fit=power_fit,
                use_metered=use_metered,
            )
        return filled

    def reprice(
        self,
        *,
        base_model: Any = None,
        rated_heat: float = 3500.0,
        rated_cool: float = 3500.0,
        aux_kw: float | None = None,
        power_fit: Any = None,
        use_metered: bool = True,
        **_ignored: Any,
    ) -> int:
        """Re-resolve every stored day's watt constants, in date order.

        Runtime hours are what a record keeps; energy, cost and carbon are
        worked out from them with these constants when read. So a new power
        fit, a changed strip size or a removed power sensor re-prices history
        without re-simulating anything. Returns how many days changed.
        """
        model_aux = getattr(base_model, "aux_power_watts", 10000.0) if base_model is not None else 10000.0
        changed = 0
        for d in sorted(self.records):
            if self.watts_frozen_before is not None and d < self.watts_frozen_before:
                # Different equipment drew those watts; a new fit must not rewrite them.
                continue
            rec = self.records[d]
            sums = self._measured_watt_sums(d) if use_metered else dict.fromkeys(_SUM_KEYS, 0.0)
            fit_heat, fit_cool, fit_aux = fitted_watts(
                power_fit, self.inputs.get(d), (rec.get("actual") or {}).get("out")
            )
            new = _watts_dict(
                resolve_watts(
                    rated_heat=rated_heat,
                    rated_cool=rated_cool,
                    measured_heat_kwh=sums["heat_wh"] / 1000.0,
                    measured_heat_h=sums["heat_h"],
                    measured_cool_kwh=sums["cool_wh"] / 1000.0,
                    measured_cool_h=sums["cool_h"],
                    aux_kw_configured=aux_kw,
                    model_aux_watts=model_aux,
                    fitted_heat=fit_heat,
                    fitted_cool=fit_cool,
                    fitted_aux=fit_aux,
                )
            )
            if rec.get("watts") != new:
                rec["watts"] = new
                changed += 1
        if changed:
            self._today_cache = None
        return changed

    def add_imported(
        self,
        days: list[DayInputs],
        *,
        base_model: Any = None,
        rated_heat: float = 3500.0,
        rated_cool: float = 3500.0,
        aux_kw: float | None = None,
        ref_heat: float = DEFAULT_REFERENCE_HEAT_F,
        ref_cool: float = DEFAULT_REFERENCE_COOL_F,
        aux_threshold: float | None = None,
        power_fit: Any = None,
        use_metered: bool = True,
    ) -> dict[str, int]:
        """Merge imported days (section 7). Never replaces a live or recorder day.

        Only days with the house temperature (H, built from the export's room
        sensor columns) are fitted and simulated. Days with nothing but the
        thermostat's own reading would mix signals; the caller keeps those
        for the runtime views only.
        """
        house_days = [d for d in days if d.signal == "house"]
        new = sorted((d for d in house_days if d.date not in self.records), key=lambda d: d.date)
        skipped = len(house_days) - len(new)
        if self.fit.before_stored_heat:
            # The export holds the days an earlier version summed without stored heat.
            self.fit.relearn(
                [d for d in house_days if self.in_era(d.date) and d.date not in self.inputs]
                + [i for d, i in self.inputs.items() if self.in_era(d)]
            )
        # Days on record from before that were not in the file that replaced
        # them are taken from the file they are in.
        lacking = {d.date for d in new} | self.fit.owed
        self.fit.add_days([d for d in house_days if d.date in lacking and self.in_era(d.date)])
        # Frost hours come from every day of the export, the ones merged
        # before included: an older import kept no humidity.
        self.fit.note_frost_days([d for d in house_days if self.in_era(d.date)])
        # So do strip starts: an older import kept no count with them.
        era = {d.date: d for d in house_days if self.in_era(d.date)}
        self.fit.renew_strip_starts(
            [*era.values(), *(i for d, i in self.inputs.items() if self.in_era(d) and d not in era)]
        )
        model_aux = getattr(base_model, "aux_power_watts", 10000.0) if base_model is not None else 10000.0
        simulated = 0
        prev: DayInputs | None = None
        # The export's own early starts: the thermostat may have behaved differently then.
        starts = early_starts(house_days)
        for d in new:
            fit_heat, fit_cool, fit_aux = fitted_watts(power_fit, d)
            watts = resolve_watts(
                rated_heat=rated_heat,
                rated_cool=rated_cool,
                aux_kw_configured=aux_kw,
                model_aux_watts=model_aux,
                fitted_heat=fit_heat,
                fitted_cool=fit_cool,
                fitted_aux=fit_aux,
            )
            link = (
                prev
                if prev is not None and (date.fromisoformat(d.date) - date.fromisoformat(prev.date)).days == 1
                else None
            )
            rec = self._simulate(
                d,
                link,
                base_model,
                watts,
                ref_heat,
                ref_cool,
                aux_threshold,
                None,
                ("replay", "reference", "warmer", "setback"),
                early_pace(starts, d.date),
            )
            rec["metered"] = {}
            self.records[d.date] = rec
            simulated += bool(rec["simulated"])
            prev = d
        self._today_cache = None
        self.prune()
        return {
            "read": len(days),
            "merged": len(new),
            "skipped": skipped,
            "simulated": simulated,
            "runtime_only": len(days) - len(house_days),
        }

    def prune(self, today: str | None = None) -> None:
        if not self.records and not self.inputs:
            return
        latest = today or max([*self.records, *self.inputs])
        t = date.fromisoformat(latest)
        for d in list(self.inputs):
            if (t - date.fromisoformat(d)).days > INPUTS_KEEP_DAYS:
                del self.inputs[d]
        for d in list(self.records):
            age = (t - date.fromisoformat(d)).days
            if age > RESULTS_KEEP_DAYS:
                del self.records[d]
            elif age > INPUTS_KEEP_DAYS:
                self.records[d].pop("replay_hourly", None)

    def share_recent(self) -> None:
        """Give the fit the days this ledger still holds in full, of the house as it is now."""
        self.fit.use_recent(i for d, i in self.inputs.items() if self.in_era(d))

    def live_model(self, base: Any) -> HouseModel | None:
        """The house from the last cycle on, for the forecast and the plan.

        ``base`` is the model of the lookup tables, for what the days do not
        tell yet. None until the days tell enough.
        """
        now = self._last_sample
        if now is None or self._open is None:
            return None
        # With the hours given it is a look: without them it would end the runs being followed.
        today = self._open.finish(self._open.hours)
        yesterday = self.inputs.get((date.fromisoformat(today.date) - timedelta(days=1)).isoformat())

        def cloud_before(t: datetime) -> float | None:
            for day in (today, yesterday):
                if day is not None and t >= day.start:
                    return hour_value(day, t, "cloud")
            return None

        stored = stored_at_start(today, yesterday)
        if stored is None:
            return None
        into = (now - today.start).total_seconds() / 3600.0
        hour = min(int(into), today.hours - 1)
        stored = follow(stored, today.indoor[:hour])
        stored = follow(stored, today.indoor[hour : hour + 1], share=min(into - hour, 1.0))
        return self.fit.live_model(base, now, stored, cloud_before)

    def _thermostat_for(self, inputs: DayInputs) -> dict | None:
        """The thermostat settings a day is simulated with: none for an import."""
        return None if inputs.source == "import" else (self.thermostat or None)

    def _rule_signature(self) -> str:
        """What a stored run was simulated with, so a change runs the day again."""
        t = self.thermostat or {}
        keys = ("aux_max_outdoor_f", "comp_min_outdoor_f", "outdoor_night_offset_f")
        # The learned start band, coarsely: a small drift is not worth a re-run.
        reading = self.fit.reading() if self.fit is not None else None
        learned = ""
        if reading is not None:
            half = [reading.get(k) for k in ("on_f", "off_f", "release_f")]
        rule = self.fit.aux_rule(self.thermostat) if self.fit is not None else None
        once = "|once" if rule and rule.get("once") else ""
        if reading is not None:
            if reading.get("cool_on_f") is not None:
                half.extend((reading["cool_on_f"], reading.get("cool_off_f")))
            learned = "/".join("" if v is None else f"{round(v * 2) / 2:g}" for v in half)
        return (
            f"{RULE_VERSION}|"
            + "|".join("" if t.get(k) is None else f"{float(t[k]):g}" for k in keys)
            + f"|{learned}"
            # Whether recent days outweigh the rest, not by how much.
            + ("|recent" if self.fit is not None and self.fit.older_weight < 1.0 else "")
            + once
        )

    @property
    def preheat(self) -> bool:
        """Whether this thermostat starts early for its scheduled steps (``learn_preheat``)."""
        key = (len(self.inputs), max(self.inputs, default=""))
        if self._preheat_cache is None or self._preheat_cache[0] != key:
            self._preheat_cache = (key, learn_preheat(self.inputs.values()))
        return self._preheat_cache[1]

    @property
    def heat_run_minutes(self) -> float:
        """How long the compressor has been heating without a break, as of the last sample."""
        return self._heat_run_min

    @property
    def strips_running(self) -> bool:
        """Whether strips were running at the last sample."""
        return self._stage.running

    @property
    def staged_minutes(self) -> float:
        """How long the thermostat has been counting toward strips, as of the last sample (``StageClock``)."""
        return self._stage.minutes

    def early_pace_on(self, day: str | None = None) -> float | None:
        """The pace the thermostat allowed for an early start on ``day``; None for now (``early_pace``)."""
        key = (len(self.inputs), max(self.inputs, default=""))
        if self._early_cache is None or self._early_cache[0] != key:
            self._early_cache = (key, early_starts(self.inputs.values()))
        return early_pace(self._early_cache[1], day)

    def pending_dates(self) -> list[str]:
        """Live or recorder days that kept their inputs and need a run.

        Never simulated, simulated before the ledger learned (or unlearned)
        that the thermostat starts early for its schedule, or simulated with
        other thermostat thresholds than it has now.
        """
        preheat = self.preheat
        rule = self._rule_signature()
        return [
            d
            for d, rec in sorted(self.records.items())
            if rec.get("source") != "import"
            and d in self.inputs
            and (not rec.get("simulated") or bool(rec.get("preheat")) != preheat or rec.get("rule") != rule)
        ]

    def simulate_pending(
        self,
        base_model: Any = None,
        ref_heat: float = DEFAULT_REFERENCE_HEAT_F,
        ref_cool: float = DEFAULT_REFERENCE_COOL_F,
        aux_threshold: float | None = None,
    ) -> list[str]:
        """Simulate days closed before the fit could (for example before an import).

        The fit already holds these days, so it is not touched. Each day keeps
        the watts and metered sums it was closed with. A later day that was
        simulated as a warm-up only because these were waiting is run again
        to continue from them. Returns the dates simulated or run again.
        """
        pending = set(self.pending_dates())
        if not pending:
            return []
        first = min(pending)
        done: list[str] = []
        for d, old in sorted(self.records.items()):
            if d < first or d not in self.inputs or old.get("source") == "import":
                continue
            prev_date = (date.fromisoformat(d) - timedelta(days=1)).isoformat()
            # A day simulated as a warm-up because the day before was still
            # waiting is run again, so it continues from that day's end.
            rejoin = old.get("simulated") and old.get("warmup") and prev_date in done
            if d not in pending and not rejoin:
                continue
            inputs = self.inputs[d]
            typical = self._typical_for(inputs)
            rec = self._simulate(
                inputs,
                self.inputs.get(prev_date),
                base_model,
                _watts_of(old),
                ref_heat,
                ref_cool,
                aux_threshold,
                typical,
                None,
            )
            if not rec["simulated"]:
                continue
            rec["metered"] = old.get("metered", {})
            self.records[d] = rec
            done.append(d)
        if done:
            self._today_cache = None
        return done

    def pending_ready(self, base_model: Any = None) -> bool:
        """Whether any day waiting to be simulated could be simulated now."""
        for d in self.pending_dates():
            inputs = self.inputs[d]
            if (
                inputs.indoor_start is not None
                and can_simulate(inputs)
                and self.fit.model_for(inputs, base_model, self._thermostat_for(inputs)) is not None
            ):
                return True
        return False

    def resimulate_reference(self, base_model: Any, ref_heat: float, ref_cool: float) -> int:
        """Section 4.4: rerun the reference arm where inputs remain; flag the rest."""
        n = 0
        for d, rec in sorted(self.records.items()):
            if rec.get("ref") == [ref_heat, ref_cool]:
                rec.pop("stale_reference", None)
                continue
            inputs = self.inputs.get(d)
            if inputs is None or not rec.get("simulated"):
                rec["stale_reference"] = True
                continue
            prev = self.inputs.get((date.fromisoformat(d) - timedelta(days=1)).isoformat())
            prev_rec = self.records.get((date.fromisoformat(d) - timedelta(days=1)).isoformat())
            model = self.fit.model_for(inputs, base_model)
            if model is None:
                rec["stale_reference"] = True
                continue
            arms = prev_rec["arms"] if prev_rec and prev_rec.get("simulated") else {}
            start, stored = _start_of(arms.get("reference") or arms.get("replay"), inputs, prev)
            sched = arm_schedules(inputs, ref_heat=ref_heat, ref_cool=ref_cool).get("reference")
            res = run_scenario(model, inputs, sched, start, self.fit.sun_for(inputs, prev), stored=stored)
            if res is not None:
                rec["arms"]["reference"] = _arm_summary(res, inputs, _watts_of(rec))
                rec["ref"] = [ref_heat, ref_cool]
                rec.pop("stale_reference", None)
                n += 1
            else:
                rec["stale_reference"] = True
        self._today_cache = None
        return n

    # -- windows -----------------------------------------------------------

    def valid_records(self, include_import: bool = False, all_eras: bool = False) -> list[dict]:
        """Valid days of the house as it is now; ``all_eras`` reaches back past checkpoints."""
        return [
            r
            for d, r in sorted(self.records.items())
            if is_valid(r)
            and (include_import or r.get("source") != "import")
            and (all_eras or (self.in_era(d) and not r.get(OLD_MODEL_KEY)))
        ]

    def window(self, n: int = WINDOW_DAYS) -> list[dict]:
        return self.valid_records()[-n:]

    def accuracy(self) -> dict:
        return accuracy(self.window())

    # -- section 5.2 -------------------------------------------------------

    def arm_stats(
        self,
        acc: dict | None = None,
        k: float | None = None,
        price: float | None = None,
        co2: float | None = None,
    ) -> dict[str, dict]:
        """Per-arm figures over the window, in kWh, money and grams of CO2.

        Money and carbon use each day's energy-weighted price and intensity
        for each run; ``price`` and ``co2`` stand in for a day that has none.
        """
        acc = acc or self.accuracy()
        g = acc["gain"]
        gc = _gain_clamped(g)
        trusted = acc["grade"] in TRUSTED_GRADES
        win = self.window()
        out: dict[str, dict] = {}
        for arm in ARM_ORDER:
            # A day still holding an old reference temperature would mix two
            # yardsticks into one figure
            recs = [r for r in win if arm in r["arms"] and not (arm == "reference" and r.get("stale_reference"))]
            if not recs:
                continue
            delta = est = 0.0
            aux_h = indoor = off = 0.0
            e_arm = 0.0
            cost: float | None = 0.0
            grams: float | None = 0.0
            for r in recs:
                ea = actual_e(r)
                es = arm_e(r, arm)
                er = arm_e(r, "replay")
                d = (es - er) / gc
                delta += d
                cost = _add_priced(cost, r, arm, es, er, gc, "price_w", price)
                grams = _add_priced(grams, r, arm, es, er, gc, "co2_w", co2)
                est += max(0.0, ea + d)
                e_arm += es
                s = r["arms"][arm]
                aux_h += s["aux_h"]
                indoor += s["in"]
                off += s["off_h"]
            n = len(recs)
            out[arm] = {
                "days": n,
                "delta_kwh": delta if trusted else None,
                "delta_cost": cost if trusted else None,
                "delta_co2_g": grams if trusted else None,
                "est_kwh": est if trusted else None,
                "kwh_day": (est / n) if trusted else None,
                "raw_kwh_day": e_arm / n,
                "aux_h": aux_h / n,
                "indoor_mean": indoor / n,
                "off_setpoint_h": off / n,
                "band": _band(g, k),
            }
        return out

    # -- section 5.3 -------------------------------------------------------

    def degree(
        self,
        today_outdoor: float | None,
        acc: dict | None = None,
        price: float | None = None,
        co2: float | None = None,
    ) -> dict:
        """What one degree costs, both ways, in kWh, money and grams of CO2.

        ``up`` is the extra a degree more comfort takes (warmer in winter,
        cooler in summer); ``down`` is what a degree of setback saves. Each
        is the twin's own difference between runs a degree apart, priced at
        the hours the extra running falls in, averaged by outdoor
        temperature. Before the twin is trusted, a degree-day regression of
        the actual energy stands in for kWh. The degree is the user's own
        (``degree_step`` in F). ``today_outdoor`` is today's full-day mean.
        """
        acc = acc or self.accuracy()
        gc = _gain_clamped(acc["gain"])
        trusted = acc["grade"] in TRUSTED_GRADES
        valid = self.valid_records()
        heating = heating_season(valid[-WINDOW_DAYS:])
        same = [r for r in valid if is_heating_day(r) == heating][-DEGREE_FIT_DAYS:]
        rows = [{"out": r["actual"]["out"], "e": actual_e(r)} for r in same if r["actual"]["out"] is not None]
        fit = fit_runtime_to_weather(
            rows,
            value=lambda d: d["e"],
            balance_range=HEAT_BALANCE_RANGE if heating else COOL_BALANCE_RANGE,
            cooling=not heating,
            active_threshold=0.5,
        )
        step = self.degree_step

        def c_reg(t_out: float, up: bool) -> float | None:
            """kWh of one degree from the regression: positive both ways."""
            if fit is None:
                return None
            b, slope = fit["balance"], fit["slope"]
            if heating:
                hi, lo = (b + step, b) if up else (b, b - step)
                return slope * (max(0.0, hi - t_out) - max(0.0, lo - t_out))
            hi, lo = (b, b - step) if up else (b + step, b)
            return slope * (max(0.0, t_out - lo) - max(0.0, t_out - hi))

        price_now = self._recent_weighted("price_w", price)
        co2_now = self._recent_weighted("co2_w", co2)
        # The month figure rests on the window's days of this season.
        recent = [r for r in same if r["actual"]["out"] is not None][-WINDOW_DAYS:]
        recent_dates = {r["date"] for r in recent}
        # What those days took, on the meter's scale as the twin's differences are.
        recent_e = sum(actual_e(r) for r in recent) / len(recent) if recent else 0.0

        def one_way(up: bool) -> dict:
            arm = "warmer" if up else "setback"
            days = []
            for r in same:
                if arm not in r["arms"] or r["actual"]["out"] is None:
                    continue
                ea, er = arm_e(r, arm), arm_e(r, "replay")
                sign = 1.0 if up else -1.0
                kwh = sign * (ea - er) / gc
                cost = _add_priced(0.0, r, arm, ea, er, gc, "price_w", price)
                grams = _add_priced(0.0, r, arm, ea, er, gc, "co2_w", co2)
                days.append(
                    (
                        r["date"],
                        r["actual"]["out"],
                        kwh,
                        None if cost is None else sign * cost,
                        None if grams is None else sign * grams,
                    )
                )
            bins: dict[int, list[tuple]] = defaultdict(list)
            for _, t, kwh, cost, grams in days:
                bins[int(math.floor(t / DEGREE_BIN_F) * DEGREE_BIN_F)].append((kwh, cost, grams))

            def mean(values: list) -> float | None:
                return None if not values or any(v is None for v in values) else sum(values) / len(values)

            bin_rows = [
                {
                    "bin": b,
                    "kwh": round(sum(v[0] for v in vals) / len(vals), 3),
                    "cost": _r(mean([v[1] for v in vals]), 3),
                    "co2_g": _r(mean([v[2] for v in vals]), 0),
                    "n": len(vals),
                }
                for b, vals in sorted(bins.items())
                if len(vals) >= DEGREE_MIN_BIN_DAYS
            ]
            today = {"kwh": None, "cost": None, "co2_g": None}
            source = None
            if today_outdoor is not None:
                b = int(math.floor(today_outdoor / DEGREE_BIN_F) * DEGREE_BIN_F)
                hit = next((row for row in bin_rows if row["bin"] == b), None)
                if hit is not None and trusted:
                    today = {"kwh": hit["kwh"], "cost": hit["cost"], "co2_g": hit["co2_g"]}
                    source = "twin"
                elif c_reg(today_outdoor, up) is not None:
                    today = {"kwh": c_reg(today_outdoor, up), "cost": None, "co2_g": None}
                    source = "regression"
                if today["kwh"] is not None:
                    if today["cost"] is None and price_now is not None:
                        today["cost"] = today["kwh"] * price_now
                    if today["co2_g"] is None and co2_now is not None:
                        today["co2_g"] = today["kwh"] * co2_now
            # The same degree over a month of the weather just had.
            month = {"kwh": None, "cost": None, "co2_g": None}
            last = [d for d in days if d[0] in recent_dates]
            if trusted and len(last) >= DEGREE_MONTH_MIN_DAYS:
                month["kwh"] = MONTH_DAYS * sum(d[2] for d in last) / len(last)
                for key, col in (("cost", 3), ("co2_g", 4)):
                    vals = [d[col] for d in last]
                    if all(v is not None for v in vals):
                        month[key] = MONTH_DAYS * sum(vals) / len(vals)
                month_source = "twin"
            elif fit is not None and len(recent) >= DEGREE_MONTH_MIN_DAYS:
                month["kwh"] = MONTH_DAYS * sum(c_reg(r["actual"]["out"], up) for r in recent) / len(recent)
                month_source = "regression"
            else:
                month_source = None
            if month["kwh"] is not None:
                if month["cost"] is None and price_now is not None:
                    month["cost"] = month["kwh"] * price_now
                if month["co2_g"] is None and co2_now is not None:
                    month["co2_g"] = month["kwh"] * co2_now
            share = None
            if month["kwh"] is not None and recent_e > 0:
                share = month["kwh"] / MONTH_DAYS / recent_e
            days = [d[1:] for d in days]
            return {
                "today_kwh": _r(today["kwh"], 3),
                "today_cost": _r(today["cost"], 3),
                "today_co2_g": _r(today["co2_g"], 0),
                "month_kwh": _r(month["kwh"], 1),
                "month_cost": _r(month["cost"], 2),
                "month_co2_g": _r(month["co2_g"], 0),
                "month_share": _r(share, 3),
                "month_days": len(last) if month_source == "twin" else len(recent) if month_source else 0,
                "month_source": month_source,
                "source": source,
                "bins": bin_rows if trusted else [],
                "days": days,
            }

        up, down = one_way(True), one_way(False)
        both = [(c, c_reg(t, True)) for t, c, _, _ in up.pop("days") if c > 0 and (c_reg(t, True) or 0) > 0]
        down.pop("days")
        k = None
        if fit is not None and fit["r2"] >= K_MIN_R2 and len(both) >= K_MIN_DAYS:
            k = sum(c for c, _ in both) / sum(cr for _, cr in both)
        return {
            "season": "heat" if heating else "cool",
            "step_f": step,
            "up": up,
            "down": down,
            "k": _r(k, 3),
            "fit": None
            if fit is None
            else {"balance": fit["balance"], "slope": fit["slope"], "intercept": fit["intercept"], "r2": fit["r2"]},
            # The comfort direction under the names the panel and sensor read.
            "today_kwh": up["today_kwh"],
            "today_cost": up["today_cost"],
            "source": up["source"],
            "bins": up["bins"],
        }

    def setback_depths(self, base_model: Any = None, price: float | None = None) -> dict | None:
        """What a setback of each depth saves, from the stored days run again.

        Every run holds the schedule's comfort setpoint and sets back by one
        of ``SETBACK_DEPTHS`` through the schedule's own setback hours
        (``setback_program``). Each depth is one continuous run across the
        kept days, with the thermostat's early start and backup heat rules as
        the twin has them, and is compared with the run that never sets back.
        A day that starts a chain is a warm-up and is not counted.

        Heavy (about a hundred day runs): call it from an executor on a copy.
        None until the twin is trusted and ``DEPTH_MIN_DAYS`` days count.
        """
        acc = self.accuracy()
        if acc["grade"] not in TRUSTED_GRADES:
            return None
        gc = _gain_clamped(acc["gain"])
        valid = self.valid_records()
        if not valid:
            return None
        heating = heating_season(valid[-WINDOW_DAYS:])
        cooling = not heating
        dates = [
            d
            for d in sorted(self.inputs)
            if self.in_era(d)
            and (rec := self.records.get(d)) is not None
            and rec.get("simulated")
            and rec.get("source") != "import"
            and not rec.get(OLD_MODEL_KEY)
            and is_heating_day(rec) == heating
            and self.inputs[d].indoor_start is not None
            and can_simulate(self.inputs[d])
        ][-DEPTH_DAYS:]
        if len(dates) < DEPTH_MIN_DAYS:
            return None
        typical = self.typical.get("heat" if heating else "cool") or build_typical_schedule(
            self.inputs.values(), dates[-1], self.tz
        )
        slots = typical["weekday"] if typical else typical_slots([self.inputs[d] for d in dates], self.tz)
        program = setback_program(slots, cooling)
        if program is None:
            return None
        step = self.degree_step
        preheat = self.preheat
        sums = {n: {"e": 0.0, "cost": 0.0, "aux_h": 0.0, "late_h": 0.0} for n in SETBACK_DEPTHS}
        priced = True
        counted = 0
        ends: dict[int, dict] = {}
        prev_date: str | None = None
        for d in dates:
            inputs = self.inputs[d]
            model = self.fit.model_for(inputs, base_model, self._thermostat_for(inputs))
            if model is None:
                ends, prev_date = {}, None
                continue
            linked = prev_date is not None and (date.fromisoformat(d) - date.fromisoformat(prev_date)).days == 1
            continuing = linked and len(ends) == len(SETBACK_DEPTHS)
            prev = self.inputs.get(prev_date) if linked else None
            sun = self.fit.sun_for(inputs, prev)
            watts = _watts_of(self.records[d])
            day: dict[int, dict] = {}
            for n in SETBACK_DEPTHS:
                start, stored = _start_of(ends.get(n) if continuing else None, inputs, prev)
                res = run_scenario(
                    model,
                    inputs,
                    depth_schedule(inputs, program, n * step, self.tz, cooling),
                    start,
                    sun,
                    preheat=preheat,
                    early_pace=self.early_pace_on(d),
                    stored=stored,
                )
                if res is None:
                    break
                hourly = hourly_kwh(res.heat_min_hourly, res.cool_min_hourly, res.aux_min_hourly, watts)
                rate = _priced(hourly, inputs)["price_w"]
                rate = price if rate is None else rate
                e = energy_kwh(res.heat_h, res.cool_h, res.aux_h, watts)
                day[n] = {
                    "e": e,
                    "cost": None if rate is None else e * rate,
                    "aux_h": res.aux_h,
                    "late_h": comfort_miss_hours(res.indoor_hourly, inputs, program, self.tz, cooling),
                    "end": res.end_temp,
                    "stored": res.end_stored,
                }
            if len(day) < len(SETBACK_DEPTHS):
                ends, prev_date = {}, None
                continue
            ends, prev_date = day, d
            if not continuing:
                continue
            counted += 1
            for n in SETBACK_DEPTHS:
                for key in ("e", "aux_h", "late_h"):
                    sums[n][key] += day[n][key]
                if day[n]["cost"] is None:
                    priced = False
                else:
                    sums[n]["cost"] += day[n]["cost"]
        if counted < DEPTH_MIN_DAYS:
            return None
        hold = sums[SETBACK_DEPTHS[0]]
        rows = [
            {
                "depth": n,
                "saved_kwh": _r((hold["e"] - sums[n]["e"]) / gc / counted, 3),
                "saved_cost": _r((hold["cost"] - sums[n]["cost"]) / gc / counted, 3) if priced else None,
                "aux_h": _r(sums[n]["aux_h"] / counted, 2),
                "late_h": _r(sums[n]["late_h"] / counted, 2),
            }
            for n in SETBACK_DEPTHS
        ]
        window = program["window"]
        # The setback hours as local minutes of the day: where they start and end.
        edges = [i for i in range(len(window)) if window[i] and not window[i - 1]]
        stops = [i for i in range(len(window)) if not window[i] and window[i - 1]]
        per_slot = 24 * 60 // len(window)
        return {
            "season": "heat" if heating else "cool",
            "step_f": step,
            "comfort_f": program["comfort"],
            "hours": _r(program["hours"], 2),
            "starts": [i * per_slot for i in edges],
            "ends": [i * per_slot for i in stops],
            "from_schedule": program["from_schedule"],
            "own_depth_f": _r(program["own_depth"], 1),
            "days": counted,
            "hold_kwh": _r(hold["e"] / gc / counted, 2),
            "hold_cost": _r(hold["cost"] / gc / counted, 2) if priced else None,
            "rows": rows,
        }

    def what_ifs(self, base_model: Any = None, price: float | None = None) -> dict | None:
        """What a few changes to the schedule and the thermostat would save.

        The stored days are run again as they were (the real setpoints, the
        thermostat's early start and strip rule as the twin has them), and
        once more for each change:

        * ``later``: each morning step up in heat an hour later.
        * ``no_early``: the thermostat does not start early for a scheduled
          step (only when it is seen to).
        * ``strips_lower``: strip heat locked out ``WHATIF_STRIP_CUT_F``
          further down (only when strips ran on these days).

        Each is one continuous run across the days, compared with the run
        that changes nothing. ``short_h`` is the extra time the house spends
        over a degree off the setpoints it was really given: what the saving
        costs in comfort. Heating season only for now.

        Heavy: call it from an executor on a copy. None until the twin is
        trusted and ``DEPTH_MIN_DAYS`` days count.
        """
        acc = self.accuracy()
        if acc["grade"] not in TRUSTED_GRADES:
            return None
        gc = _gain_clamped(acc["gain"])
        valid = self.valid_records()
        if not valid or not heating_season(valid[-WINDOW_DAYS:]):
            return None
        dates = [
            d
            for d in sorted(self.inputs)
            if self.in_era(d)
            and (rec := self.records.get(d)) is not None
            and rec.get("simulated")
            and rec.get("source") != "import"
            and not rec.get(OLD_MODEL_KEY)
            and is_heating_day(rec)
            and self.inputs[d].indoor_start is not None
            and can_simulate(self.inputs[d])
        ][-DEPTH_DAYS:]
        if len(dates) < DEPTH_MIN_DAYS:
            return None
        preheat = self.preheat
        rule = self.fit.aux_rule(self.thermostat or None) if self.fit is not None else None
        lockout = rule.get("lockout_f") if rule else None
        keys = ["base", "later"]
        if preheat:
            keys.append("no_early")
        if lockout is not None:
            keys.append("strips_lower")
        sums = {k: {"e": 0.0, "cost": 0.0, "aux_h": 0.0, "short_h": 0.0, "changed": 0} for k in keys}
        priced = True
        counted = 0
        ends: dict[str, dict] = {}
        prev_date: str | None = None
        for d in dates:
            inputs = self.inputs[d]
            thermostat = self._thermostat_for(inputs)
            model = self.fit.model_for(inputs, base_model, thermostat)
            if model is None:
                ends, prev_date = {}, None
                continue
            linked = prev_date is not None and (date.fromisoformat(d) - date.fromisoformat(prev_date)).days == 1
            continuing = linked and len(ends) == len(keys)
            prev = self.inputs.get(prev_date) if linked else None
            sun = self.fit.sun_for(inputs, prev)
            watts = _watts_of(self.records[d])
            real = replay_schedule(inputs)
            later = later_schedule(inputs, self.tz)
            runs: dict[str, tuple] = {
                "base": (model, real, preheat, False),
                "later": (model, later or real, preheat, later is not None),
            }
            if "no_early" in keys:
                runs["no_early"] = (model, real, False, True)
            if "strips_lower" in keys:
                lower = self.fit.model_for(
                    inputs,
                    base_model,
                    {**(thermostat or {}), "aux_max_outdoor_f": lockout - WHATIF_STRIP_CUT_F},
                )
                runs["strips_lower"] = (lower or model, real, preheat, lower is not None)
            day: dict[str, dict] = {}
            for key in keys:
                run_model, schedule, early, changed = runs[key]
                start, stored = _start_of(ends.get(key) if continuing else None, inputs, prev)
                res = run_scenario(
                    run_model,
                    inputs,
                    schedule,
                    start,
                    sun,
                    preheat=early,
                    early_pace=self.early_pace_on(d),
                    stored=stored,
                )
                if res is None:
                    break
                hourly = hourly_kwh(res.heat_min_hourly, res.cool_min_hourly, res.aux_min_hourly, watts)
                rate = _priced(hourly, inputs)["price_w"]
                rate = price if rate is None else rate
                e = energy_kwh(res.heat_h, res.cool_h, res.aux_h, watts)
                day[key] = {
                    "e": e,
                    "cost": None if rate is None else e * rate,
                    "aux_h": res.aux_h,
                    "short_h": res.off_setpoint_h,
                    "end": res.end_temp,
                    "stored": res.end_stored,
                    "changed": changed,
                }
            if len(day) < len(keys):
                ends, prev_date = {}, None
                continue
            ends, prev_date = day, d
            if not continuing:
                continue
            counted += 1
            for key in keys:
                for field_name in ("e", "aux_h", "short_h"):
                    sums[key][field_name] += day[key][field_name]
                sums[key]["changed"] += 1 if day[key]["changed"] else 0
                if day[key]["cost"] is None:
                    priced = False
                else:
                    sums[key]["cost"] += day[key]["cost"]
        if counted < DEPTH_MIN_DAYS:
            return None
        base = sums["base"]
        rows = []
        for key in keys[1:]:
            got = sums[key]
            # A change that touched too few days says nothing about a month.
            if got["changed"] < max(3, counted // 3):
                continue
            row = {
                "key": key,
                "saved_kwh": _r((base["e"] - got["e"]) / gc / counted, 3),
                "saved_cost": _r((base["cost"] - got["cost"]) / gc / counted, 3) if priced else None,
                "aux_h": _r((got["aux_h"] - base["aux_h"]) / counted, 2),
                "short_h": _r((got["short_h"] - base["short_h"]) / counted, 2),
                "days_changed": got["changed"],
            }
            if key == "later":
                row["minutes"] = LATER_STEP_MINUTES
            if key == "strips_lower":
                row["from_f"] = _r(lockout, 1)
                row["to_f"] = _r(lockout - WHATIF_STRIP_CUT_F, 1)
            rows.append(row)
        return {
            "season": "heat",
            "days": counted,
            "base_kwh": _r(base["e"] / gc / counted, 2),
            "base_cost": _r(base["cost"] / gc / counted, 2) if priced else None,
            "base_aux_h": _r(base["aux_h"] / counted, 2),
            "rows": rows,
        }

    def _recent_weighted(self, key: str, fallback: float | None) -> float | None:
        """The window's actual energy-weighted price (or intensity); ``fallback`` without any."""
        num = den = 0.0
        for r in self.window():
            value = r["actual"].get(key)
            if value is None:
                continue
            e = actual_e(r)
            num += e * value
            den += e
        return num / den if den > 0 else fallback

    def lifetime(self, price: float | None = None, co2: float | None = None) -> dict | None:
        """The optimizer's effect over every stored day it ran: kWh, money, grams.

        Each day's usual-schedule run minus what happened, gain-corrected
        like the 30-day figure. None until the twin is trusted.
        """
        acc = self.accuracy()
        if acc["grade"] not in TRUSTED_GRADES:
            return None
        gc = _gain_clamped(acc["gain"])
        recs = [r for r in self.valid_records(all_eras=True) if "schedule" in r["arms"]]
        kwh = 0.0
        cost: float | None = 0.0
        grams: float | None = 0.0
        for r in recs:
            es, er = arm_e(r, "schedule"), arm_e(r, "replay")
            kwh += (es - er) / gc
            cost = _add_priced(cost, r, "schedule", es, er, gc, "price_w", price)
            grams = _add_priced(grams, r, "schedule", es, er, gc, "co2_w", co2)
        return {
            "kwh": round(kwh, 2),
            "cost": _r(cost, 2),
            "co2_g": _r(grams, 0),
            "days": len(recs),
            "since": recs[0]["date"] if recs else None,
        }

    # -- section 5.4 -------------------------------------------------------

    def aux_stats(self, today: str | None = None) -> dict:
        win = self.window()
        valid = self.valid_records()
        t = date.fromisoformat(today) if today else (date.fromisoformat(valid[-1]["date"]) if valid else date.today())
        season_start = date(t.year if t.month >= SEASON_START_MONTH else t.year - 1, SEASON_START_MONTH, 1)
        season = [r for r in valid if date.fromisoformat(r["date"]) >= season_start]

        def block(recs: list[dict]) -> dict:
            classes = {"recovery": 0.0, "cold": 0.0, "other": 0.0}
            kwh = dict.fromkeys(classes, 0.0)
            # Money and carbon by cause, at each day's own price and intensity.
            # None once any day with strip heat lacks one.
            cost: dict[str, float | None] = dict.fromkeys(classes, 0.0)
            co2: dict[str, float | None] = dict.fromkeys(classes, 0.0)
            aux_kwh = e_total = 0.0
            bins: dict[int, float] = defaultdict(float)
            days_with = 0
            for r in recs:
                w = _watts_of(r)
                for c in classes:
                    h = r.get("aux", {}).get(c, 0.0)
                    classes[c] += h
                    kwh[c] += h * w.aux / 1000.0
                    if h > 0:
                        for totals, key in ((cost, "price_w"), (co2, "co2_w")):
                            rate = r["actual"].get(key)
                            if totals[c] is not None:
                                totals[c] = None if rate is None else totals[c] + h * w.aux / 1000.0 * rate
                aux_kwh += r["actual"]["aux_h"] * w.aux / 1000.0
                e_total += actual_e(r)
                for b, h in (r.get("aux_bins") or {}).items():
                    bins[int(b)] += h
                days_with += r["actual"]["aux_h"] > 0
            return {
                "classes": {c: round(v, 2) for c, v in classes.items()},
                "kwh": {c: round(v, 1) for c, v in kwh.items()},
                "cost": {c: _r(v, 2) for c, v in cost.items()},
                "co2_g": {c: _r(v, 0) for c, v in co2.items()},
                "share": round(aux_kwh / e_total, 3) if e_total > 0 else None,
                "bins": [{"bin": b, "hours": round(h, 2)} for b, h in sorted(bins.items())],
                "days_with_aux": days_with,
            }

        replay_aux = sum(r["arms"]["replay"]["aux_h"] for r in win)
        actual_aux = sum(r["actual"]["aux_h"] for r in win)
        plan_recs = [r for r in win if "plan" in r["arms"]]
        sources = {(r.get("watts") or {}).get("aux_source") for r in win}
        assumed = "assumed" in sources
        return {
            "window": block(win),
            "season": block(season),
            # "fitted": the strip size was learned from the whole-home meter.
            "kwh_label": "assumed" if assumed else ("fitted" if sources == {"fitted"} else "configured"),
            "days": [
                {"d": r["date"], **{c: round(r.get("aux", {}).get(c, 0.0), 2) for c in ("recovery", "cold", "other")}}
                for r in win
            ],
            "twin": {
                "replay_h": round(replay_aux, 2),
                "actual_h": round(actual_aux, 2),
                "plan_h": round(sum(r["arms"]["plan"]["aux_h"] for r in plan_recs), 2) if plan_recs else None,
                "plan_replay_h": round(sum(r["arms"]["replay"]["aux_h"] for r in plan_recs), 2) if plan_recs else None,
            },
        }

    # -- section 5.5 -------------------------------------------------------

    def year_over_year(self, watts: Watts) -> list[dict]:
        """Same weather, last year: one row per month with enough data."""
        all_valid = self.valid_records(include_import=True)
        daily = [
            {
                "date": date.fromisoformat(r["date"]),
                "out": r["actual"]["out"],
                "in": r["actual"]["in"],
                "e": energy_kwh(r["actual"]["heat_h"], r["actual"]["cool_h"], r["actual"]["aux_h"], watts),
                "heating": is_heating_day(r),
            }
            for r in all_valid
            if r["actual"]["out"] is not None and r["actual"]["in"] is not None
        ]
        if not daily:
            return []
        latest = max(d["date"] for d in daily)
        months: dict[str, list[dict]] = defaultdict(list)
        for d in daily:
            if (latest - d["date"]).days < 365:
                months[d["date"].strftime("%Y-%m")].append(d)
        rows = []
        for month, cur in sorted(months.items()):
            if len(cur) < YOY_MIN_DAYS:
                continue
            heating = sum(d["heating"] for d in cur) * 2 >= len(cur)
            mid = sorted(d["date"] for d in cur)[len(cur) // 2]
            prior = [
                d
                for d in daily
                if YOY_PRIOR_MIN_AGE <= (mid - d["date"]).days <= YOY_PRIOR_MAX_AGE and d["heating"] == heating
            ]
            if len(prior) < YOY_MIN_PRIOR:
                continue
            row = _yoy_month(month, cur, prior, heating)
            if row is not None:
                rows.append(row)
        return rows

    # -- today so far ------------------------------------------------------

    # -- payload (section 8) -----------------------------------------------

    def payload(
        self,
        now: datetime,
        *,
        rate: float | None = None,
        co2: float | None = None,
        today_outdoor: float | None = None,
        base_model: Any = None,
        ref_heat: float = DEFAULT_REFERENCE_HEAT_F,
        ref_cool: float = DEFAULT_REFERENCE_COOL_F,
    ) -> dict:
        """Everything the Savings tab and the twin sensors read.

        ``rate`` and ``co2`` (the current price and the fixed or current
        intensity) price a day that recorded none.
        """
        acc = self.accuracy()
        deg = self.degree(today_outdoor, acc, price=rate, co2=co2)
        k = deg["k"]
        arms = self.arm_stats(acc, k, price=rate, co2=co2)
        band = _band(acc["gain"], k)
        win = self.window()
        # The newest valid day's constants; before any day is valid, the
        # newest stored day's, which were resolved the same way. A fixed
        # 3500/3500 placeholder here read as the twin's actual watts.
        if win:
            watts = _watts_of(win[-1])
        elif self.records:
            watts = _watts_of(self.records[max(self.records)])
        else:
            watts = Watts(3500.0, 3500.0, 10000.0)

        def neg(value: float | None) -> float | None:
            return None if value is None else -value

        ref = arms.get("reference")
        saved = ref["delta_kwh"] if ref else None
        pct = (saved / ref["est_kwh"]) if ref and saved is not None and ref["est_kwh"] else None
        effect = None
        if "schedule" in arms:
            # Days the optimizer ran: what your usual schedule would have used, minus what it did.
            st = arms["schedule"]
            effect = {"key": "schedule", "kwh": st["delta_kwh"], "cost": st["delta_cost"], "co2_g": st["delta_co2_g"]}
            effect["days"] = st["days"]
        elif "plan" in arms:
            # Days it only watched: what following its plan would have saved.
            st = arms["plan"]
            effect = {"key": "plan", "kwh": neg(st["delta_kwh"]), "cost": neg(st["delta_cost"])}
            effect["co2_g"] = neg(st["delta_co2_g"])
            effect["days"] = st["days"]
        if effect is not None:
            effect["band"] = band
            effect["kwh"] = _r(effect["kwh"], 1)
            effect["cost"] = _r(effect["cost"], 2)
            effect["co2_g"] = _r(effect["co2_g"], 0)

        cooling = not heating_season(win)
        arm_rows = []
        for key in ARM_ORDER:
            st = arms.get(key)
            if st is None:
                continue
            arm_rows.append(
                {
                    "key": key,
                    "label": _arm_label(key, cooling, ref_heat, ref_cool),
                    "short": _arm_label(key, cooling, ref_heat, ref_cool, short=True),
                    "kwh_day": _r(st["kwh_day"], 2),
                    "delta_kwh": _r(st["delta_kwh"], 1) if key != "replay" else None,
                    "delta_cost": _r(st["delta_cost"], 2) if key != "replay" else None,
                    "delta_co2_g": _r(st["delta_co2_g"], 0) if key != "replay" else None,
                    "aux_h": _r(st["aux_h"], 2),
                    "indoor_mean": _r(st["indoor_mean"], 1),
                    "off_setpoint_h": _r(st["off_setpoint_h"], 2),
                    "days": st["days"],
                }
            )
        if win:
            n = len(win)
            arm_rows.append(
                {
                    "key": "actual",
                    "label": "Actual",
                    "short": "Actual",
                    "kwh_day": _r(sum(actual_e(r) for r in win) / n, 2),
                    "delta_kwh": None,
                    "delta_cost": None,
                    "delta_co2_g": None,
                    "aux_h": _r(sum(r["actual"]["aux_h"] for r in win) / n, 2),
                    "indoor_mean": _r(sum(r["actual"]["in"] or 0 for r in win) / n, 1),
                    "off_setpoint_h": None,
                    "days": n,
                }
            )

        imported = [r for r in self.valid_records(include_import=True) if r.get("source") == "import"]
        imp = accuracy(imported) if imported else None

        bins: dict[int, list] = defaultdict(lambda: [0.0, 0.0, 0])
        for r in win:
            if r["actual"]["out"] is None:
                continue
            b = int(math.floor(r["actual"]["out"] / 10) * 10)
            bins[b][0] += actual_e(r)
            bins[b][1] += arm_e(r, "replay")
            bins[b][2] += 1
        by_outdoor = [
            {"bin": b, "error": round((v[1] - v[0]) / v[0], 3) if v[0] > 0 else None, "n": v[2]}
            for b, v in sorted(bins.items())
        ]

        key = "heat" if heating_season(win) else "cool"
        act_h = [0.0] * 24
        rep_h = [0.0] * 24
        n_h = 0
        for r in win:
            inp = self.inputs.get(r["date"])
            hourly = r.get("replay_hourly")
            if inp is None or hourly is None or inp.hours != 24:
                continue
            src = inp.heat_min if key == "heat" else inp.cool_min
            for h in range(24):
                act_h[h] += src[h]
                rep_h[h] += hourly[key][h]
            n_h += 1
        by_hour = (
            [{"hour": h, "actual": round(act_h[h] / n_h, 1), "replay": round(rep_h[h] / n_h, 1)} for h in range(24)]
            if n_h
            else []
        )

        daily = []
        for d, r in sorted(self.records.items())[-DAILY_DAYS:]:
            daily.append(
                {
                    "d": d,
                    "actual": round(actual_e(r), 2),
                    "replay": _r(arm_e(r, "replay"), 2),
                    "out": r["actual"]["out"],
                    "controlled": r["actual"]["controlled"],
                    "warmup": bool(r.get("warmup")),
                    "valid": is_valid(r),
                    "source": r.get("source"),
                }
            )

        aux = self.aux_stats(now.astimezone(self.tz).date().isoformat())

        return {
            "grade": acc["grade"],
            "days": acc["days"],
            "days_needed": GRADE_MIN_DAYS,
            "gain": _r(acc["gain"], 3),
            "daily_error": _r(acc["daily_error"], 3),
            "indoor_mae": _r(acc["indoor_mae"], 2),
            "comp_gain": _r(acc["comp_gain"], 3),
            "aux_gain": _r(acc["aux_gain"], 3),
            # Days with strips so far, while there are too few to judge them.
            "aux_check": {"days": acc["aux_days"], "needed": AUX_GAIN_MIN_DAYS} if acc["aux_open"] else None,
            "imported": None
            if imp is None
            else {"days": imp["days"], "gain": _r(imp["gain"], 3), "daily_error": _r(imp["daily_error"], 3)},
            "watts": {
                "heat": round(watts.heat),
                "cool": round(watts.cool),
                "aux": round(watts.aux),
                "heat_source": watts.heat_source,
                "cool_source": watts.cool_source,
                "aux_source": watts.aux_source,
            },
            "reference": {
                "heat_f": ref_heat,
                "cool_f": ref_cool,
                "saved_kwh": _r(saved, 1),
                "saved_cost": _r(ref["delta_cost"], 2) if ref else None,
                "saved_co2_g": _r(ref["delta_co2_g"], 0) if ref else None,
                "pct": _r(pct, 3),
                "band": round(band, 3),
                "days": ref["days"] if ref else 0,
            },
            "effect": effect,
            "arms": arm_rows,
            "degree": deg,
            "setback": self.depth,
            "whatifs": self.whatifs,
            "aux": aux,
            "yoy": self.year_over_year(watts),
            "daily": daily,
            "by_outdoor": by_outdoor,
            "by_hour": by_hour,
            "by_hour_mode": key,
            "model": self.fit.summary(),
            "rate": rate,
            "co2": co2,
            "lifetime": self.lifetime(price=rate, co2=co2),
            "era": self.era_change(rate, co2),
        }

    # -- persistence -------------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "version": SCHEMA_VERSION,
            "inputs": {d: i.to_dict() for d, i in self.inputs.items()},
            "records": self.records,
            "fit": self.fit.to_dict(),
            "open": self._open.to_dict() if self._open is not None else None,
            "last_sample": self._last_sample.isoformat() if self._last_sample else None,
            "heat_run_min": self._heat_run_min,
            "staged_min": self._stage.minutes,
            "strips_running": self._stage.running,
            "air": {k: [round(u, 3) for u in v] for k, v in self.air.units.items()},
            "blowing": self._blowing,
            "starts": self.starts.to_dict(),
            "metered_backfilled": self.metered_backfilled,
            "degree_step": self.degree_step,
            "typical": self.typical,
            "era_start": self.era_start,
            "era_checkpoint": self.era_checkpoint,
            "prior_fit": self.prior_fit.to_dict() if self.prior_fit is not None else None,
            "prior": self.prior,
            "watts_frozen_before": self.watts_frozen_before,
            "thermostat": dict(self.thermostat),
        }

    @classmethod
    def from_dict(
        cls, data: dict | None, tz: tzinfo | str, lat: float | None = None, lon: float | None = None
    ) -> TwinLedger:
        data = data or {}
        if data and int(data.get("version") or 1) < SCHEMA_VERSION:
            # Version 1 fitted the house model on the thermostat's reading and
            # mixed it with imported Ecobee readings that cannot be separated
            # again. Start over on H + b; the recorder backfill refills the
            # last ten days and an export can be imported again.
            _LOGGER.warning(
                "Twin history dropped: it is in format %s and this version reads %d",
                data.get("version"),
                SCHEMA_VERSION,
            )
            data = {}
        fit = TwinFit.from_dict(data.get("fit") or {}, lat=lat, lon=lon)
        out = cls(tz, fit.lat, fit.lon)
        out.fit = fit
        out.inputs = {d: DayInputs.from_dict(v) for d, v in (data.get("inputs") or {}).items()}
        out.records = {d: dict(v) for d, v in (data.get("records") or {}).items()}
        if data.get("open"):
            try:
                out._open = _LiveDay.from_dict(data["open"], out.tz)
            except (KeyError, ValueError, TypeError):
                out._open = None
        if data.get("last_sample"):
            try:
                out._last_sample = datetime.fromisoformat(data["last_sample"])
            except ValueError:
                out._last_sample = None
        out._heat_run_min = float(data.get("heat_run_min", 0.0))
        # A version that kept no count: the compressor's run is the nearest thing to it.
        out._stage = StageClock(float(data.get("staged_min", out._heat_run_min)), bool(data.get("strips_running")))
        out.air = MovingAir(data.get("air"))
        try:
            out.starts = StartWatch.from_dict(data.get("starts"))
        except (KeyError, ValueError, TypeError, AttributeError):
            _LOGGER.warning("The record of past start times could not be read; it starts over", exc_info=True)
        out._blowing = data.get("blowing") or None
        out.metered_backfilled = bool(data.get("metered_backfilled", False))
        out.degree_step = float(data.get("degree_step", 1.0) or 1.0)
        typical = data.get("typical")
        out.typical = typical if isinstance(typical, dict) else {}
        out.era_start = data.get("era_start") or None
        out.era_checkpoint = data.get("era_checkpoint") or None
        out.watts_frozen_before = data.get("watts_frozen_before") or None
        out.thermostat = dict(data["thermostat"]) if isinstance(data.get("thermostat"), dict) else {}
        out.prior = data.get("prior") if isinstance(data.get("prior"), dict) else {}
        if data.get("prior_fit"):
            out.prior_fit = TwinFit.from_dict(data["prior_fit"], lat=fit.lat, lon=fit.lon)
        carry_stored(out.inputs.values())
        if out.fit.before_stored_heat:
            out.fit.relearn(i for d, i in out.inputs.items() if out.in_era(d))
        out.share_recent()
        return out


def _priced(kwh_by_hour: list[float], inputs: DayInputs) -> dict:
    """The day's energy-weighted price and carbon intensity for one run's hourly energy.

    Stored rather than the cost itself, so a later change to the watt
    constants (fill_metered) prices the new energy at the same hours.
    """
    price = weighted_mean(inputs.price, kwh_by_hour) if inputs.price else None
    co2 = weighted_mean(inputs.co2, kwh_by_hour) if inputs.co2 else None
    return {"price_w": _r(price, 5), "co2_w": _r(co2, 1)}


def _start_of(before: dict | None, inputs: DayInputs, prev: DayInputs | None) -> tuple[float, float | None]:
    """``(house, stored heat)`` a run starts the day with: where the same run ended the day before, else the real house's."""
    start = (before or {}).get("end")
    if start is None:
        return inputs.indoor_start, stored_at_start(inputs, prev)
    stored = before.get("stored")
    # A run kept by a version without stored heat: the real house's, moved by as much as the air was.
    if stored is None:
        real = stored_at_start(inputs, prev)
        stored = start if real is None or inputs.indoor_start is None else real + start - inputs.indoor_start
    return start, stored


def _arm_summary(res: DayResult, inputs: DayInputs, watts: Watts) -> dict:
    kwh = hourly_kwh(res.heat_min_hourly, res.cool_min_hourly, res.aux_min_hourly, watts)
    return {
        "heat_h": round(res.heat_h, 3),
        "cool_h": round(res.cool_h, 3),
        "aux_h": round(res.aux_h, 3),
        "in": round(res.indoor_mean, 2),
        "off_h": round(res.off_setpoint_h, 2),
        "end": round(res.end_temp, 3),
        **({} if res.end_stored is None else {"stored": res.end_stored}),
        **_priced(kwh, inputs),
    }


def _yoy_month(month: str, cur: list[dict], prior: list[dict], heating: bool) -> dict | None:
    rng = range(45, 71) if heating else range(60, 81)
    fit_a = fit_runtime_to_weather(
        prior,
        value=lambda d: d["e"],
        balance_range=rng,
        cooling=not heating,
        min_days=YOY_MIN_PRIOR,
        active_threshold=0.5,
    )
    if fit_a is None or fit_a["r2"] < YOY_MIN_R2:
        return None

    def drv(d: dict, dd: float) -> float:
        bal = d["in"] - dd
        return max(0.0, bal - d["out"]) if heating else max(0.0, d["out"] - bal)

    fit_b = fit_runtime_to_weather(
        prior,
        value=lambda d: d["e"],
        balance_range=YOY_D_RANGE,
        driver=drv,
        min_days=YOY_MIN_PRIOR,
        active_threshold=0.5,
    )

    def pred_a(d: dict) -> float:
        x = max(0.0, fit_a["balance"] - d["out"]) if heating else max(0.0, d["out"] - fit_a["balance"])
        return max(0.0, fit_a["intercept"] + fit_a["slope"] * x)

    sum_e = sum(d["e"] for d in cur)
    sum_a = sum(pred_a(d) for d in cur)
    if sum_a <= 0:
        return None
    total = sum_e / sum_a - 1
    house = None
    if fit_b is not None:
        sum_b = sum(max(0.0, fit_b["intercept"] + fit_b["slope"] * drv(d, fit_b["balance"])) for d in cur)
        if sum_b > 0:
            house = sum_e / sum_b - 1
    # Band from fit A's residuals on the prior days, autocorrelation-inflated.
    pr = sorted(prior, key=lambda d: d["date"])
    res = [d["e"] - pred_a(d) for d in pr]
    n = len(cur)
    mean = sum(res) / len(res)
    sd = math.sqrt(sum((x - mean) ** 2 for x in res) / max(1, len(res) - 1))
    num = sum((res[i] - mean) * (res[i - 1] - mean) for i in range(1, len(res)))
    den = sum((x - mean) ** 2 for x in res)
    rho = max(0.0, min(0.8, num / den)) if den > 0 else 0.0
    band = 1.64 * sd * math.sqrt(n * (1 + rho) / (1 - rho)) / sum_a
    return {
        "month": month,
        "total": round(total, 4),
        "house": None if house is None else round(house, 4),
        "setpoints": None if house is None else round(total - house, 4),
        "band": round(band, 4),
        "within_noise": abs(total) < band,
        "n": n,
        "r2": fit_a["r2"],
    }


def replay_twin_history(ledger: TwinLedger, series: dict[str, Any]) -> list:
    """Feed recorder series through ``ledger.record_cycle``; return finished days.

    ``house`` and ``offset`` are H and the thermostat offset samples, built
    from the recorder by the same IndoorSignal as live cycles. Days come back
    with ``source = "recorder"`` and no plan rows.
    """
    finished = []
    grid = series["grid"]
    power = series.get("power") or [None] * len(grid)
    offsets = series.get("offset") or [None] * len(grid)
    co2 = series.get("co2") or [None] * len(grid)
    price = series.get("price") or [None] * len(grid)
    for i, instant in enumerate(grid):
        indoor = series["house"][i]
        action = series["action"][i]
        if indoor is None and action is None:
            continue
        mode = series["mode"][i]
        watts = power[i]
        res = ledger.record_cycle(
            instant,
            indoor_temp=indoor,
            offset=offsets[i],
            co2=co2[i],
            price=price[i],
            outdoor_temp=series["outdoor"][i],
            hvac_mode=mode,
            target_temp=series["temperature"][i],
            target_low=series["target_low"][i],
            target_high=series["target_high"][i],
            hvac_action=action,
            aux_active=bool(series["aux"][i]),
            power_watts=watts,
            power_measured=watts is not None,
        )
        if res is not None:
            day, next_top = res
            day.source = "recorder"
            finished.append((day, next_top))
    return finished
