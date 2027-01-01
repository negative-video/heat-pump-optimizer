"""Digital twin engine: day inputs, scenario arms, one-day simulation.

Pure Python, no Home Assistant imports (like ``dashboard_archive.py``).
See ``docs/internal/TWIN_STATS_SPEC.md`` for the design of record.

The design rule everything here serves: a simulated house is only ever
compared against another run of the same simulated house. The ``replay``
arm follows the real setpoints and is both the control for every other arm
and the accuracy test (graded against real runtime). Energy comes from
runtime times fixed watt constants that are the same on every side of every
comparison, so a wrong constant cancels.

The model is normally the fitted ``TwinHouseModel`` (``twin_house.py``);
any ``PerformanceModel`` also works. Known limits (stated, not fixed here):

* One thermal node: stored heat appears only through the twin house model's
  delayed sun terms.
* Sun is clear-sky scaled by cloud cover.
* A compressor run that crosses midnight restarts the aux runtime count.
"""

from __future__ import annotations

import csv
import math
import statistics
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

from .data_types import ForecastPoint, ScheduleEntry
from .moving_air import AirTracker, MovingAir, blown
from .performance_model import PerformanceModel
from .thermal_simulator import STAGE_SETPOINT_RISE_F, ThermalSimulator

STEP_MINUTES = 5
STEPS_PER_HOUR = 60 // STEP_MINUTES

# A day with fewer hourly outdoor readings than this is not simulated.
MIN_OUTDOOR_HOURS = 20

# Minimum covered minutes for an imported day to be kept (20 hours of rows).
MIN_IMPORT_COVERED_MIN = 1200

# Arm eligibility on how much of the day the optimizer was writing setpoints.
PLAN_MAX_CONTROLLED = 0.1
SCHEDULE_MIN_CONTROLLED = 0.9

# The plan arm is skipped when "no plan entry" rows cover more than this.
PLAN_MAX_UNCOVERED_MIN = 120

# Reference hold defaults (options twin_reference_heat_f / _cool_f).
DEFAULT_REFERENCE_HEAT_F = 72.0
DEFAULT_REFERENCE_COOL_F = 72.0
# Minimum gap between heat and cool in a heat_cool reference hold.
REFERENCE_DEADBAND_F = 2.0

# Comfort yardstick: hours more than this beyond the household's setpoint.
OFF_SETPOINT_MARGIN_F = 1.0

# Typical schedule (section 4.2).
TYPICAL_SLOT_MINUTES = 15
TYPICAL_SLOTS = 24 * 60 // TYPICAL_SLOT_MINUTES
TYPICAL_MAX_DAYS = 28
TYPICAL_MAX_AGE_DAYS = 60
TYPICAL_MIN_WEEKDAYS = 5
TYPICAL_MIN_WEEKEND = 2

# Aux run classification (section 5.4).
RECOVERY_STEP_F = 1.5
RECOVERY_BEFORE_MIN = 60
RECOVERY_AFTER_MIN = 180
DEFAULT_AUX_THRESHOLD_F = 35.0
# Smart recovery ramps the heat setpoint up in small increments (0.1 to
# 0.9 F every 5 minutes on an Ecobee) instead of one jump. Rises separated by
# no more than this many minutes are merged into one step before testing it
# against RECOVERY_STEP_F; a single jump is the degenerate one-row case.
RECOVERY_RAMP_GAP_MIN = 60

AUX_CLASSES = ("recovery", "cold", "other")

# Early start (the thermostat begins ahead of a scheduled step, while the
# setpoint it reports stays put). Whether this thermostat does it is read
# from the day records: the hour before a step either shows the system
# running with the house already past the old setpoint, or shows it idle
# with the house well short of the new one.
PREHEAT_MIN_RUN_MIN = 10.0  # running at least this long before the step
PREHEAT_PAST_F = 0.5  # and the house this far past the old setpoint: an early start
PREHEAT_SHORT_F = 1.5  # idle with the house this far short of the new one: no early start
PREHEAT_IDLE_MIN = 5.0
PREHEAT_LEARN_STEPS = 14  # the most recent steps that say either way
PREHEAT_MIN_SEEN = 3
EARLY_STARTS_USED = 5  # the pace is the median of this many recent early starts
EARLY_STARTS_MIN = 3
EARLY_MIN_GAP_F = 1.5  # a start with less than this to make up says little about the pace
EARLY_MIN_LEAD_MIN = 10.0
EARLY_SAME_STEP_MIN = 10.0  # the same scheduled step on another day falls within this
EARLY_STEP_DAYS = 3  # a step seen on fewer days is a change by hand, which it cannot see coming
EARLY_RAMP_MIN = 15.0  # rises this soon after a step belong to it
EARLY_HELD_F = 0.3  # started within this of the old setpoint: it may have been holding it
EARLY_HELD_MAX_MIN = 150.0  # and ran this long: a cold night's holding, not an early start
EARLY_BREAK_MIN = 15.0  # an hour with no more rest than this (a fan break, say) ran right through

MODES = ("heat", "cool", "heat_cool", "off")

# Beestat "System Mode" to thermostat hvac_mode.
# Beestat's system modes. "auxiliary_heat" is emergency heat: strips only,
# still holding the heat setpoint.
_BEESTAT_MODES = {"heat": "heat", "cool": "cool", "auto": "heat_cool", "off": "off", "auxiliary_heat": "heat"}
# Share of a day's rows that must carry room sensor readings for the day to
# be fitted on H. Beestat keeps about three months of sensor data against a
# year of thermostat data; older days hold only the thermostat's reading.
IMPORT_HOUSE_MIN_SHARE = 0.8
# A median indoor reading below this is a Celsius export (Beestat writes °C
# when its user chose it); no house sits under 40 F.
IMPORT_CELSIUS_BELOW = 40.0
_SENSOR_SUFFIX = " - Temperature"


# ── Data records ───────────────────────────────────────────────────


@dataclass
class DayInputs:
    """Compact record of one local day, enough to simulate every arm.

    Run-length rows are ``[minute, mode, heat_sp, cool_sp]`` with ``minute``
    counted in elapsed minutes from ``start_utc`` (so a DST day runs 0..1380
    or 0..1500). A new row is appended only when the mode or either setpoint
    changes. The first row applies from minute 0 whatever its own minute.
    """

    date: str  # local "YYYY-MM-DD"
    start_utc: str  # ISO instant of local midnight
    hours: int  # 24 (23 or 25 on DST days)
    outdoor: list[float | None]  # hourly mean F, len == hours
    cloud: list[float | None]  # hourly mean cloud cover 0-1, None if unknown
    sun_up: list[bool | None]  # hourly: sun elevation > 0 at mid-hour
    indoor_start: float | None  # H, the house temperature, at the first sample
    indoor: list[float | None]  # hourly mean H (engine/indoor_signal.py)
    setpoints: list[list]  # run-length: [minute, mode, heat_sp, cool_sp]
    plan: list[list]  # run-length: [minute, mode, heat_sp, cool_sp] of the plan
    heat_min: list[float]  # hourly compressor-heating minutes, actual
    cool_min: list[float]  # hourly cooling minutes, actual
    aux_min: list[float]  # hourly aux minutes, actual
    # [start_minute, end_minute, mean_outdoor, comp_before_min, gap_f, staged_min]; older rows stop short
    aux_runs: list[list]
    controlled: float = 0.0  # fraction of the day the optimizer wrote setpoints
    covered_min: float = 0.0  # minutes with a valid sample
    metered_kwh: float | None = None  # integral of the power sensor
    source: str = "live"  # "live" | "recorder" | "import"
    # H at the first sample of each hour, when that sample falls in the
    # hour's first 5 minutes (fit input, spec 3.5).
    indoor_top: list[float | None] = field(default_factory=list)
    # Hourly mean thermostat offset b: what the thermostat read above H. A
    # simulated thermostat compares H + b with its setpoint. None where
    # unknown; 0 with no room sensors.
    offset: list[float | None] = field(default_factory=list)
    # "house": indoor is H. "thermostat": only the thermostat's own reading
    # was available (an import older than its sensor data); such days are
    # kept out of the twin's fit and records.
    signal: str = "house"
    # Hourly mean grid carbon intensity (g/kWh) and electricity price, and
    # metered HVAC energy (Wh), so each arm can be priced hour by hour.
    co2: list[float | None] = field(default_factory=list)
    price: list[float | None] = field(default_factory=list)
    metered_wh: list[float | None] = field(default_factory=list)
    # Hourly mean outdoor relative humidity (0-100), None where unknown. With
    # the outdoor temperature it tells a frosting hour from a dry one.
    humidity: list[float | None] = field(default_factory=list)
    # The thermostat's heating runs as ``HeatRunTracker`` saw them: lists of
    # rows under "starts", "stops" and "strips".
    heat_runs: dict[str, list[list]] = field(default_factory=dict)
    # How far blown air had moved the reading at each top of the hour and at
    # the day's end (``MovingAir.top``). Empty where it was not kept.
    air_top: list[list[float] | None] = field(default_factory=list)
    # Hourly minutes the strips heated alone, too cold for the compressor. They
    # are in ``heat_min`` too. Empty where there were none, or it was not kept.
    alone_min: list[float] = field(default_factory=list)
    # The heat the house held as the day began (``twin_house.stored_at_start``), carried from day to day.
    stored_start: float | None = None

    @property
    def start(self) -> datetime:
        """Local midnight as an aware UTC datetime."""
        return datetime.fromisoformat(self.start_utc)

    @property
    def minutes(self) -> int:
        return self.hours * 60

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> DayInputs:
        hours = int(data.get("hours", 24))
        empty_f = [None] * hours
        zeros = [0.0] * hours
        return cls(
            date=data.get("date", ""),
            start_utc=data.get("start_utc", ""),
            hours=hours,
            outdoor=list(data.get("outdoor", empty_f)),
            cloud=list(data.get("cloud", empty_f)),
            sun_up=list(data.get("sun_up", empty_f)),
            indoor_start=data.get("indoor_start"),
            indoor=list(data.get("indoor", empty_f)),
            setpoints=[list(r) for r in data.get("setpoints", [])],
            plan=[list(r) for r in data.get("plan", [])],
            heat_min=list(data.get("heat_min", zeros)),
            cool_min=list(data.get("cool_min", zeros)),
            aux_min=list(data.get("aux_min", zeros)),
            alone_min=list(data.get("alone_min") or []),
            aux_runs=[list(r) for r in data.get("aux_runs", [])],
            controlled=float(data.get("controlled", 0.0)),
            covered_min=float(data.get("covered_min", 0.0)),
            metered_kwh=data.get("metered_kwh"),
            source=data.get("source", "live"),
            indoor_top=list(data["indoor_top"]) if "indoor_top" in data else list(empty_f),
            offset=list(data["offset"]) if "offset" in data else list(empty_f),
            signal=data.get("signal", "house"),
            co2=list(data["co2"]) if "co2" in data else list(empty_f),
            price=list(data["price"]) if "price" in data else list(empty_f),
            metered_wh=list(data["metered_wh"]) if "metered_wh" in data else list(empty_f),
            humidity=list(data["humidity"]) if data.get("humidity") else [],
            stored_start=data.get("stored_start"),
            air_top=[None if v is None else list(v) for v in data.get("air_top") or []],
            heat_runs={k: [list(r) for r in v] for k, v in (data.get("heat_runs") or {}).items()},
        )

    # Actual runtime totals, hours.
    @property
    def heat_h(self) -> float:
        return sum(self.heat_min) / 60.0

    @property
    def cool_h(self) -> float:
        return sum(self.cool_min) / 60.0

    @property
    def aux_h(self) -> float:
        return sum(self.aux_min) / 60.0

    @property
    def outdoor_mean(self) -> float | None:
        vals = [v for v in self.outdoor if v is not None]
        return sum(vals) / len(vals) if vals else None

    @property
    def indoor_mean(self) -> float | None:
        vals = [v for v in self.indoor if v is not None]
        return sum(vals) / len(vals) if vals else None

    def offset_at(self) -> Callable[[datetime], float]:
        """b(t) for the day, interpolated between hour centres; 0 where unknown."""
        known = [v for v in self.offset if v is not None]
        if not known:
            return lambda _when: 0.0
        hourly = _fill_gaps(list(self.offset) + [None] * max(0, self.hours - len(self.offset)))
        start = self.start

        def at(when: datetime) -> float:
            position = (when - start).total_seconds() / 3600.0 - 0.5
            if position <= 0:
                return hourly[0]
            if position >= len(hourly) - 1:
                return hourly[-1]
            lower = int(position)
            frac = position - lower
            return hourly[lower] + frac * (hourly[lower + 1] - hourly[lower])

        return at

    def observed_indoor(self) -> list[float | None]:
        """Hourly H + b: the house as the thermostat saw it, for comparison with setpoints."""
        return [
            None if h is None else h + (self.offset[i] if i < len(self.offset) and self.offset[i] is not None else 0.0)
            for i, h in enumerate(self.indoor)
        ]


@dataclass
class DayResult:
    """One arm simulated over one day."""

    heat_h: float
    cool_h: float
    aux_h: float
    indoor_mean: float
    indoor_hourly: list[float]
    heat_min_hourly: list[float]  # for the by-hour accuracy view
    off_setpoint_h: float  # comfort yardstick, section 4.3
    end_temp: float
    cool_min_hourly: list[float] = field(default_factory=list)
    aux_min_hourly: list[float] = field(default_factory=list)
    end_stored: float | None = None  # what the walls and floors hold at the end (engine/twin_house.py)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> DayResult:
        return cls(
            heat_h=float(data.get("heat_h", 0.0)),
            cool_h=float(data.get("cool_h", 0.0)),
            aux_h=float(data.get("aux_h", 0.0)),
            indoor_mean=float(data.get("indoor_mean", 0.0)),
            indoor_hourly=list(data.get("indoor_hourly", [])),
            heat_min_hourly=list(data.get("heat_min_hourly", [])),
            off_setpoint_h=float(data.get("off_setpoint_h", 0.0)),
            end_temp=float(data.get("end_temp", 0.0)),
            cool_min_hourly=list(data.get("cool_min_hourly", [])),
            aux_min_hourly=list(data.get("aux_min_hourly", [])),
        )


@dataclass
class Watts:
    """Watt constants for converting runtime to energy (section 3.4)."""

    heat: float
    cool: float
    aux: float
    heat_source: str = "rated"  # "measured" | "fitted" | "rated"
    cool_source: str = "rated"
    aux_source: str = "assumed"  # "fitted" | "configured" | "assumed"


# ── Energy from runtime (section 3.4) ──────────────────────────────

# Measured compressor watts need this many hours of compressor-on, aux-off
# cycles with a real power reading before they replace the rated figure.
MEASURED_WATTS_MIN_H = 10.0


def energy_kwh(heat_h: float, cool_h: float, aux_h: float, watts: Watts) -> float:
    """``E = heat_h * P_heat + cool_h * P_cool + aux_h * P_aux`` in kWh.

    ``heat_h`` already includes the hours aux ran alongside the compressor;
    ``P_aux`` is the strip draw on top.
    """
    return (heat_h * watts.heat + cool_h * watts.cool + aux_h * watts.aux) / 1000.0


def result_kwh(result: DayResult, watts: Watts) -> float:
    return energy_kwh(result.heat_h, result.cool_h, result.aux_h, watts)


def actual_kwh(inputs: DayInputs, watts: Watts) -> float:
    """Actual energy: the same formula applied to actual runtime."""
    return energy_kwh(inputs.heat_h, inputs.cool_h, inputs.aux_h, watts)


def hourly_kwh(heat_min: list[float], cool_min: list[float], aux_min: list[float], watts: Watts) -> list[float]:
    """Energy in each hour from that hour's runtime minutes."""
    n = max(len(heat_min), len(cool_min), len(aux_min))

    def at(values: list[float], h: int) -> float:
        return values[h] if h < len(values) else 0.0

    return [energy_kwh(at(heat_min, h) / 60.0, at(cool_min, h) / 60.0, at(aux_min, h) / 60.0, watts) for h in range(n)]


def weighted_mean(values: list[float | None], weights: list[float]) -> float | None:
    """``values`` weighted by ``weights`` hour by hour (a price paid, an intensity emitted).

    An hour with no value takes the mean of the known ones. With no weight
    at all it is the plain mean; with no known value, None.
    """
    known = [v for v in values if v is not None]
    if not known:
        return None
    fill = sum(known) / len(known)
    total = sum(weights)
    if total <= 0:
        return fill
    return (
        sum((values[h] if h < len(values) and values[h] is not None else fill) * w for h, w in enumerate(weights))
        / total
    )


def resolve_watts(
    *,
    rated_heat: float,
    rated_cool: float,
    measured_heat_kwh: float = 0.0,
    measured_heat_h: float = 0.0,
    measured_cool_kwh: float = 0.0,
    measured_cool_h: float = 0.0,
    aux_kw_configured: float | None = None,
    model_aux_watts: float = 10000.0,
    fitted_heat: float | None = None,
    fitted_cool: float | None = None,
    fitted_aux: float | None = None,
) -> Watts:
    """Pick watt constants per the first-choice / fallback table in 3.4.

    The measured sums are over the last 30 days of compressor-on, aux-off
    cycles in that mode with a real power reading. The fitted values come
    from the whole-home meter fit (learning/power_fit.py): a power sensor on
    the unit beats them, a nameplate figure does not. For strip heat the fit
    beats the configured size, which is usually a guess.
    """
    if measured_heat_h >= MEASURED_WATTS_MIN_H:
        heat, heat_src = measured_heat_kwh * 1000.0 / measured_heat_h, "measured"
    elif fitted_heat:
        heat, heat_src = float(fitted_heat), "fitted"
    else:
        heat, heat_src = float(rated_heat), "rated"
    if measured_cool_h >= MEASURED_WATTS_MIN_H:
        cool, cool_src = measured_cool_kwh * 1000.0 / measured_cool_h, "measured"
    elif fitted_cool:
        cool, cool_src = float(fitted_cool), "fitted"
    else:
        cool, cool_src = float(rated_cool), "rated"
    if fitted_aux:
        aux, aux_src = float(fitted_aux), "fitted"
    elif aux_kw_configured:
        aux, aux_src = float(aux_kw_configured) * 1000.0, "configured"
    else:
        aux, aux_src = float(model_aux_watts), "assumed"
    return Watts(heat, cool, aux, heat_src, cool_src, aux_src)


# ── Run-length schedules ───────────────────────────────────────────


def setpoint_row(
    hvac_mode: str | None,
    target_temp: float | None,
    target_temp_low: float | None = None,
    target_temp_high: float | None = None,
) -> tuple[str, float | None, float | None]:
    """Map a thermostat state to ``(mode, heat_sp, cool_sp)`` (table in 3.1)."""
    if hvac_mode == "heat":
        return ("heat", target_temp, None)
    if hvac_mode == "cool":
        return ("cool", None, target_temp)
    if hvac_mode == "heat_cool":
        return ("heat_cool", target_temp_low, target_temp_high)
    return ("off", None, None)


def plan_row(entry: ScheduleEntry | None) -> tuple[str, float | None, float | None]:
    """Map the plan's current ``ScheduleEntry`` to ``(mode, heat_sp, cool_sp)``."""
    if entry is None:
        return ("off", None, None)
    if entry.is_dual_setpoint:
        return ("heat_cool", entry.target_temp_low, entry.target_temp_high)
    if entry.mode == "heat":
        return ("heat", entry.target_temp, None)
    if entry.mode == "cool":
        return ("cool", None, entry.target_temp)
    return ("off", None, None)


def append_row(rows: list[list], minute: float, mode: str, heat_sp: float | None, cool_sp: float | None) -> bool:
    """Append ``[minute, mode, heat_sp, cool_sp]`` only if it differs from the last row."""
    if rows:
        last = rows[-1]
        if last[1] == mode and last[2] == heat_sp and last[3] == cool_sp:
            return False
    rows.append([minute, mode, heat_sp, cool_sp])
    return True


def merge_rows(rows: list[list]) -> list[list]:
    """Drop rows that repeat the previous row's mode and setpoints."""
    out: list[list] = []
    for row in rows:
        append_row(out, row[0], row[1], row[2], row[3])
    return out


def row_at(rows: list[list], minute: float) -> list | None:
    """The row in force at ``minute`` (the first row covers from 0)."""
    if not rows:
        return None
    current = rows[0]
    for row in rows[1:]:
        if row[0] <= minute:
            current = row
        else:
            break
    return current


def _effective_row(mode: str, heat_sp: float | None, cool_sp: float | None) -> tuple[str, float | None, float | None]:
    """Normalize a row whose needed setpoint is missing to ``off``."""
    if mode == "heat" and heat_sp is not None:
        return ("heat", heat_sp, None)
    if mode == "cool" and cool_sp is not None:
        return ("cool", None, cool_sp)
    if mode == "heat_cool":
        if heat_sp is not None and cool_sp is not None:
            return ("heat_cool", heat_sp, cool_sp)
        if heat_sp is not None:
            return ("heat", heat_sp, None)
        if cool_sp is not None:
            return ("cool", None, cool_sp)
    return ("off", None, None)


def schedule_entries(rows: list[list], start: datetime, minutes: int) -> list[ScheduleEntry]:
    """Build ``ScheduleEntry``s covering ``[start, start + minutes)`` from run-length rows."""
    end = start + timedelta(minutes=minutes)
    if not rows:
        return [ScheduleEntry(start_time=start, end_time=end, target_temp=0.0, mode="off", reason="twin")]
    entries: list[ScheduleEntry] = []
    for i, row in enumerate(rows):
        m0 = 0.0 if i == 0 else max(0.0, float(row[0]))
        m1 = float(rows[i + 1][0]) if i + 1 < len(rows) else float(minutes)
        m1 = min(m1, float(minutes))
        if m1 <= m0:
            continue
        mode, heat_sp, cool_sp = _effective_row(row[1], row[2], row[3])
        t0 = start + timedelta(minutes=m0)
        t1 = start + timedelta(minutes=m1)
        if mode == "heat_cool":
            entry = ScheduleEntry(
                start_time=t0,
                end_time=t1,
                target_temp=heat_sp,
                mode="heat",
                reason="twin",
                target_temp_low=heat_sp,
                target_temp_high=cool_sp,
            )
        elif mode == "heat":
            entry = ScheduleEntry(start_time=t0, end_time=t1, target_temp=heat_sp, mode="heat", reason="twin")
        elif mode == "cool":
            entry = ScheduleEntry(start_time=t0, end_time=t1, target_temp=cool_sp, mode="cool", reason="twin")
        else:
            entry = ScheduleEntry(start_time=t0, end_time=t1, target_temp=0.0, mode="off", reason="twin")
        entries.append(entry)
    return entries


# ── Arm schedule builders (section 4) ──────────────────────────────


def replay_schedule(inputs: DayInputs) -> list[list]:
    """The day's real setpoints."""
    return [list(r) for r in inputs.setpoints]


# What-ifs behind the advice (learning/twin_ledger.TwinLedger.what_ifs).
# A morning step up is a heat setpoint rising at least ``STEP_LEAD_MIN_F``
# in these local hours; "later" delays it by this long.
LATER_STEP_MINUTES = 60
LATER_STEP_HOURS = (3, 12)


def later_schedule(inputs: DayInputs, tz: tzinfo, delay_min: int = LATER_STEP_MINUTES) -> list[list] | None:
    """The day's real setpoints with each morning step up in heat delayed.

    The earlier setpoint holds for ``delay_min`` longer. A step whose delay
    would run into the next change is left where it is. None when the day
    has no step to move.
    """
    rows = [list(r) for r in inputs.setpoints]
    start = inputs.start
    lo, hi = LATER_STEP_HOURS
    moved = False
    for i in range(1, len(rows)):
        before, after = rows[i - 1][2], rows[i][2]
        if before is None or after is None or after - before < STEP_LEAD_MIN_F:
            continue
        local = (start + timedelta(minutes=rows[i][0])).astimezone(tz)
        if not lo <= local.hour < hi:
            continue
        minute = rows[i][0] + delay_min
        limit = rows[i + 1][0] if i + 1 < len(rows) else inputs.minutes
        if minute >= limit:
            continue
        rows[i][0] = minute
        moved = True
    return rows if moved else None


def reference_schedule(
    inputs: DayInputs,
    ref_heat: float = DEFAULT_REFERENCE_HEAT_F,
    ref_cool: float = DEFAULT_REFERENCE_COOL_F,
) -> list[list]:
    """Constant hold that copies each real row's mode (section 4.1).

    This mostly measures the household's own setpoint choices against a
    72 F hold. Label it "vs holding 72", never "optimizer savings".
    """
    out: list[list] = []
    for row in inputs.setpoints:
        mode = row[1]
        if mode == "heat":
            append_row(out, row[0], "heat", ref_heat, None)
        elif mode == "cool":
            append_row(out, row[0], "cool", None, ref_cool)
        elif mode == "heat_cool":
            append_row(out, row[0], "heat_cool", ref_heat, max(ref_cool, ref_heat + REFERENCE_DEADBAND_F))
        else:
            append_row(out, row[0], "off", None, None)
    return out


def shifted_schedule(inputs: DayInputs, step: float = 1.0, comfort: bool = True) -> list[list]:
    """Real setpoints moved one degree (``step`` in F: 1, or 1.8 for one °C).

    ``comfort``: heat up and cool down, a degree more comfort. Otherwise the
    other way, a degree of setback. On a heat_cool row the two setpoints keep
    at least ``REFERENCE_DEADBAND_F`` apart, as a real thermostat insists:
    the side that matters that day (heating or cooling) moves, and the other
    side gives way.
    """
    heating_day = inputs.heat_h >= inputs.cool_h
    sign = 1.0 if comfort else -1.0
    out: list[list] = []
    for minute, mode, heat, cool in inputs.setpoints:
        h = heat + sign * step if heat is not None else None
        c = cool - sign * step if cool is not None else None
        if mode == "heat_cool" and h is not None and c is not None and c - h < REFERENCE_DEADBAND_F:
            if heating_day:
                c = h + REFERENCE_DEADBAND_F
            else:
                h = c - REFERENCE_DEADBAND_F
        out.append([minute, mode, h, c])
    return out


def warmer_schedule(inputs: DayInputs, step: float = 1.0) -> list[list]:
    """A degree more comfort: heat up, cool down."""
    return shifted_schedule(inputs, step, comfort=True)


def setback_schedule(inputs: DayInputs, step: float = 1.0) -> list[list]:
    """A degree of setback: heat down, cool up."""
    return shifted_schedule(inputs, step, comfort=False)


def plan_uncovered_minutes(inputs: DayInputs) -> float:
    """Minutes of the day covered by "no plan entry" rows (mode off, both None)."""
    rows = inputs.plan
    if not rows:
        return float(inputs.minutes)
    total = 0.0
    for i, row in enumerate(rows):
        m0 = 0.0 if i == 0 else float(row[0])
        m1 = float(rows[i + 1][0]) if i + 1 < len(rows) else float(inputs.minutes)
        if row[1] == "off" and row[2] is None and row[3] is None:
            total += max(0.0, min(m1, inputs.minutes) - m0)
    return total


def plan_schedule(inputs: DayInputs) -> list[list] | None:
    """The optimizer's plan as recorded, or None when it does not cover the day."""
    if not inputs.plan or plan_uncovered_minutes(inputs) > PLAN_MAX_UNCOVERED_MIN:
        return None
    return [list(r) for r in inputs.plan]


def _local_slot(start: datetime, minute: float, tz: tzinfo) -> int:
    """Typical-schedule slot of the local wall time at ``minute`` into the day."""
    local = (start + timedelta(minutes=minute)).astimezone(tz)
    return (local.hour * 60 + local.minute) // TYPICAL_SLOT_MINUTES


def _is_weekend(day: str) -> bool:
    return date.fromisoformat(day).weekday() >= 5


def typical_pool(days: Iterable[DayInputs], today: str) -> list[DayInputs]:
    """Recent days the household's own schedule can be read from, newest first.

    Days before ``today`` on which the optimizer wrote setpoints for no more
    than ``PLAN_MAX_CONTROLLED`` of the day, none older than
    ``TYPICAL_MAX_AGE_DAYS``, at most ``TYPICAL_MAX_DAYS`` of them.
    """
    t = date.fromisoformat(today)
    pool = [
        d
        for d in days
        if d.controlled <= PLAN_MAX_CONTROLLED
        and d.setpoints
        and 0 < (t - date.fromisoformat(d.date)).days <= TYPICAL_MAX_AGE_DAYS
    ]
    pool.sort(key=lambda d: d.date, reverse=True)
    return pool[:TYPICAL_MAX_DAYS]


def build_typical_schedule(days: Iterable[DayInputs], today: str, tz: tzinfo) -> dict | None:
    """Household's typical schedule from recent uncontrolled days (section 4.2).

    Most recent ``TYPICAL_MAX_DAYS`` days before ``today`` with
    ``controlled <= PLAN_MAX_CONTROLLED``, none older than
    ``TYPICAL_MAX_AGE_DAYS``, split weekday / weekend. Per 15-minute slot:
    the most common mode, then the median heat and cool setpoints among days
    in that mode. Returns ``{"weekday": slots, "weekend": slots}`` with each
    slot ``[mode, heat_sp, cool_sp]``, or None when there are fewer than 5
    weekdays or 2 weekend days.
    """
    pool = typical_pool(days, today)
    weekday = [d for d in pool if not _is_weekend(d.date)]
    weekend = [d for d in pool if _is_weekend(d.date)]
    if len(weekday) < TYPICAL_MIN_WEEKDAYS or len(weekend) < TYPICAL_MIN_WEEKEND:
        return None
    return {"weekday": typical_slots(weekday, tz), "weekend": typical_slots(weekend, tz)}


def typical_slots(days: list[DayInputs], tz: tzinfo) -> list[list]:
    """One ``[mode, heat_sp, cool_sp]`` per 15-minute local slot across ``days``."""
    # Per day, the row in force at each local slot's midpoint.
    per_slot: list[list[list]] = [[] for _ in range(TYPICAL_SLOTS)]
    for d in days:
        start = d.start
        for minute in range(TYPICAL_SLOT_MINUTES // 2, d.minutes, TYPICAL_SLOT_MINUTES):
            row = row_at(d.setpoints, minute)
            if row is None:
                continue
            slot = _local_slot(start, minute, tz)
            if 0 <= slot < TYPICAL_SLOTS:
                per_slot[slot].append(row)
    slots: list[list] = []
    prev: list = ["off", None, None]
    for rows in per_slot:
        if not rows:
            slots.append(list(prev))
            continue
        counts = Counter(r[1] for r in rows)
        top = max(counts.values())
        mode = next(m for m in MODES if counts.get(m) == top)
        in_mode = [r for r in rows if r[1] == mode]
        heats = [r[2] for r in in_mode if r[2] is not None]
        cools = [r[3] for r in in_mode if r[3] is not None]
        heat = statistics.median(heats) if heats and mode in ("heat", "heat_cool") else None
        cool = statistics.median(cools) if cools and mode in ("cool", "heat_cool") else None
        prev = [mode, heat, cool]
        slots.append(prev)
    return slots


def schedule_arm_schedule(inputs: DayInputs, typical: dict | None, tz: tzinfo) -> list[list] | None:
    """The household's typical schedule laid onto this day's wall clock."""
    if not typical:
        return None
    slots = typical["weekend" if _is_weekend(inputs.date) else "weekday"]
    start = inputs.start
    out: list[list] = []
    for minute in range(0, inputs.minutes, STEP_MINUTES):
        mode, heat, cool = slots[_local_slot(start, minute, tz)]
        append_row(out, minute, mode, heat, cool)
    return out


# ── Setback depth: the same comfort temperature, set back by more or less ──

# Depths simulated, in degrees of the user's scale.
SETBACK_DEPTHS = (0, 2, 4, 6, 8)
# A schedule's own setback hours are used when they cover this much of a day.
SETBACK_MIN_HOURS = 3.0
SETBACK_MAX_HOURS = 16.0
# A slot this far from the comfort setpoint is a setback slot.
SETBACK_EDGE_F = 0.5
# Without a usable schedule: 10 pm to 6 am.
SETBACK_DEFAULT_HOURS = (22, 6)


def setback_program(slots: list[list], cooling: bool = False) -> dict | None:
    """The comfort setpoint and the setback hours in a typical schedule.

    ``slots`` is one ``[mode, heat_sp, cool_sp]`` per 15-minute local slot
    (``typical_slots``). Comfort is the warmest heat setpoint of the day (the
    coolest cool setpoint in cooling season); the setback hours are the slots
    the schedule holds at least ``SETBACK_EDGE_F`` short of it. A schedule
    that sets back for under ``SETBACK_MIN_HOURS`` or over
    ``SETBACK_MAX_HOURS`` (a flat hold, or a brief boost) gets 10 pm to 6 am.

    Returns ``{"comfort", "window", "hours", "own_depth", "from_schedule"}``
    with ``window`` one bool per slot and ``own_depth`` the schedule's own
    mean setback over those slots in F, or None without a setpoint.
    """
    col = 2 if cooling else 1
    values = [s[col] for s in slots]
    known = [v for v in values if v is not None]
    if not known:
        return None
    comfort = min(known) if cooling else max(known)

    def gap(v: float | None) -> float:
        if v is None:
            return 0.0
        return max(0.0, (v - comfort) if cooling else (comfort - v))

    window = [gap(v) >= SETBACK_EDGE_F for v in values]
    hours = sum(window) * TYPICAL_SLOT_MINUTES / 60.0
    from_schedule = SETBACK_MIN_HOURS <= hours <= SETBACK_MAX_HOURS
    if not from_schedule:
        lo, hi = SETBACK_DEFAULT_HOURS
        per_hour = 60 // TYPICAL_SLOT_MINUTES
        window = [(i // per_hour) >= lo or (i // per_hour) < hi for i in range(len(values))]
        hours = sum(window) * TYPICAL_SLOT_MINUTES / 60.0
    inside = [gap(v) for v, w in zip(values, window, strict=True) if w]
    return {
        "comfort": float(comfort),
        "window": window,
        "hours": hours,
        "own_depth": sum(inside) / len(inside) if inside else 0.0,
        "from_schedule": from_schedule,
    }


def depth_schedule(inputs: DayInputs, program: dict, depth_f: float, tz: tzinfo, cooling: bool = False) -> list[list]:
    """Comfort all day, ``depth_f`` short of it through the setback hours."""
    start = inputs.start
    comfort = program["comfort"]
    window = program["window"]
    out: list[list] = []
    for minute in range(0, inputs.minutes, TYPICAL_SLOT_MINUTES):
        slot = _local_slot(start, minute, tz)
        d = depth_f if 0 <= slot < len(window) and window[slot] else 0.0
        if cooling:
            append_row(out, minute, "cool", None, comfort + d)
        else:
            append_row(out, minute, "heat", comfort - d, None)
    return out


def comfort_miss_hours(
    indoor_hourly: list[float], inputs: DayInputs, program: dict, tz: tzinfo, cooling: bool = False
) -> float:
    """Hours outside the setback hours with the house over a degree short of comfort."""
    start = inputs.start
    comfort = program["comfort"]
    window = program["window"]
    total = 0
    for h in range(min(inputs.hours, len(indoor_hourly))):
        slot = _local_slot(start, h * 60 + 30, tz)
        if 0 <= slot < len(window) and window[slot]:
            continue
        t = indoor_hourly[h]
        if (t > comfort + OFF_SETPOINT_MARGIN_F) if cooling else (t < comfort - OFF_SETPOINT_MARGIN_F):
            total += 1
    return float(total)


def eligible_arms(inputs: DayInputs) -> list[str]:
    """Arms computed for this day (section 4 table), before data availability.

    ``plan`` needs ``controlled <= 0.1``; ``schedule`` needs
    ``controlled >= 0.9``; mixed days get neither. Whether the plan rows or a
    typical schedule actually exist is checked by the builders.
    """
    arms = ["replay", "reference", "warmer", "setback"]
    if inputs.controlled <= PLAN_MAX_CONTROLLED:
        arms.append("plan")
    if inputs.controlled >= SCHEDULE_MIN_CONTROLLED:
        arms.append("schedule")
    return arms


def arm_schedules(
    inputs: DayInputs,
    *,
    ref_heat: float = DEFAULT_REFERENCE_HEAT_F,
    ref_cool: float = DEFAULT_REFERENCE_COOL_F,
    typical: dict | None = None,
    tz: tzinfo | None = None,
    step: float = 1.0,
) -> dict[str, list[list]]:
    """Every arm this day gets, mapped to its run-length schedule.

    ``step`` is one degree of the user's scale in F (1.8 for °C).
    """
    out: dict[str, list[list]] = {}
    for arm in eligible_arms(inputs):
        if arm == "replay":
            sched = replay_schedule(inputs)
        elif arm == "reference":
            sched = reference_schedule(inputs, ref_heat, ref_cool)
        elif arm == "warmer":
            sched = warmer_schedule(inputs, step)
        elif arm == "setback":
            sched = setback_schedule(inputs, step)
        elif arm == "plan":
            sched = plan_schedule(inputs)
        else:
            sched = schedule_arm_schedule(inputs, typical, tz) if tz is not None else None
        if sched is not None:
            out[arm] = sched
    return out


# ── Running one scenario for one day (section 3.2) ─────────────────


def can_simulate(inputs: DayInputs) -> bool:
    """Whether the day has enough outdoor readings to simulate.

    A whole day needs ``MIN_OUTDOOR_HOURS``; a partial day (today so far,
    under 23 hours) needs 80% of its hours.
    """
    if inputs.hours <= 0:
        return False
    need = MIN_OUTDOOR_HOURS if inputs.hours >= 23 else math.ceil(0.8 * inputs.hours)
    return sum(1 for v in inputs.outdoor if v is not None) >= need


def _fill_gaps(values: list[float | None]) -> list[float]:
    """Linear interpolation over None, edges held at the nearest value."""
    known = [(i, v) for i, v in enumerate(values) if v is not None]
    if not known:
        return []
    out: list[float] = []
    k = 0
    for i in range(len(values)):
        if values[i] is not None:
            out.append(float(values[i]))
            continue
        while k + 1 < len(known) and known[k + 1][0] < i:
            k += 1
        left = known[k] if known[k][0] < i else None
        right = next((p for p in known[k:] if p[0] > i), None)
        if left and right:
            frac = (i - left[0]) / (right[0] - left[0])
            out.append(left[1] + frac * (right[1] - left[1]))
        else:
            out.append(float((left or right)[1]))
    return out


def build_forecast(inputs: DayInputs) -> list[ForecastPoint]:
    """``ForecastPoint``s at each mid-hour from the day's hourly weather."""
    outdoor = _fill_gaps(inputs.outdoor)
    start = inputs.start
    points: list[ForecastPoint] = []
    for h, temp in enumerate(outdoor):
        cloud = inputs.cloud[h] if h < len(inputs.cloud) else None
        sun = inputs.sun_up[h] if h < len(inputs.sun_up) else None
        humidity = inputs.humidity[h] if h < len(inputs.humidity) else None
        # ThermalSimulator only tests the sign of sun_elevation.
        elev = None if sun is None else (10.0 if sun else -10.0)
        points.append(
            ForecastPoint(
                time=start + timedelta(minutes=h * 60 + 30),
                outdoor_temp=temp,
                cloud_cover=cloud,
                sun_elevation=elev,
                humidity=humidity,
            )
        )
    return points


def off_setpoint_hours(indoor_hourly: list[float | None], setpoints: list[list], hours: int) -> float:
    """Comfort yardstick (section 4.3).

    Hours in which the indoor temperature is more than 1 F below the
    household's real heat setpoint in force, or more than 1 F above the real
    cool setpoint. Evaluated per 5-minute step against that step's setpoint,
    using the hour's mean indoor temperature for both simulated arms and the
    measured house, so every row of the comparison uses the same yardstick.
    """
    total_steps = 0
    for step in range(hours * STEPS_PER_HOUR):
        h = step // STEPS_PER_HOUR
        temp = indoor_hourly[h] if h < len(indoor_hourly) else None
        if temp is None:
            continue
        row = row_at(setpoints, step * STEP_MINUTES)
        if row is None:
            continue
        mode, heat_sp, cool_sp = _effective_row(row[1], row[2], row[3])
        too_cold = heat_sp is not None and temp < heat_sp - OFF_SETPOINT_MARGIN_F
        too_warm = cool_sp is not None and temp > cool_sp + OFF_SETPOINT_MARGIN_F
        if too_cold or too_warm:
            total_steps += 1
    return total_steps * STEP_MINUTES / 60.0


def run_scenario(
    model: PerformanceModel,
    inputs: DayInputs,
    schedule: list[list],
    start_temp: float,
    sun: list[tuple] | None = None,
    preheat: bool = False,
    early_pace: float | None = None,
    stored: float | None = None,
) -> DayResult | None:
    """Simulate one arm's schedule over one day.

    ``preheat``: the thermostat starts early for the schedule's steps
    (``learn_preheat``). For the arms that are the thermostat's own program,
    not the plan arm, whose setpoints the optimizer would write as holds.
    ``early_pace``: the pace it allows for them (``early_pace()``).

    ``sun`` is the day's sun series (``twin_house.sun_series``), shared by
    every arm. A model with ``with_sun`` gets its own copy reading from it,
    so arms never share mutable state. ``stored`` is the stored heat it
    starts with: the arm's own from the day before, or the real house's
    (``twin_house.stored_at_start``).

    Returns None when the day cannot be simulated (fewer than 20 hourly
    outdoor readings).
    """
    if not can_simulate(inputs):
        return None
    start = inputs.start
    if hasattr(model, "with_sun"):
        model = model.with_sun(sun, start, stored)
    forecast = build_forecast(inputs)
    entries = schedule_entries(schedule, start, inputs.minutes)
    # The physics runs on H; the simulated thermostat compares H + b(t), the
    # day's recorded offset, with the schedule. ``start_temp`` and
    # ``end_temp`` are H, so continuous runs carry the house across days.
    offset = inputs.offset_at()
    simulator = ThermalSimulator(model, offset=offset, preheat=preheat, early_pace=early_pace)
    points = simulator.simulate(start_temp + offset(start), forecast, entries, dt_minutes=float(STEP_MINUTES))
    end_temp = points[-1].house_temp if points and points[-1].house_temp is not None else start_temp
    # The last point sits on the end instant; it belongs to the next day.
    points = points[:-1]

    hours = inputs.hours
    heat = [0.0] * hours
    cool = [0.0] * hours
    aux = [0.0] * hours
    temp_sum = [0.0] * hours
    temp_n = [0] * hours
    for i, p in enumerate(points):
        h = min(i // STEPS_PER_HOUR, hours - 1)
        if p.hvac_running and p.hvac_mode == "heat":
            heat[h] += STEP_MINUTES
        elif p.hvac_running and p.hvac_mode == "cool":
            cool[h] += STEP_MINUTES
        if p.aux_running:
            aux[h] += STEP_MINUTES
        temp_sum[h] += p.indoor_temp
        temp_n[h] += 1
    indoor_hourly = [round(temp_sum[h] / temp_n[h], 3) if temp_n[h] else start_temp for h in range(hours)]
    indoor_mean = sum(p.indoor_temp for p in points) / len(points) if points else start_temp
    return DayResult(
        heat_h=sum(heat) / 60.0,
        cool_h=sum(cool) / 60.0,
        aux_h=sum(aux) / 60.0,
        indoor_mean=round(indoor_mean, 3),
        indoor_hourly=indoor_hourly,
        heat_min_hourly=heat,
        off_setpoint_h=off_setpoint_hours(indoor_hourly, inputs.setpoints, hours),
        end_temp=end_temp,
        cool_min_hourly=cool,
        aux_min_hourly=aux,
        end_stored=None if simulator.end_stored is None else round(simulator.end_stored, 3),
    )


# ── Continuous multi-day runs (section 3.3) ────────────────────────


def _is_next_day(prev: DayInputs, cur: DayInputs) -> bool:
    return (date.fromisoformat(cur.date) - date.fromisoformat(prev.date)).days == 1


def run_continuous(
    model: PerformanceModel | None,
    days: list[DayInputs],
    arms: Iterable[str] = ("replay",),
    *,
    model_for: Callable[[DayInputs], object] | None = None,
    sun_for: Callable[[DayInputs, DayInputs | None], list[tuple] | None] | None = None,
    stored_for: Callable[[DayInputs, DayInputs | None], float | None] | None = None,
    preheat: bool = False,
    **schedule_kwargs,
) -> list[dict]:
    """Simulate arms day after day, each from its own previous end temperature.

    The replay arm is never re-anchored to the real indoor temperature at
    midnight; doing so would start it from a different kind of state than
    the other arms and the deltas would pick up the difference. When the
    previous day is missing or was not simulated every arm restarts from
    ``indoor_start`` and the day is flagged ``warmup`` (excluded from every
    statistic).

    ``model_for(day)``, when given, picks each day's model (the twin house
    model of the other fold); a None from it leaves the day unsimulated.
    ``sun_for(day, prev_day)`` builds the day's sun series and
    ``stored_for(day, prev_day)`` the stored heat of a day that starts afresh.

    Returns one dict per input day: ``{"date", "simulated", "warmup",
    "results": {arm: DayResult}}``.
    """
    wanted = list(arms)
    out: list[dict] = []
    prev_day: DayInputs | None = None
    prev_end: dict[str, tuple[float, float | None]] = {}
    for d in sorted(days, key=lambda x: x.date):
        record: dict = {"date": d.date, "simulated": False, "warmup": False, "results": {}}
        out.append(record)
        day_model = model_for(d) if model_for is not None else model
        if not can_simulate(d) or d.indoor_start is None or day_model is None:
            prev_day, prev_end = d, {}
            continue
        continuing = prev_day is not None and _is_next_day(prev_day, d) and "replay" in prev_end
        record["warmup"] = not continuing
        sun = sun_for(d, prev_day) if sun_for is not None else None
        schedules = arm_schedules(d, **schedule_kwargs)
        ends: dict[str, tuple[float, float | None]] = {}
        real = (d.indoor_start, stored_for(d, prev_day) if stored_for is not None else None)
        for arm in wanted:
            sched = schedules.get(arm)
            if sched is None:
                continue
            start_temp, stored = prev_end.get(arm, prev_end["replay"]) if continuing else real
            res = run_scenario(day_model, d, sched, start_temp, sun, preheat=preheat and arm != "plan", stored=stored)
            if res is None:
                continue
            record["results"][arm] = res
            ends[arm] = (res.end_temp, res.end_stored)
        record["simulated"] = "replay" in record["results"]
        prev_day, prev_end = d, ends if record["simulated"] else {}
    return out


# ── Early start before a scheduled step ────────────────────────────


def comfort_steps(setpoints: list[list]) -> list[tuple[float, str, float, float]]:
    """``(minute, mode, old, new)`` for each single jump toward comfort.

    A heat setpoint going up, or a cool setpoint coming down, by at least
    ``RECOVERY_STEP_F`` from one row to the next.
    """
    steps: list[tuple[float, str, float, float]] = []
    prev: tuple[str, float | None, float | None] | None = None
    for row in setpoints:
        cur = _effective_row(row[1], row[2], row[3])
        if prev is not None and float(row[0]) > 0:
            if prev[1] is not None and cur[1] is not None and cur[1] - prev[1] >= RECOVERY_STEP_F - 1e-9:
                steps.append((float(row[0]), "heat", prev[1], cur[1]))
            if prev[2] is not None and cur[2] is not None and prev[2] - cur[2] >= RECOVERY_STEP_F - 1e-9:
                steps.append((float(row[0]), "cool", prev[2], cur[2]))
        prev = cur
    return steps


def preheat_evidence(day: DayInputs) -> list[bool]:
    """What each of the day's steps says about early starts: True, it started early; False, it did not.

    A step that says nothing either way (the house was already there, or the
    system was only holding the old setpoint) is left out. Read from the
    hourly record: the minutes the system ran in the step's hour before the
    step, and how the house, as the thermostat saw it, sat against the old
    and new setpoints in that hour.
    """
    out: list[bool] = []
    seen = day.observed_indoor()
    for minute, mode, old, new in comfort_steps(day.setpoints):
        h = int((minute - 1e-9) // 60)
        if h < 1 or h >= day.hours:
            continue
        run = day.heat_min if mode == "heat" else day.cool_min
        temp = seen[h] if h < len(seen) else None
        if temp is None or h >= len(run):
            continue
        before = minute - h * 60  # minutes of the hour ahead of the step
        if run[h - 1] >= 60 - PREHEAT_IDLE_MIN:
            # Running into the hour: what ran in it ran from its start.
            pre = min(run[h], before)
        else:
            # Past the step it runs to close the gap, so the rest came before.
            pre = max(0.0, min(before, run[h] - (60 - before)))
        sign = 1.0 if mode == "heat" else -1.0
        if pre >= PREHEAT_MIN_RUN_MIN and sign * (temp - old) > PREHEAT_PAST_F:
            out.append(True)
        elif (
            pre < PREHEAT_IDLE_MIN
            and run[h - 1] < PREHEAT_IDLE_MIN
            and before >= 2 * PREHEAT_MIN_RUN_MIN
            and sign * (new - temp) > PREHEAT_SHORT_F
        ):
            out.append(False)
    return out


def learn_preheat(days: Iterable[DayInputs]) -> bool:
    """Whether this thermostat starts early for its scheduled steps.

    Decided by the most recent ``PREHEAT_LEARN_STEPS`` steps that say either
    way, on days the optimizer was not writing the setpoints: at least
    ``PREHEAT_MIN_SEEN`` early starts, and more of them than not.
    """
    votes: list[bool] = []
    for day in sorted(days, key=lambda d: d.date, reverse=True):
        if day.controlled > PLAN_MAX_CONTROLLED:
            continue
        votes.extend(preheat_evidence(day))
        if len(votes) >= PREHEAT_LEARN_STEPS:
            break
    votes = votes[:PREHEAT_LEARN_STEPS]
    early = sum(votes)
    return early >= PREHEAT_MIN_SEEN and early * 2 > len(votes)


def _early_start(day: DayInputs, minute: float) -> tuple[float, int] | None:
    """``(lead minutes, hour it began)`` of the heating that ran into the step at ``minute``.

    From the hourly record, so good to a few minutes: a run is followed back
    through every hour it filled but for a short break, and on through an hour
    it rested in once the house was there. None when nothing ran into the step.
    """
    h = int((minute - 1e-9) // 60)
    run = day.heat_min
    if h < 1 or h >= min(day.hours, len(run)):
        return None
    before = minute - h * 60
    if run[h - 1] >= 60 - EARLY_BREAK_MIN:
        lead = min(run[h], before)
    else:
        # Past the step it runs to close the gap, so the rest came before.
        lead = max(0.0, min(before, run[h] - (60 - before)))
    if lead <= 0 and run[h - 1] < PREHEAT_IDLE_MIN:
        return None
    # What ran in the earliest hour is taken to have run to its end.
    began = h
    while began > 0 and run[began - 1] >= PREHEAT_IDLE_MIN:
        through = 60 - EARLY_BREAK_MIN
        if began < h and run[began] < through and run[began - 1] < through:
            break
        began -= 1
        lead = minute - 60 * (began + 1) + run[began]
    return lead, began


def early_starts(days: Iterable[DayInputs]) -> list[tuple[str, float]]:
    """``(date, pace)`` of each heating early start, oldest first.

    The pace is the gap to the coming setpoint when the heat came on over the
    time that was left (F per hour): what the thermostat allowed itself, not
    what the house then did. Read from the hourly record, for steps the
    schedule makes at the same time on other days too. A run that began at
    the old setpoint and lasted for hours was holding it through a cold night,
    and says nothing about when the thermostat would have started.
    """
    found: list[tuple[str, float, float, float]] = []  # (date, minute, old, new)
    by_date: dict[str, DayInputs] = {}
    for day in sorted(days, key=lambda d: d.date):
        if day.controlled > PLAN_MAX_CONTROLLED:
            continue
        by_date[day.date] = day
        last = None
        for minute, mode, old, new in comfort_steps(day.setpoints):
            if mode != "heat" or (last is not None and minute - last <= EARLY_RAMP_MIN):
                continue
            last = minute
            for row in day.setpoints:
                heat = _effective_row(row[1], row[2], row[3])[1]
                if heat is not None and minute <= float(row[0]) <= minute + EARLY_RAMP_MIN:
                    new = max(new, heat)
            found.append((day.date, minute, old, new))
    out: list[tuple[str, float]] = []
    for when, minute, old, new in found:
        if len({d for d, m, _o, _n in found if abs(m - minute) <= EARLY_SAME_STEP_MIN}) < EARLY_STEP_DAYS:
            continue
        day = by_date[when]
        start = _early_start(day, minute)
        if start is None or start[0] < EARLY_MIN_LEAD_MIN:
            continue
        lead, hour = start
        seen = day.observed_indoor()
        temp = seen[hour] if hour < len(seen) else None
        if temp is None or new - temp < EARLY_MIN_GAP_F:
            continue
        if temp - old < EARLY_HELD_F and lead > EARLY_HELD_MAX_MIN:
            continue
        out.append((when, (new - temp) / lead * 60.0))
    return out


def early_pace(starts: list[tuple[str, float]], before: str | None = None) -> float | None:
    """The pace (F per hour) the thermostat allows for an early start, or None.

    The median of its last few, so a thermostat that was reset or that has
    adapted is followed within days. ``before``: as it stood on that date;
    the first few stand in for the days ahead of them.
    """
    use = starts if before is None else [s for s in starts if s[0] < before]
    use = use[-EARLY_STARTS_USED:] if len(use) >= EARLY_STARTS_MIN else starts[:EARLY_STARTS_USED]
    if len(use) < EARLY_STARTS_MIN:
        return None
    paces = sorted(p for _d, p in use)
    mid = len(paces) // 2
    return round(paces[mid] if len(paces) % 2 else (paces[mid - 1] + paces[mid]) / 2, 2)


# ── Aux run classification (section 5.4) ───────────────────────────


def recovery_windows(setpoints: list[list]) -> list[tuple[float, float]]:
    """Windows around heat setpoint increases of at least ``RECOVERY_STEP_F``.

    Each window runs from ``RECOVERY_BEFORE_MIN`` before the increase to
    ``RECOVERY_AFTER_MIN`` after it (the thermostat starts recovering ahead
    of the scheduled step). A smart-recovery ramp, a chain of small rises no
    more than ``RECOVERY_RAMP_GAP_MIN`` apart, counts as one increase from
    its first rise to its last.
    """
    rises: list[tuple[float, float]] = []  # (minute, rise F)
    prev_heat: float | None = None
    for row in setpoints:
        heat = row[2] if row[1] in ("heat", "heat_cool") else None
        if heat is not None and prev_heat is not None and heat > prev_heat:
            rises.append((float(row[0]), heat - prev_heat))
        if heat is not None:
            prev_heat = heat
    windows: list[tuple[float, float]] = []
    i = 0
    while i < len(rises):
        first = last = rises[i][0]
        total = rises[i][1]
        j = i + 1
        while j < len(rises) and rises[j][0] - last <= RECOVERY_RAMP_GAP_MIN:
            last = rises[j][0]
            total += rises[j][1]
            j += 1
        if total >= RECOVERY_STEP_F - 1e-9:
            windows.append((first - RECOVERY_BEFORE_MIN, last + RECOVERY_AFTER_MIN))
        i = j
    return windows


def classify_aux_run(
    run: list,
    windows: list[tuple[float, float]],
    threshold_f: float | None = None,
) -> str:
    """``recovery``, ``cold`` or ``other`` for one ``[start, end, mean_outdoor, ...]`` run."""
    start, end, outdoor = float(run[0]), float(run[1]), run[2]
    for w0, w1 in windows:
        if start < w1 and end > w0:
            return "recovery"
    limit = DEFAULT_AUX_THRESHOLD_F if threshold_f is None else threshold_f
    if outdoor is not None and outdoor < limit:
        return "cold"
    return "other"


def classify_aux(inputs: DayInputs, threshold_f: float | None = None) -> dict[str, float]:
    """Aux hours per class for one day.

    ``threshold_f`` is ``aux_heat_learner.threshold_f`` when learned; None
    uses the 35 F default.
    """
    windows = recovery_windows(inputs.setpoints)
    hours = dict.fromkeys(AUX_CLASSES, 0.0)
    for run in inputs.aux_runs:
        cls = classify_aux_run(run, windows, threshold_f)
        hours[cls] += max(0.0, float(run[1]) - float(run[0])) / 60.0
    return hours


# ── Beestat history import (section 7) ─────────────────────────────


def _num(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except ValueError:
        return None


HEAT_RUN_IDLE_MIN = 10.0  # a start counts after the compressor has been off this long
HEAT_RUN_WATCH_MIN = 25.0  # how long after a start the reading is followed (strips come at 30)
HEAT_RUN_MIN_WATCH = 15.0  # a shorter look says nothing about how far the reading falls
STEP_LEAD_MIN_F = 1.5  # a setpoint rise this large is a step the thermostat may start early for


class HeatRunTracker:
    """Follows the thermostat through its heating runs, sample by sample.

    What it keeps is the thermostat's behaviour, not the house's, and it is
    what ``learn_reading`` learns from:

    * ``starts``  ``[gap, fall, outdoor]``: how far below the heat setpoint
      the thermostat read when the compressor started after a rest, and how
      much further its reading fell over the next ``HEAT_RUN_WATCH_MIN``
      minutes of compressor alone (None for a shorter look).
    * ``stops``   ``[gap, last change]``: how far below the setpoint it read
      at the last sample of a compressor-only run, and how much the reading
      moved over that sample.
    * ``strips``  ``[gap, staged down]``: how far below the setpoint it read
      when strips went off, and 1 when the compressor carried on without
      them, 0 when the whole call ended.
    """

    KINDS = ("starts", "stops", "strips")

    def __init__(self) -> None:
        self.events: dict[str, list[list]] = {k: [] for k in self.KINDS}
        self._idle = 0.0
        self._run: list | None = None  # [gap, start reading, setpoint, outdoor, lowest, minutes]
        self._since_aux = HEAT_RUN_IDLE_MIN  # minutes since strips last ran
        self._prev: list | None = None  # [heating, aux, reading, setpoint, reading before]
        self._strip_end: list | None = None  # [gap, compressor-only minutes since]

    def note(
        self,
        dt: float,
        *,
        heating: bool,
        aux: bool,
        reading: float | None,
        setpoint: float | None,
        outdoor: float | None,
    ) -> None:
        """One sample: ``heating`` is the compressor heating, ``aux`` the strips."""
        prev = self._prev
        if prev is not None:
            was_heating, was_aux, last, last_sp, before = prev
            same_sp = setpoint is not None and last_sp is not None and abs(setpoint - last_sp) <= 0.2
            if was_heating and not heating and same_sp and last is not None and self._since_aux >= HEAT_RUN_IDLE_MIN:
                change = None if before is None else round(last - before, 2)
                self.events["stops"].append([round(last_sp - last, 2), change])
            if was_aux and not aux and self._strip_end is None:
                # Strips just went off: with the whole call, or ahead of the compressor?
                gap = None if last is None or last_sp is None or not same_sp else round(last_sp - last, 2)
                if gap is not None and not heating:
                    self.events["strips"].append([gap, 0])
                elif gap is not None:
                    self._strip_end = [gap, 0.0]
        if self._strip_end is not None:
            if aux:
                self.events["strips"].append([self._strip_end[0], 1])
                self._strip_end = None
            elif not heating:
                self.events["strips"].append([self._strip_end[0], 0])
                self._strip_end = None
            else:
                self._strip_end[1] += dt
                if self._strip_end[1] >= HEAT_RUN_IDLE_MIN + dt:
                    self.events["strips"].append([self._strip_end[0], 1])
                    self._strip_end = None
        self._note_start(dt, heating, aux, reading, setpoint, outdoor)
        self._since_aux = 0.0 if aux else self._since_aux + dt
        self._prev = [heating, aux, reading, setpoint, prev[2] if prev is not None else None]

    def _note_start(
        self, dt: float, heating: bool, aux: bool, reading: float | None, setpoint: float | None, outdoor: float | None
    ) -> None:
        if not heating:
            self.close()
            self._idle += dt
            return
        if self._run is None:
            fresh = self._idle >= HEAT_RUN_IDLE_MIN and not aux and reading is not None and setpoint is not None
            self._idle = 0.0
            if fresh:
                self._run = [setpoint - reading, reading, setpoint, outdoor, reading, 0.0]
            return
        run = self._run
        if aux or reading is None or setpoint is None or abs(setpoint - run[2]) > 0.2:
            self.close()
            return
        run[5] += dt
        run[4] = min(run[4], reading)
        if run[5] >= HEAT_RUN_WATCH_MIN:
            self.close()

    def close(self) -> None:
        run, self._run = self._run, None
        if run is None:
            return
        dip = round(run[1] - run[4], 2) if run[5] >= HEAT_RUN_MIN_WATCH else None
        self.events["starts"].append([round(run[0], 2), dip, None if run[3] is None else round(run[3], 1)])

    def snapshot(self) -> dict[str, list[list]]:
        """The events so far, without closing the run in progress."""
        return {k: [list(r) for r in v] for k, v in self.events.items() if v}

    def finish(self) -> dict[str, list[list]]:
        self.close()
        return self.snapshot()

    def to_dict(self) -> dict:
        return {
            "events": {k: [list(r) for r in v] for k, v in self.events.items()},
            "idle": self._idle,
            "run": self._run,
            "since_aux": self._since_aux,
            "prev": self._prev,
            "strip_end": self._strip_end,
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> HeatRunTracker:
        out = cls()
        if isinstance(data, dict):
            events = data.get("events") or {}
            out.events = {k: [list(r) for r in events.get(k) or []] for k in cls.KINDS}
            out._idle = float(data.get("idle") or 0.0)
            out._run = list(data["run"]) if data.get("run") else None
            out._since_aux = float(data.get("since_aux", HEAT_RUN_IDLE_MIN))
            out._prev = list(data["prev"]) if data.get("prev") else None
            out._strip_end = list(data["strip_end"]) if data.get("strip_end") else None
        return out


class StageClock:
    """Minutes since a thermostat last had reason to decide on backup heat.

    That is when the compressor began heating, when the heat setpoint rose, or
    when strips stopped with the compressor still running. One thermostat's
    20 months: seven strip starts in ten came 30 minutes after the compressor
    began, almost none later in the same run however far short the house was,
    and at once when the setpoint rose on a compressor already that far in
    (docs/dev/house-physics.md). So a start kept with a few minutes here and a
    long compressor run behind it came at a raised setpoint.
    """

    def __init__(self, minutes: float = 0.0, running: bool = False) -> None:
        self.minutes = minutes
        self.running = running  # strips, at the last step
        self._setpoint: float | None = None

    def note(self, dt: float, *, heating: bool, aux: bool, heat_sp: float | None) -> float:
        """Take one step. Returns the minutes counted before it."""
        if heating and (
            (self.running and not aux)
            or (
                heat_sp is not None and self._setpoint is not None and heat_sp - self._setpoint >= STAGE_SETPOINT_RISE_F
            )
        ):
            self.minutes = 0.0
        before = self.minutes if heating else 0.0
        self.minutes = before + dt if heating else 0.0
        if heat_sp is not None:
            self._setpoint = heat_sp
        self.running = aux
        return before


class RunTracker:
    """The thermostat's heating runs and, seen in a mirror, its cooling runs.

    Cooling starts above its setpoint and stops below, so the same tracker
    follows it on readings and setpoints with their sign turned. Its ``starts``
    and ``stops`` are kept as ``cool_starts`` and ``cool_stops``.
    """

    COOL = {"starts": "cool_starts", "stops": "cool_stops"}

    def __init__(self) -> None:
        self.heat = HeatRunTracker()
        self.cool = HeatRunTracker()

    def note(
        self,
        dt: float,
        *,
        heating: bool,
        cooling: bool,
        aux: bool,
        reading: float | None,
        heat_sp: float | None,
        cool_sp: float | None,
        outdoor: float | None,
    ) -> None:
        """One sample; the setpoints are None in a mode that does not use them."""
        self.heat.note(dt, heating=heating, aux=aux, reading=reading, setpoint=heat_sp, outdoor=outdoor)
        self.cool.note(
            dt,
            heating=cooling,
            aux=False,
            reading=None if reading is None else -reading,
            setpoint=None if cool_sp is None else -cool_sp,
            outdoor=outdoor,
        )

    def _both(self, heat: dict[str, list[list]], cool: dict[str, list[list]]) -> dict[str, list[list]]:
        return heat | {self.COOL[k]: v for k, v in cool.items() if k in self.COOL}

    def snapshot(self) -> dict[str, list[list]]:
        return self._both(self.heat.snapshot(), self.cool.snapshot())

    def finish(self) -> dict[str, list[list]]:
        return self._both(self.heat.finish(), self.cool.finish())

    def to_dict(self) -> dict:
        return {**self.heat.to_dict(), "cool": self.cool.to_dict()}

    @classmethod
    def from_dict(cls, data: dict | None) -> RunTracker:
        out = cls()
        out.heat = HeatRunTracker.from_dict(data)
        out.cool = HeatRunTracker.from_dict((data or {}).get("cool"))
        return out


class _DayBuilder:
    """Accumulates 5-minute rows of one local day into a ``DayInputs``.

    Keeps the day twice over: H with its offset from rows that carry room
    sensor readings, and the thermostat's own reading from every row. The
    day is recorded on H when enough rows had rooms, else on the thermostat
    (``signal = "thermostat"``), which keeps it out of the twin's fit.
    """

    def __init__(self, local_date: date, tz: tzinfo):
        midnight = datetime(local_date.year, local_date.month, local_date.day, tzinfo=tz)
        nxt = local_date + timedelta(days=1)
        next_midnight = datetime(nxt.year, nxt.month, nxt.day, tzinfo=tz)
        self.date = local_date.isoformat()
        self.start = midnight.astimezone(UTC)
        self.hours = round((next_midnight.astimezone(UTC) - self.start).total_seconds() / 3600)
        n = self.hours
        self.out_sum = [0.0] * n
        self.out_n = [0] * n
        self.hum_sum = [0.0] * n
        self.hum_n = [0] * n
        # [sum, count, top, start] for H and for the thermostat's reading.
        self.house = {"sum": [0.0] * n, "n": [0] * n, "top": [None] * n, "start": None}
        self.stat = {"sum": [0.0] * n, "n": [0] * n, "top": [None] * n, "start": None}
        self.off_sum = [0.0] * n
        self.off_n = [0] * n
        self.heat = [0.0] * n
        self.cool = [0.0] * n
        self.aux = [0.0] * n
        self.alone = [0.0] * n
        self.setpoints: list[list] = []
        self.rows = 0
        self.room_rows = 0
        self.aux_runs: list[list] = []
        self._run: list | None = None  # [start, end, outdoor_sum, outdoor_n]
        self._heat_sp: float | None = None
        self._cool_sp: float | None = None
        # Minutes the compressor has been heating without a break, carried
        # across midnight by the parser when rows are contiguous.
        self.heat_run_min = 0.0
        self.stage = StageClock()  # carried across midnight with it
        self.last_utc: datetime | None = None
        self.runs = RunTracker()
        self.air = AirTracker()
        self.moved = MovingAir()  # carried across midnight like ``heat_run_min``
        self.air_top: list[list[float] | None] = [None] * n

    @staticmethod
    def _note(acc: dict, h: int, minute: float, value: float) -> None:
        if acc["start"] is None:
            acc["start"] = value
        acc["sum"][h] += value
        acc["n"][h] += 1
        if acc["top"][h] is None and minute - h * 60 < STEP_MINUTES:
            acc["top"][h] = value

    def add(self, when_utc: datetime, row: dict, convert: Callable[[float | None], float | None], step) -> None:
        """One row. ``step`` is the IndoorSignal step built from it (H and the offset)."""
        minute = (when_utc - self.start).total_seconds() / 60.0
        h = int(minute // 60)
        if h < 0 or h >= self.hours:
            return
        thermostat = convert(_num(row.get("Indoor Temperature")))
        outdoor = convert(_num(row.get("Outdoor Temperature")))
        self.rows += 1
        self._note(self.stat, h, minute, thermostat)
        if step.includes_rooms and step.house is not None:
            self.room_rows += 1
            self._note(self.house, h, minute, step.house)
            if step.offset is not None:
                self.off_sum[h] += step.offset
                self.off_n[h] += 1
        if self.last_utc is not None and when_utc - self.last_utc != timedelta(minutes=STEP_MINUTES):
            self.heat_run_min = 0.0
            self.stage = StageClock()
        self.last_utc = when_utc
        if outdoor is not None:
            self.out_sum[h] += outdoor
            self.out_n[h] += 1
        humidity = _num(row.get("Outdoor Humidity"))
        if humidity is not None:
            self.hum_sum[h] += humidity
            self.hum_n[h] += 1

        comp, aux, _fan = _beestat_runtime(row)
        comp_mode = (row.get("Compressor Mode") or "").strip()
        sys_mode = _BEESTAT_MODES.get((row.get("System Mode") or "").strip(), "off")
        heat_sp = convert(_num(row.get("Setpoint Heat")))
        cool_sp = convert(_num(row.get("Setpoint Cool")))
        # Carry the last known setpoint across a blank cell.
        if heat_sp is not None:
            self._heat_sp = heat_sp
        if cool_sp is not None:
            self._cool_sp = cool_sp
        staged = self.stage.note(
            STEP_MINUTES,
            heating=comp_mode == "heat" and comp > 0,
            aux=aux > 0,
            heat_sp=self._heat_sp if sys_mode in ("heat", "heat_cool") else None,
        )
        if comp_mode == "cool":
            self.cool[h] += comp
        elif comp_mode == "heat":
            self.heat[h] += max(comp, aux)
            self.alone[h] += max(aux - comp, 0.0)
        elif aux > 0:
            # Aux without compressor heating still counts as heating (3.1).
            self.heat[h] += aux
            self.alone[h] += aux
        self.aux[h] += aux

        if aux > 0:
            if self._run is not None and minute - self._run[1] <= 1e-6:
                self._run[1] = minute + STEP_MINUTES
            else:
                self._close_run()
                self._run = [minute, minute + STEP_MINUTES, 0.0, 0, self.heat_run_min, staged]
            if outdoor is not None:
                self._run[2] += outdoor
                self._run[3] += 1
        else:
            self._close_run()
        if self.air_top[h] is None and minute - h * 60 < STEP_MINUTES:
            self.air_top[h] = self.moved.top()
        self.moved.step(STEP_MINUTES, blown(_beestat_action(row), aux > 0))
        self.air.note(STEP_MINUTES, action=_beestat_action(row), aux=aux > 0, reading=step.house, outdoor=outdoor)
        heating = comp_mode == "heat" and comp > 0
        self.heat_run_min = self.heat_run_min + STEP_MINUTES if heating else 0.0

        self.runs.note(
            STEP_MINUTES,
            heating=heating,
            cooling=comp_mode == "cool" and comp > 0,
            aux=aux > 0,
            reading=thermostat,
            heat_sp=self._heat_sp if sys_mode in ("heat", "heat_cool") else None,
            cool_sp=self._cool_sp if sys_mode in ("cool", "heat_cool") else None,
            outdoor=outdoor,
        )
        single = self._cool_sp if sys_mode == "cool" else self._heat_sp
        mode, hsp, csp = setpoint_row(sys_mode, single, self._heat_sp, self._cool_sp)
        append_row(self.setpoints, int(round(minute)), mode, hsp, csp)

    def _close_run(self) -> None:
        if self._run is None:
            return
        start, end, osum, on, comp_before, staged = self._run
        mean_out = round(osum / on, 2) if on else None
        # An export gives no reading to take the gap from; the count toward strips (``StageClock``) comes last.
        self.aux_runs.append([int(round(start)), int(round(end)), mean_out, comp_before, None, staged])
        self._run = None

    def finish(self) -> DayInputs:
        self._close_run()
        n = self.hours
        on_house = self.rows > 0 and self.room_rows >= IMPORT_HOUSE_MIN_SHARE * self.rows
        acc = self.house if on_house else self.stat
        return DayInputs(
            date=self.date,
            start_utc=self.start.isoformat(),
            hours=n,
            outdoor=[round(self.out_sum[h] / self.out_n[h], 2) if self.out_n[h] else None for h in range(n)],
            cloud=[None] * n,
            sun_up=[None] * n,
            indoor_start=acc["start"],
            indoor=[round(acc["sum"][h] / acc["n"][h], 2) if acc["n"][h] else None for h in range(n)],
            setpoints=self.setpoints,
            plan=[],
            heat_min=[round(v, 3) for v in self.heat],
            cool_min=[round(v, 3) for v in self.cool],
            aux_min=[round(v, 3) for v in self.aux],
            alone_min=[round(v, 3) for v in self.alone] if any(self.alone) else [],
            aux_runs=self.aux_runs,
            controlled=0.0,
            covered_min=float(self.rows * STEP_MINUTES),
            metered_kwh=None,
            source="import",
            indoor_top=list(acc["top"]),
            offset=(
                [round(self.off_sum[h] / self.off_n[h], 2) if self.off_n[h] else None for h in range(n)]
                if on_house
                else [0.0] * n
            ),
            signal="house" if on_house else "thermostat",
            humidity=(
                [round(self.hum_sum[h] / self.hum_n[h], 1) if self.hum_n[h] else None for h in range(n)]
                if any(self.hum_n)
                else []
            ),
            heat_runs=self.runs.finish() | self.air.finish(),
            air_top=[*self.air_top, self.moved.top()],
        )


def _beestat_runtime(row: dict) -> tuple[float, float, float]:
    """Compressor, strip and fan minutes in a 5-minute row.

    Beestat stores stage 1 as the time *only* stage 1 ran (``Compressor 1`` is
    the thermostat's stage-1 time minus its stage-2 time), so the total is the
    two columns added. The same holds for the strips.
    """
    comp = ((_num(row.get("Compressor 1")) or 0.0) + (_num(row.get("Compressor 2")) or 0.0)) / 60.0
    aux = ((_num(row.get("Auxiliary Heat 1")) or 0.0) + (_num(row.get("Auxiliary Heat 2")) or 0.0)) / 60.0
    fan = (_num(row.get("Fan")) or 0.0) / 60.0
    return comp, aux, fan


def _beestat_action(row: dict) -> str:
    """What the system was doing in the row, as a thermostat's hvac_action."""
    comp, aux, fan = _beestat_runtime(row)
    comp_mode = (row.get("Compressor Mode") or "").strip()
    if comp > 0 or aux > 0:
        return "cooling" if comp_mode == "cool" else "heating"
    return "fan" if fan > 0 else "idle"


def parse_beestat_csv(lines: Iterable[str], tz: tzinfo | str) -> list[DayInputs]:
    """Parse a Beestat 5-minute export into one ``DayInputs`` per local day.

    ``Timestamp`` is the thermostat's naive local time; runtime columns are
    seconds in the 5-minute row (0-300). Rows with an empty indoor
    temperature are skipped (Beestat writes the repeated fall-back hour as
    empty rows). Only days with at least 20 hours of rows are returned.
    Cloud and sun are unknown. Each aux run records how long the compressor
    had been heating without a break when it started.

    ``Indoor Temperature`` is what the Ecobee compared with its setpoints,
    blended from whichever sensors it thought occupied. H is rebuilt from the
    per-sensor ``<name> - Temperature`` columns by the same IndoorSignal the
    live cycle uses, and the blended column becomes the offset. A Celsius
    export is converted.
    """
    from .indoor_signal import IndoorSignal

    zone = ZoneInfo(tz) if isinstance(tz, str) else tz
    reader = csv.DictReader(lines)
    sensor_columns = [name for name in reader.fieldnames or [] if name.endswith(_SENSOR_SUFFIX)]

    # Decide the unit from the first rows before using any of them.
    buffered: list[dict] = []
    for row in reader:
        if _num(row.get("Indoor Temperature")) is not None:
            buffered.append(row)
        if len(buffered) >= 288:
            break
    indoor_values = [_num(r.get("Indoor Temperature")) for r in buffered]
    celsius = bool(indoor_values) and statistics.median(indoor_values) < IMPORT_CELSIUS_BELOW

    def convert(value: float | None) -> float | None:
        if value is None or not celsius:
            return value
        return value * 9.0 / 5.0 + 32.0

    signal = IndoorSignal(getattr(zone, "key", None))
    days: list[DayInputs] = []
    builder: _DayBuilder | None = None
    last_naive: datetime | None = None
    fold = 0
    for row in _chain_rows(buffered, reader):
        if _num(row.get("Indoor Temperature")) is None:
            continue
        stamp = (row.get("Timestamp") or "").strip()
        try:
            naive = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            continue
        # A wall-clock time that repeats or goes backwards is the second
        # pass through a fall-back hour.
        if last_naive is None or naive.date() != last_naive.date():
            fold = 0
        elif naive <= last_naive:
            fold = 1
        elif not (fold == 1 and naive.hour == last_naive.hour):
            fold = 0
        last_naive = naive
        when = naive.replace(tzinfo=zone, fold=fold).astimezone(UTC)
        if builder is None or builder.date != naive.date().isoformat():
            prev_builder = builder
            if builder is not None:
                _keep(days, builder)
            builder = _DayBuilder(naive.date(), zone)
            if prev_builder is not None:
                builder.heat_run_min = prev_builder.heat_run_min
                builder.stage = prev_builder.stage
                builder.last_utc = prev_builder.last_utc
                builder.moved = MovingAir(prev_builder.moved.units)
        rooms = {
            name[: -len(_SENSOR_SUFFIX)]: value
            for name in sensor_columns
            if (value := convert(_num(row.get(name)))) is not None
        }
        step = signal.step(rooms, convert(_num(row.get("Indoor Temperature"))), _beestat_action(row), when)
        builder.add(when, row, convert, step)
    if builder is not None:
        _keep(days, builder)
    return days


def _chain_rows(first: list[dict], rest: Iterable[dict]) -> Iterable[dict]:
    yield from first
    yield from rest


def _keep(days: list[DayInputs], builder: _DayBuilder) -> None:
    if builder.rows * STEP_MINUTES >= MIN_IMPORT_COVERED_MIN:
        days.append(builder.finish())
