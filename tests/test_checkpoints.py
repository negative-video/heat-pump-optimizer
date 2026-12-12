"""Checkpoints: the house or its equipment changed on a known date.

Covers the record (learning/checkpoints.py), the eras in the twin ledger and
the dated stores, the coordinator's apply and take-back, and the services.
"""

from __future__ import annotations

import asyncio
import copy
import math
import random
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.heatpump_optimizer import coordinator_checkpoint
from custom_components.heatpump_optimizer.coordinator_checkpoint import CheckpointMixin
from custom_components.heatpump_optimizer.dashboard_archive import DashboardArchive
from custom_components.heatpump_optimizer.engine.twin import DayInputs
from custom_components.heatpump_optimizer.learning.ab_trial import ABTrial
from custom_components.heatpump_optimizer.learning.aux_heat_learner import AuxHeatEvent, AuxHeatLearner
from custom_components.heatpump_optimizer.learning.checkpoints import (
    CROSS_MIN_DAYS,
    KIND_BOTH,
    KIND_ENVELOPE,
    KIND_EQUIPMENT,
    Checkpoint,
    CheckpointError,
    CheckpointLog,
    compare_facts,
    degree_day_change,
)
from custom_components.heatpump_optimizer.learning.energy_baseline import DayEnergyRecord, EnergyBaseline
from custom_components.heatpump_optimizer.learning.performance_profiler import PerformanceProfiler
from custom_components.heatpump_optimizer.learning.power_store import PowerHourStore
from custom_components.heatpump_optimizer.learning.strip_signal import DuctStripDetector
from custom_components.heatpump_optimizer.learning.twin_ledger import BEFORE_KEY, ERA_MIN_DAYS, TwinLedger

TODAY = "2026-12-11"


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# ── The record ───────────────────────────────────────────────────────


class TestCheckpointLog:
    def test_era_starts_after_the_work_window(self):
        log = CheckpointLog()
        cp = log.add("2026-12-03", KIND_ENVELOPE, "New windows", today=TODAY, work_days=3)
        assert cp.era_start == "2026-12-06"
        assert log.era_start == "2026-12-06"
        assert log.era_of("2026-12-02") == 0
        assert log.era_of("2026-12-04") == -1  # the work window is in neither era
        assert log.era_of("2026-12-06") == 1

    def test_no_checkpoint_means_one_era(self):
        log = CheckpointLog()
        assert log.latest is None and log.era_start is None
        assert log.era_of("2020-01-01") == 0

    @pytest.mark.parametrize(
        ("day", "kind", "work", "code"),
        [
            ("2026-12-12", KIND_ENVELOPE, 0, "future"),
            ("2026-12-01", "windows", 0, "kind"),
            ("not a day", KIND_ENVELOPE, 0, "date"),
            ("2026-12-01", KIND_ENVELOPE, 31, "work_days"),
            ("2026-12-01", KIND_ENVELOPE, -1, "work_days"),
        ],
    )
    def test_rejects(self, day, kind, work, code):
        log = CheckpointLog()
        with pytest.raises(CheckpointError) as err:
            log.add(day, kind, "x", today=TODAY, work_days=work)
        assert err.value.code == code
        assert log.items == []

    def test_must_follow_the_last_one(self):
        log = CheckpointLog()
        log.add("2026-06-01", KIND_ENVELOPE, "Attic insulation", today=TODAY, work_days=2)
        with pytest.raises(CheckpointError) as err:
            log.add("2026-06-03", KIND_EQUIPMENT, "Heat pump", today=TODAY)
        assert err.value.code == "order"
        log.add("2026-06-04", KIND_EQUIPMENT, "Heat pump", today=TODAY)
        assert [c.kind for c in log.items] == [KIND_ENVELOPE, KIND_EQUIPMENT]

    def test_only_the_latest_can_be_taken_back(self):
        log = CheckpointLog()
        log.add("2026-06-01", KIND_ENVELOPE, "a", today=TODAY, restore={"profiler": {"x": 1}})
        log.add("2026-09-01", KIND_EQUIPMENT, "b", today=TODAY, restore={"profiler": {"x": 2}})
        assert log.items[0].restore == {}
        assert log.items[1].restore == {"profiler": {"x": 2}}

    def test_default_label_and_trimming(self):
        log = CheckpointLog()
        cp = log.add("2026-06-01", KIND_EQUIPMENT, "   ", today=TODAY, note="n" * 500)
        assert cp.label == "New equipment"
        assert len(cp.note) == 300
        assert log.add("2026-09-01", KIND_ENVELOPE, "L" * 100, today=TODAY).label == "L" * 60

    def test_kinds(self):
        assert not Checkpoint("a", "2026-01-01", KIND_ENVELOPE, "x").resets_equipment
        assert Checkpoint("a", "2026-01-01", KIND_EQUIPMENT, "x").resets_equipment
        assert Checkpoint("a", "2026-01-01", KIND_BOTH, "x").resets_equipment

    def test_close_to_previous(self):
        log = CheckpointLog()
        log.add("2026-06-01", KIND_ENVELOPE, "a", today=TODAY)
        assert log.close_to_previous("2026-06-20")
        assert not log.close_to_previous("2026-07-15")

    def test_round_trip_and_bad_items(self):
        log = CheckpointLog()
        log.add("2026-06-01", KIND_ENVELOPE, "Windows", today=TODAY, work_days=2, before={"time_constant_h": 18.0})
        data = log.to_dict()
        data["items"].append({"id": "broken"})
        data["items"].append({"id": "odd", "date": "2026-09-01", "kind": "roof", "label": "Roof"})
        back = CheckpointLog.from_dict(data)
        assert [c.id for c in back.items] == ["2026-06-01", "odd"]
        assert back.items[0].before == {"time_constant_h": 18.0}
        assert back.items[0].work_days == 2
        assert back.items[1].kind == KIND_BOTH  # an unknown kind resets everything rather than nothing
        assert CheckpointLog.from_dict(None).items == []

    def test_summary_leaves_the_stored_learners_out(self):
        cp = Checkpoint("a", "2026-01-01", KIND_ENVELOPE, "x", restore={"profiler": {}}, before={"k": 1})
        assert set(cp.summary()) == {"id", "date", "era_start", "kind", "label", "work_days", "note"}


# ── The meter's view ─────────────────────────────────────────────────


def _dd_days(first: str, n: int, per_hdd: float, lo=10.0, hi=30.0, seed=1, cdd=False):
    rng = random.Random(seed)
    d0 = date.fromisoformat(first)
    out = []
    for k in range(n):
        dd = lo + (hi - lo) * rng.random()
        row = {"date": (d0 + timedelta(days=k)).isoformat(), "kwh": per_hdd * dd * rng.uniform(0.97, 1.03)}
        row.update({"hdd": 0.0, "cdd": dd} if cdd else {"hdd": dd, "cdd": 0.0})
        out.append(row)
    return out


class TestDegreeDayChange:
    def test_recovers_a_twenty_percent_cut(self):
        days = _dd_days("2026-10-01", 40, 1.5) + _dd_days("2026-11-12", 25, 1.2, seed=2)
        heat = degree_day_change(days, "2026-11-10", "2026-11-12")["heat"]
        assert heat["pct"] == pytest.approx(0.20, abs=0.03)
        assert heat["settled"]
        assert heat["before"] == pytest.approx(1.5, abs=0.05) and heat["after"] == pytest.approx(1.2, abs=0.05)

    def test_an_unchanged_house_is_within_noise(self):
        days = _dd_days("2026-10-01", 40, 1.5) + _dd_days("2026-11-12", 25, 1.5, seed=2)
        heat = degree_day_change(days, "2026-11-10", "2026-11-12")["heat"]
        assert abs(heat["pct"]) < 0.05 and not heat["settled"]

    def test_too_few_days_gives_no_figure(self):
        days = _dd_days("2026-10-01", 40, 1.5) + _dd_days("2026-11-12", CROSS_MIN_DAYS - 1, 1.2, seed=2)
        heat = degree_day_change(days, "2026-11-10", "2026-11-12")["heat"]
        assert "pct" not in heat
        assert heat["days_after"] == CROSS_MIN_DAYS - 1

    def test_only_weather_both_sides_saw(self):
        # A mild autumn before, a cold snap after: nothing in common, so no figure.
        days = _dd_days("2026-10-01", 30, 1.5, lo=2, hi=8) + _dd_days("2026-11-12", 20, 1.2, lo=25, hi=40, seed=2)
        heat = degree_day_change(days, "2026-11-10", "2026-11-12")["heat"]
        assert "pct" not in heat
        assert heat["days_before"] == 0 and heat["days_after"] == 0

    def test_work_window_days_count_for_neither_side(self):
        before = _dd_days("2026-10-01", 30, 1.5)
        window = [{"date": "2026-11-10", "kwh": 500.0, "hdd": 20.0, "cdd": 0.0}]
        after = _dd_days("2026-11-12", 20, 1.2, seed=2)
        with_window = degree_day_change(before + window + after, "2026-11-10", "2026-11-12")["heat"]
        without = degree_day_change(before + after, "2026-11-10", "2026-11-12")["heat"]
        assert with_window == without

    def test_cooling_is_judged_apart(self):
        days = _dd_days("2026-06-01", 30, 0.9, cdd=True) + _dd_days("2026-07-10", 20, 0.9, seed=2, cdd=True)
        out = degree_day_change(days, "2026-07-08", "2026-07-10")
        assert "heat" not in out and "cool" in out


# ── The house's facts ────────────────────────────────────────────────


def _facts(tc=18.0, drift=0.05, heat=(0.02, 1.0), hdd=1.5, heat_kw=3300.0, strip=9.6, aux=28.0, rng=(20, 60)):
    return {
        "time_constant_h": tc,
        "chart": {
            "resist": {"trendline": {"slope": drift, "intercept": -drift * 68.0}, "temp_range": list(rng)},
            "heat_1": {"trendline": {"slope": heat[0], "intercept": heat[1]}, "temp_range": list(rng)},
        },
        "kwh_per_hdd": hdd,
        "aux_threshold": aux,
        "power": {"heat": {"35": heat_kw}, "cool": {}, "strip_kw": strip},
    }


class TestCompareFacts:
    def test_a_tighter_house(self):
        rows = {r["key"]: r for r in compare_facts(_facts(), _facts(tc=26.0, drift=0.035, hdd=1.1), equipment=False)}
        assert rows["time_constant"]["before"] == 18.0 and rows["time_constant"]["now"] == 26.0
        assert rows["time_constant"]["better"] is True  # holds heat longer
        assert rows["drift_cold"]["better"] is True  # loses less per hour in the cold
        assert rows["drift_cold"]["before"] == pytest.approx(0.05 * 33, abs=0.01)
        assert rows["kwh_per_hdd"]["better"] is True
        # Windows do not change the equipment, so its rows stay out.
        assert not {"heat_kw", "strip_kw", "aux_threshold"} & set(rows)

    def test_a_worse_house_says_so(self):
        rows = {r["key"]: r for r in compare_facts(_facts(), _facts(tc=12.0, hdd=2.0), equipment=False)}
        assert rows["time_constant"]["better"] is False
        assert rows["kwh_per_hdd"]["better"] is False

    def test_a_small_difference_is_not_a_change(self):
        rows = {r["key"]: r for r in compare_facts(_facts(), _facts(tc=18.6, hdd=1.52), equipment=False)}
        assert rows["time_constant"]["changed"] is False and rows["time_constant"]["better"] is None
        assert rows["kwh_per_hdd"]["changed"] is False

    def test_a_row_waits_for_both_sides(self):
        now = _facts()
        now.pop("time_constant_h")
        now["chart"] = {}
        keys = {r["key"] for r in compare_facts(_facts(), now, equipment=False)}
        assert "time_constant" not in keys and "drift_cold" not in keys and "heat_rate" not in keys
        assert compare_facts(_facts(), {}, equipment=True) == []

    def test_response_is_read_only_where_both_were_seen(self):
        # The old house was only seen below 40 F, the new one only above 70 F.
        rows = compare_facts(_facts(rng=(10, 40)), _facts(rng=(70, 95)), equipment=False)
        assert not {"drift_cold", "drift_hot", "heat_rate"} & {r["key"] for r in rows}

    def test_equipment_rows(self):
        rows = {r["key"]: r for r in compare_facts(_facts(), _facts(heat_kw=2400.0, strip=5.0, aux=18.0), equipment=True)}
        assert rows["heat_kw"]["before"] == 3.3 and rows["heat_kw"]["now"] == 2.4 and rows["heat_kw"]["better"]
        assert rows["strip_kw"]["better"] is True
        assert rows["aux_threshold"]["better"] is True  # backup heat holds off until colder


# ── A synthetic house ────────────────────────────────────────────────


def _house(n: int, first: str, loss: float = 0.05, seed: int = 9, tin: float = 68.0, lo: float = 25.0, span: float = 20.0):
    """One-node house on a thermostat: dT/dt = loss * (out - T) + 4 F/h while heating.

    ``loss`` is the envelope: 0.05 per hour is a 20-hour time constant.
    Returns the days and the closing indoor temperature, to chain a second run.
    """
    rng = random.Random(seed)
    out = []
    d0 = date.fromisoformat(first)
    on = False
    for k in range(n):
        day = (d0 + timedelta(days=k)).isoformat()
        start = datetime.fromisoformat(day).replace(tzinfo=UTC)
        base = lo + span * rng.random()
        outdoor = [base + 4 * math.sin((h - 9) / 24 * 2 * math.pi) for h in range(24)]
        heat, tops, indoor = [], [], []
        for h in range(24):
            sp = 68.0 if 6 <= h < 22 else 64.0
            tops.append(tin)
            mins = acc = 0.0
            for _ in range(12):
                if tin < sp - 0.5:
                    on = True
                elif tin > sp + 0.5:
                    on = False
                tin += (loss * (outdoor[h] - tin) + (4.0 if on else 0.0)) / 12.0
                mins += 5.0 if on else 0.0
                acc += tin
            heat.append(mins)
            indoor.append(acc / 12.0)
        out.append(
            DayInputs(
                date=day,
                start_utc=start.isoformat(),
                hours=24,
                outdoor=outdoor,
                cloud=[None] * 24,
                sun_up=[None] * 24,
                indoor_start=tops[0],
                indoor=indoor,
                setpoints=[[0, "heat", 64.0, None], [360, "heat", 68.0, None], [1320, "heat", 64.0, None]],
                plan=[[0, "heat", 64.0, None]],
                heat_min=heat,
                cool_min=[0.0] * 24,
                aux_min=[0.0] * 24,
                aux_runs=[],
                covered_min=1440.0,
                indoor_top=tops,
            )
        )
    return out, tin


CHECKPOINT = "2026-02-20"
_CLOSE = {"rated_heat": 3000, "rated_cool": 3000}


@pytest.fixture(scope="module")
def old_house():
    """Fifty winter days of the house before the work, closed into a ledger."""
    led = TwinLedger("UTC", 40.0, -80.0)
    days, tin = _house(50, "2026-01-01")
    for d in days:
        led.close_day(d, **_CLOSE)
    return led.to_dict(), days, tin


def _ledger(old_house) -> tuple[TwinLedger, list, float]:
    data, days, tin = old_house
    return TwinLedger.from_dict(copy.deepcopy(data), "UTC"), days, tin


def _after(led: TwinLedger, tin: float, loss: float, n: int = 40, first: str = CHECKPOINT, **kw) -> list:
    days, _ = _house(n, first, loss=loss, seed=4, tin=tin, **kw)
    for d in days:
        led.close_day(d, **_CLOSE)
    return days


class TestTwinEras:
    def test_the_old_model_is_kept_and_a_new_one_starts(self, old_house):
        led, _, _ = _ledger(old_house)
        old_fit = led.fit
        prior = led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        assert led.prior_fit is old_fit
        assert led.fit is not old_fit and led.fit.dates == set() if isinstance(led.fit.dates, set) else not led.fit.dates
        assert sum(led.fit.days) == 0
        assert prior["grade"] in ("good", "fair") and prior["days"] > 0
        assert prior["out"]["heat"][0] < prior["out"]["heat"][1]

    def test_statistics_read_only_the_new_house(self, old_house):
        led, _, tin = _ledger(old_house)
        assert len(led.valid_records()) >= 20
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        assert led.valid_records() == []
        assert led.accuracy()["grade"] == "warming_up"
        assert len(led.valid_records(all_eras=True)) >= 20  # nothing was deleted
        _after(led, tin, 0.035)
        assert all(r["date"] >= CHECKPOINT for r in led.valid_records())
        assert led.valid_records()  # the new fit became ready and simulates again

    def test_the_new_fit_never_sees_the_old_house(self, old_house):
        led, old_days, tin = _ledger(old_house)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        _after(led, tin, 0.035, n=5)
        assert all(d >= CHECKPOINT for d in led.fit.dates)
        # A day from before the change that arrives late (a recorder replay) stays out of it.
        late = old_days[-1]
        led.close_day(late, **_CLOSE)
        assert late.date not in led.fit.dates
        assert all(d >= CHECKPOINT for d in led.fit.dates)

    def test_backdated_checkpoint_refits_from_the_days_since(self, old_house):
        led, _, tin = _ledger(old_house)
        _after(led, tin, 0.035, n=10)  # ten days of the new house learned as if nothing happened
        assert any(d >= CHECKPOINT for d in led.fit.dates) and any(d < CHECKPOINT for d in led.fit.dates)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        assert sorted(led.fit.dates)[0] >= CHECKPOINT and len(led.fit.dates) == 10
        # Runs the mixed model gave those days are withdrawn; the old-house arm is filled in.
        new = [r for d, r in led.records.items() if d >= CHECKPOINT]
        assert all(not r["simulated"] and r["arms"] == {} for r in new)
        assert all(BEFORE_KEY in r for r in new)

    def test_work_window_days_are_in_neither_era(self, old_house):
        led, _, tin = _ledger(old_house)
        led.start_era(CHECKPOINT, "2026-02-23", freeze_watts=False)
        days = _after(led, tin, 0.035, n=12)
        window = [d.date for d in days[:3]]
        assert not set(window) & set(led.fit.dates)
        assert all(BEFORE_KEY not in led.records[d] for d in window)
        assert all(r["date"] >= "2026-02-23" for r in led.valid_records())

    def test_a_tighter_house_shows_its_saving(self, old_house):
        led, _, tin = _ledger(old_house)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        tight = _after(led, tin, 0.035)
        # The truth: the same weather on the unchanged house.
        same, _ = _house(40, CHECKPOINT, loss=0.05, seed=4, tin=tin)
        truth = 1 - sum(sum(d.heat_min) for d in tight) / sum(sum(d.heat_min) for d in same)
        heat = led.era_change(0.18, 400.0)["heat"]
        assert truth == pytest.approx(0.30, abs=0.04)
        assert heat["pct"] == pytest.approx(truth, abs=0.06)
        assert heat["settled"] and heat["days"] == 40
        assert heat["saved_cost"] == pytest.approx(heat["saved_kwh"] * 0.18, abs=0.01)
        assert heat["saved_co2_g"] == pytest.approx(heat["saved_kwh"] * 400.0, abs=40.0)
        assert "cool" not in led.era_change()  # a winter job says nothing of summer yet

    def test_an_unchanged_house_is_too_small_to_tell(self, old_house):
        led, _, tin = _ledger(old_house)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        _after(led, tin, 0.05)
        heat = led.era_change()["heat"]
        assert abs(heat["pct"]) < 0.06
        assert not heat["settled"]

    def test_a_leakier_house_shows_its_cost(self, old_house):
        led, _, tin = _ledger(old_house)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        _after(led, tin, 0.065)
        heat = led.era_change()["heat"]
        assert heat["pct"] < -0.15 and heat["settled"]

    def test_not_settled_before_enough_days(self, old_house):
        led, _, tin = _ledger(old_house)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        _after(led, tin, 0.035, n=ERA_MIN_DAYS - 4)
        heat = led.era_change()["heat"]
        assert not heat["settled"] and heat["days_needed"] == 4

    def test_days_colder_than_the_old_house_saw_are_left_out(self, old_house):
        led, _, tin = _ledger(old_house)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        _after(led, tin, 0.035, n=10, lo=-15.0, span=5.0)
        heat = led.era_change()["heat"]
        assert heat["days"] == 0 and heat["outside_range"] == 10
        assert heat["pct"] is None and not heat["settled"]

    def test_no_checkpoint_no_comparison(self, old_house):
        led, _, _ = _ledger(old_house)
        assert led.era_change() is None
        assert led.payload(datetime(2026, 2, 20, tzinfo=UTC))["era"] is None
        assert not any(BEFORE_KEY in r for r in led.records.values())

    def test_lifetime_reaches_back_past_the_checkpoint(self, old_house):
        led, _, _ = _ledger(old_house)
        recs_before = [r for r in led.valid_records() if "schedule" in r["arms"]]
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        assert [r for r in led.valid_records(all_eras=True) if "schedule" in r["arms"]] == recs_before

    def test_new_equipment_freezes_the_old_days_watts(self, old_house):
        led, _, tin = _ledger(old_house)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=True)
        _after(led, tin, 0.05, n=5)
        old_watts = {d: dict(r["watts"]) for d, r in led.records.items() if d < CHECKPOINT}
        changed = led.reprice(rated_heat=2000, rated_cool=2000)
        assert changed == 5
        assert {d: r["watts"] for d, r in led.records.items() if d < CHECKPOINT} == old_watts
        assert all(r["watts"]["heat"] == 2000.0 for d, r in led.records.items() if d >= CHECKPOINT)
        # The old house is priced at what the old equipment drew.
        assert led.prior["watts"]["heat"] == 3000.0

    def test_an_envelope_change_still_reprices_everything(self, old_house):
        led, _, _ = _ledger(old_house)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        assert led.reprice(rated_heat=2000, rated_cool=2000) == len(led.records)
        assert led.prior["watts"] is None

    def test_new_equipment_is_measured_in_energy_not_runtime(self, old_house):
        """Same envelope, a unit that draws a third less: runtime is unchanged, kWh is not."""
        led, _, tin = _ledger(old_house)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=True)
        days, _ = _house(30, CHECKPOINT, loss=0.05, seed=4, tin=tin)
        for d in days:
            led.close_day(d, rated_heat=2000, rated_cool=2000)
        heat = led.era_change()["heat"]
        assert heat["pct"] == pytest.approx(1 / 3, abs=0.07)
        assert heat["settled"]

    def test_taking_it_back_restores_the_old_fit_with_the_days_since(self, old_house):
        led, _, tin = _ledger(old_house)
        n_before = len(led.fit.dates)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=True)
        _after(led, tin, 0.05, n=6)
        led.undo_era()
        assert led.era_start is None and led.prior_fit is None and led.watts_frozen_before is None
        assert len(led.fit.dates) == n_before + 6
        assert led.era_change() is None
        assert not any(BEFORE_KEY in r for r in led.records.values())
        assert len(led.valid_records()) >= 20  # the old days count again

    def test_taking_back_the_second_of_two_returns_to_the_first(self, old_house):
        led, _, tin = _ledger(old_house)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        _after(led, tin, 0.035, n=30)
        first = {
            "era_start": led.era_start,
            "era_checkpoint": led.era_checkpoint,
            "watts_frozen_before": led.watts_frozen_before,
            "prior": led.prior,
            "prior_fit": led.prior_fit.to_dict(),
        }
        led.start_era("2026-03-25", "2026-03-25", freeze_watts=True)
        led.undo_era(first)
        assert led.era_start == CHECKPOINT and led.prior_fit is not None
        assert led.era_change()["heat"]["days"] == 30

    def test_round_trip_keeps_the_era(self, old_house):
        led, _, tin = _ledger(old_house)
        led.start_era(CHECKPOINT, "2026-02-22", freeze_watts=True)
        _after(led, tin, 0.035, n=20)
        back = TwinLedger.from_dict(copy.deepcopy(led.to_dict()), "UTC")
        assert (back.era_start, back.era_checkpoint, back.watts_frozen_before) == ("2026-02-22", CHECKPOINT, CHECKPOINT)
        assert back.prior == led.prior
        assert back.prior_fit.coefficients() == pytest.approx(led.prior_fit.coefficients())
        assert back.era_change() == led.era_change()

    def test_a_working_copy_adopts_the_era(self, old_house):
        led, _, _ = _ledger(old_house)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=True)
        tmp = TwinLedger.from_dict({"fit": led.fit.to_dict()}, "UTC")
        assert tmp.era_start is None
        tmp.adopt_era(led)
        assert tmp.era_start == CHECKPOINT and tmp.prior_fit is led.prior_fit and tmp.watts_frozen_before == CHECKPOINT

    def test_an_import_of_old_days_does_not_teach_the_new_fit(self, old_house):
        led, _, tin = _ledger(old_house)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        _after(led, tin, 0.035, n=5)
        older, _ = _house(30, "2025-11-01", seed=7)
        for d in older:
            d.source = "import"
            d.signal = "house"
        counts = led.add_imported(older, **_CLOSE)
        assert counts["merged"] == 30
        assert all(d >= CHECKPOINT for d in led.fit.dates)
        # They are run on the house they belonged to, and stay out of today's statistics.
        assert any(led.records[d.date]["simulated"] for d in older)
        assert all(r["date"] >= CHECKPOINT for r in led.valid_records(include_import=True))


# ── The dated stores ─────────────────────────────────────────────────


def _energy_day(day: str, hdd: float, kwh: float) -> DayEnergyRecord:
    return DayEnergyRecord(
        date=day,
        kwh=kwh,
        mean_outdoor_f=65.0 - hdd,
        cdd=0.0,
        hdd=hdd,
        covered_minutes=1440.0,
        temp_covered_minutes=1440.0,
        optimizer_fraction=0.0,
        measured_fraction=1.0,
    )


class TestStoreEras:
    def _baseline(self) -> EnergyBaseline:
        base = EnergyBaseline()
        for row in _dd_days("2026-10-01", 30, 1.5) + _dd_days("2026-11-12", 20, 1.0, seed=2):
            base._days.append(_energy_day(row["date"], row["hdd"], row["kwh"]))
        return base

    def test_energy_slope_describes_the_house_as_it_is_now(self):
        base = self._baseline()
        mixed = base.fit().kwh_per_hdd
        base.set_era("2026-11-12")
        assert base.fit().kwh_per_hdd == pytest.approx(1.0, abs=0.08)
        assert mixed > 1.2
        assert len(base.days) == 50  # nothing deleted
        base.set_era(None)
        assert base.fit().kwh_per_hdd == pytest.approx(mixed)

    def test_energy_era_survives_a_restart(self):
        base = self._baseline()
        base.set_era("2026-11-12")
        back = EnergyBaseline.from_dict(base.to_dict())
        assert back.era_start == "2026-11-12"
        assert back.fit().kwh_per_hdd == pytest.approx(base.fit().kwh_per_hdd, abs=1e-3)
        assert EnergyBaseline.from_dict(EnergyBaseline().to_dict()).era_start is None

    def _archive(self) -> DashboardArchive:
        arc = DashboardArchive()
        rng = random.Random(3)
        d0 = date(2026, 10, 1)
        for k in range(60):
            out = 30 + 25 * rng.random()
            slope = 0.5 if k < 40 else 0.25
            arc._days.append(
                {"d": (d0 + timedelta(days=k)).isoformat(), "out": out, "heat": max(0.0, slope * (60 - out)), "cool": 0.0, "aux": 0.0, "ctl": 0.0, "n": 24}
            )
        arc._samples = [[1, 1, 0.1, 0.2, 40.0, 5, False]] * 10
        arc._pending = [{"made": "x"}]
        return arc

    def test_runtime_trend_is_fitted_from_the_checkpoint_on(self):
        arc = self._archive()
        now = datetime(2026, 11, 30, tzinfo=UTC)
        assert arc.payload(now, now)["fit"]["slope"] == pytest.approx(0.42, abs=0.08)
        arc.start_era("2026-11-10")
        p = arc.payload(now, now)
        assert p["fit"]["slope"] == pytest.approx(0.25, abs=0.03)
        assert len(p["days"]) == 60  # the earlier days still draw
        assert p["era_start"] == "2026-11-10"

    def test_forecast_scores_from_the_old_model_are_dropped(self):
        arc = self._archive()
        arc.start_era("2026-11-10")
        assert arc._samples == [] and arc._pending == []
        back = DashboardArchive.from_dict(arc.to_dict())
        assert back.era_start == "2026-11-10"

    def test_taking_a_checkpoint_back_keeps_the_new_scores(self):
        arc = self._archive()
        arc.start_era(None, drop_scores=False)
        assert len(arc._samples) == 10 and arc.era_start is None

    def _power(self) -> PowerHourStore:
        store = PowerHourStore("UTC")
        t0 = int(datetime(2026, 11, 1, tzinfo=UTC).timestamp())
        for h in range(24 * 20):
            ts = t0 + 3600 * h
            store.hours[ts] = [0.5, 0.0, 0.0, 35.0, 1, 60.0, {}, 0.0, 0.5]
            store.meter[ts] = 1.6
        # Old readings: let every hour count as settled.
        store._meter_usable = lambda ts, newest: True
        return store

    def test_power_fit_reads_only_the_new_equipment(self):
        store = self._power()
        assert len(store.rows()) == 480
        store.mark_fitted()
        store.set_era("2026-11-11")
        assert store.dirty  # the fit must be redone
        rows = store.rows()
        assert len(rows) == 240 and min(r.day for r in rows) == "2026-11-11"
        assert len(store.hours) == 480  # the old hours stay on record

    def test_power_era_survives_a_restart(self):
        store = self._power()
        store.set_era("2026-11-11")
        back = PowerHourStore.from_dict(store.to_dict(), "UTC")
        assert back.era_start == "2026-11-11"
        assert PowerHourStore.from_dict(PowerHourStore("UTC").to_dict(), "UTC").era_start is None


# ── The coordinator ──────────────────────────────────────────────────


class _Coordinator(CheckpointMixin):
    """The learners a checkpoint touches, real where the test reads them."""

    def __init__(self, old_house=None):
        self._init_checkpoints()
        self.profiler = PerformanceProfiler()
        self.profiler._total_observations = 4321
        self._power_default_watts = 3300.0
        self.aux_heat_learner = AuxHeatLearner(default_hp_watts=3300.0)
        self.aux_heat_learner._t_aux_threshold = 27.0
        self.aux_heat_learner._events = [
            AuxHeatEvent("2026-11-0%dT06:00:00+00:00" % k, 26.0, 60.0, 25.0, 3.0, 20.0) for k in (1, 2, 3)
        ]
        self.aux_heat_learner._learned_hp_watts = 3111.0
        self.aux_heat_learner._hp_sample_count = 40
        self.duct_strip_detector = DuctStripDetector()
        self.duct_strip_detector._band_runs = {30: 9}
        self.power_hours = PowerHourStore("UTC")
        self.power_fit = MagicMock()
        self.power_fit.to_dict.return_value = {"heat": [], "cool": [], "marker": "old"}
        self.power_fit.table.side_effect = lambda mode: {35: 3300.0} if mode == "heat" else {}
        self.power_fit.strip_kw = 9.6
        self.strip_estimates = {"2026-11-01": 1.0, "2026-12-08": 2.0}
        self.power_review = [{"d": "2026-11-01"}, {"d": "2026-12-08"}]
        self._power_rows_signature = (1, 2, 3)
        self.sensor_hub = MagicMock()
        self.energy_baseline = EnergyBaseline()
        self.dashboard_archive = DashboardArchive()
        self.dashboard_archive._samples = [[1, 1, 0.1, 0.2, 40.0, 5, False]]
        self.ab_trial = ABTrial()
        if old_house is not None:
            self.twin_ledger = TwinLedger.from_dict(copy.deepcopy(old_house[0]), "UTC")
        else:
            self.twin_ledger = TwinLedger("UTC", 40.0, -80.0)
        self._twin_summary_cache = "stale"
        self._confidence_threshold_reached = True
        self._last_model_alert = True
        self._last_profiler_status = "ready"
        self._history_bootstrap_completed = True
        self._history_bootstrap_result = "ok"
        self._bootstrap_retry_count = 2
        self._bootstrap_retry_unsub = None
        self._persist_state = AsyncMock()
        self._async_save_power_fit = AsyncMock()
        self._try_history_bootstrap = AsyncMock()
        self.async_request_refresh = AsyncMock()
        self._link_energy_baseline = MagicMock()
        self._reprice_stored_days = MagicMock()
        self._install_power_fit = MagicMock()
        self._schedule_twin_catch_up = MagicMock()

    def _get_active_model(self):
        return None

    def _thermal_profile(self):
        return SimpleNamespace(as_dict=lambda: {"time_constant_hours": 18.5})

    def _build_profiler_chart_data(self):
        line = {"slope": 0.05, "intercept": -3.4}
        return {m: {"trendline": line, "temp_range": [20, 60], "bins": []} for m in ("resist", "heat_1", "cool_1")}


@pytest.fixture
def clock():
    now = datetime(2026, 12, 11, 15, 0, tzinfo=UTC)
    with (
        patch.object(coordinator_checkpoint.dt_util, "now", return_value=now),
        patch.object(coordinator_checkpoint.dt_util, "utcnow", return_value=now),
    ):
        yield now


class TestCoordinatorCheckpoint:
    def test_envelope_change_relearns_the_house_and_keeps_the_equipment(self, clock):
        c = _Coordinator()
        old_profiler, old_duct, old_fit = c.profiler, c.duct_strip_detector, c.power_fit
        out = _run(c.async_add_checkpoint(KIND_ENVELOPE, "New windows", "2026-12-08", work_days=2))
        assert out["checkpoint"]["era_start"] == "2026-12-10"
        assert out["combined_with_previous"] is False
        # Drift and response start again; the replay is re-armed.
        assert c.profiler is not old_profiler and c.profiler.total_observations == 0
        assert c._history_bootstrap_completed is False and c._bootstrap_retry_count == 0
        assert c._confidence_threshold_reached is False
        c._try_history_bootstrap.assert_awaited_once()
        # When backup heat comes on is relearned; what the compressor draws is not.
        assert not c.aux_heat_learner.is_learned
        assert c.aux_heat_learner._learned_hp_watts == 3111.0
        assert c.duct_strip_detector is old_duct
        assert c.power_fit is old_fit
        assert c.power_hours.era_start is None
        assert c._power_rows_signature == (1, 2, 3)
        # The dated stores point at the new house.
        assert c.energy_baseline.era_start == "2026-12-10"
        assert c.dashboard_archive.era_start == "2026-12-10" and c.dashboard_archive._samples == []
        assert c.twin_ledger.era_start == "2026-12-10" and c.twin_ledger.era_checkpoint == "2026-12-08"
        assert c.twin_ledger.watts_frozen_before is None
        assert c._twin_summary_cache is None
        c._persist_state.assert_awaited()
        c._async_save_power_fit.assert_awaited()

    def test_equipment_change_also_relearns_the_draw(self, clock):
        c = _Coordinator()
        old_duct = c.duct_strip_detector
        _run(c.async_add_checkpoint(KIND_EQUIPMENT, "Heat pump", "2026-12-05"))
        assert c.power_fit is None
        c.sensor_hub.set_power_fit.assert_called_once_with(None)
        assert c.power_hours.era_start == "2026-12-05"
        assert c.duct_strip_detector is not old_duct
        assert c.aux_heat_learner._learned_hp_watts == 3300.0  # back to the configured default
        assert c.strip_estimates == {"2026-12-08": 2.0}
        assert c.power_review == [{"d": "2026-12-08"}]
        assert c._power_rows_signature is None
        assert c.twin_ledger.watts_frozen_before == "2026-12-05"

    def test_defaults_to_today(self, clock):
        c = _Coordinator()
        out = _run(c.async_add_checkpoint(KIND_BOTH))
        assert out["checkpoint"]["date"] == "2026-12-11"
        assert out["checkpoint"]["label"] == "Changes to the house and equipment"

    def test_what_was_known_is_kept(self, clock):
        c = _Coordinator()
        _run(c.async_add_checkpoint(KIND_EQUIPMENT, "Heat pump", "2026-12-05"))
        cp = c.checkpoints.latest
        assert cp.before["time_constant_h"] == 18.5
        assert cp.before["aux_threshold"] == 27.0
        assert cp.before["power"] == {"heat": {"35": 3300.0}, "cool": {}, "strip_kw": 9.6}
        assert cp.before["chart"]["resist"]["temp_range"] == [20, 60]
        assert cp.restore["profiler"]["total_observations"] == 4321
        assert cp.restore["power_fit"]["marker"] == "old"
        assert cp.restore["twin"]["era_start"] is None

    def test_a_refused_checkpoint_touches_nothing(self, clock):
        c = _Coordinator()
        profiler = c.profiler
        with pytest.raises(CheckpointError):
            _run(c.async_add_checkpoint(KIND_ENVELOPE, "x", "2027-01-01"))
        with pytest.raises(CheckpointError):
            _run(c.async_add_checkpoint("roof", "x", "2026-12-01"))
        assert c.profiler is profiler and c.checkpoints.items == []
        assert c.twin_ledger.era_start is None and c.energy_baseline.era_start is None
        c._persist_state.assert_not_awaited()

    def test_a_running_trial_is_stopped(self, clock):
        c = _Coordinator()
        c.ab_trial.start(clock, period_days=3, total_days=28)
        assert c.ab_trial.is_active
        _run(c.async_add_checkpoint(KIND_ENVELOPE, "x", "2026-12-10"))
        assert not c.ab_trial.is_active

    def test_a_failed_replay_does_not_lose_the_checkpoint(self, clock):
        c = _Coordinator()
        c._try_history_bootstrap = AsyncMock(side_effect=RuntimeError("recorder down"))
        out = _run(c.async_add_checkpoint(KIND_ENVELOPE, "x", "2026-12-10"))
        assert out["checkpoint"]["id"] == "2026-12-10"
        c._persist_state.assert_awaited()

    def test_two_changes_close_together_are_flagged(self, clock):
        c = _Coordinator()
        _run(c.async_add_checkpoint(KIND_ENVELOPE, "Windows", "2026-11-20"))
        out = _run(c.async_add_checkpoint(KIND_EQUIPMENT, "Heat pump", "2026-12-05"))
        assert out["combined_with_previous"] is True
        assert c.checkpoint_payload()["combined_with_previous"] is True

    def test_history_replays_stop_at_the_change(self, clock):
        c = _Coordinator()
        assert c._history_days(10) == 10
        _run(c.async_add_checkpoint(KIND_ENVELOPE, "x", "2026-12-08", work_days=1))
        # Era starts 12-09 00:00; now is 12-11 15:00.
        assert c._history_days(10) == pytest.approx(2.625)
        assert c._history_days(1) == 1
        c2 = _Coordinator()
        _run(c2.async_add_checkpoint(KIND_ENVELOPE, "x", "2026-12-09", work_days=5))
        assert c2._history_days(10) == 0.0  # still inside the work window

    def test_taking_it_back_restores_the_learners(self, clock):
        c = _Coordinator()
        _run(c.async_add_checkpoint(KIND_EQUIPMENT, "Heat pump", "2026-12-05"))
        c.dashboard_archive._samples = [[9, 1, 0.1, 0.2, 40.0, 5, False]]
        out = _run(c.async_remove_checkpoint())
        assert out["removed"]["id"] == "2026-12-05" and out["restored"] is True
        assert c.checkpoints.items == []
        assert c.profiler.total_observations == 4321
        assert c._history_bootstrap_completed is True  # nothing to replay into a restored model
        assert c.aux_heat_learner.threshold_f == 27.0
        assert c.duct_strip_detector._band_runs == {30: 9}
        assert c.power_hours.era_start is None
        assert c.energy_baseline.era_start is None and c.dashboard_archive.era_start is None
        # Scores from before the checkpoint come back, ahead of those earned since.
        assert [s[0] for s in c.dashboard_archive._samples] == [1, 9]
        assert c.twin_ledger.era_start is None
        c._reprice_stored_days.assert_called_once()
        assert c.checkpoint_payload() is None

    def test_taking_back_the_second_returns_to_the_first(self, clock):
        c = _Coordinator()
        _run(c.async_add_checkpoint(KIND_ENVELOPE, "Windows", "2026-10-01"))
        _run(c.async_add_checkpoint(KIND_EQUIPMENT, "Heat pump", "2026-12-05"))
        _run(c.async_remove_checkpoint())
        assert [cp.id for cp in c.checkpoints.items] == ["2026-10-01"]
        assert c.energy_baseline.era_start == "2026-10-01"
        assert c.twin_ledger.era_start == "2026-10-01" and c.twin_ledger.watts_frozen_before is None
        assert c.power_hours.era_start is None
        # The first cannot be taken back any more: its stored learners were let go.
        assert c.checkpoint_payload()["can_undo"] is False
        out = _run(c.async_remove_checkpoint())
        assert out["restored"] is False and c.energy_baseline.era_start is None

    def test_nothing_to_take_back(self, clock):
        c = _Coordinator()
        assert _run(c.async_remove_checkpoint()) == {"removed": None}
        c._persist_state.assert_not_awaited()

    def test_payload_is_empty_until_the_house_changes(self, clock):
        assert _Coordinator().checkpoint_payload() is None

    def test_payload(self, clock, old_house):
        c = _Coordinator(old_house)
        for row in _dd_days("2026-10-20", 30, 1.5) + _dd_days("2026-11-22", 19, 1.1, seed=2):
            c.energy_baseline._days.append(_energy_day(row["date"], row["hdd"], row["kwh"]))
        _run(c.async_add_checkpoint(KIND_ENVELOPE, "New windows", "2026-11-20", work_days=2, note="Triple pane"))
        p = c.checkpoint_payload()
        assert p["label"] == "New windows" and p["kind"] == KIND_ENVELOPE and p["note"] == "Triple pane"
        assert p["era_start"] == "2026-11-22" and p["days"] == 19 and p["in_work_window"] is False
        assert p["meter"]["heat"]["pct"] == pytest.approx(0.27, abs=0.05)
        assert p["relearning"]["twin_days_needed"] > 0
        assert p["can_undo"] is True and p["history"] == []
        assert "restore" not in p and "before" not in p
        # The meter's slope already reads the new house; the thermal facts wait for the model.
        facts = {r["key"]: r for r in p["facts"]}
        assert facts["kwh_per_hdd"]["changed"] and facts["kwh_per_hdd"]["better"] is True
        assert not facts["time_constant"]["changed"]

    def test_payload_inside_the_work_window(self, clock):
        c = _Coordinator()
        _run(c.async_add_checkpoint(KIND_ENVELOPE, "x", "2026-12-10", work_days=4))
        p = c.checkpoint_payload()
        assert p["in_work_window"] is True and p["days"] == 0

    def test_survives_a_restart(self, clock):
        c = _Coordinator()
        _run(c.async_add_checkpoint(KIND_EQUIPMENT, "Heat pump", "2026-12-05", work_days=1))
        back = CheckpointLog.from_dict(copy.deepcopy(c.checkpoints.to_dict()))
        assert back.era_start == "2026-12-06"
        assert back.latest.restore["profiler"]["total_observations"] == 4321


# ── The replay itself ────────────────────────────────────────────────


class TestBootstrapClamp:
    def _stub(self, days_allowed: float):
        from custom_components.heatpump_optimizer.coordinator_persistence import PersistenceMixin

        class _P(PersistenceMixin):
            pass

        p = _P()
        p.hass = MagicMock()
        p.climate_entity_id = "climate.x"
        p.sensor_hub = MagicMock()
        p.sensor_hub._thermostat_temp_entities = []
        p.sensor_hub._outdoor_temp_entities = []
        p.sensor_hub._outdoor_humidity_entities = []
        p.sensor_hub._indoor_temp_entities = []
        p._weather_entity_ids = []
        p.profiler = MagicMock()
        p.indoor_signal = MagicMock()
        p._history_bootstrap_completed = False
        p._history_bootstrap_result = None
        p._bootstrap_retry_count = 0
        p._persist_state = AsyncMock()
        p._history_days = lambda days: min(days, days_allowed)
        return p

    def test_a_checkpoint_made_today_replays_nothing(self):
        p = self._stub(0.01)
        with patch(
            "custom_components.heatpump_optimizer.learning.history_bootstrap.async_bootstrap_from_history",
            new=AsyncMock(),
        ) as replay:
            _run(p._try_history_bootstrap())
        replay.assert_not_awaited()
        assert p._history_bootstrap_completed is True and p._history_bootstrap_result == "ok"

    def test_the_replay_reaches_back_only_to_the_change(self):
        p = self._stub(3.5)
        result = SimpleNamespace(success=True, reason="", signal=None, final_confidence=0.2, profiler_observations=10)
        with patch(
            "custom_components.heatpump_optimizer.learning.history_bootstrap.async_bootstrap_from_history",
            new=AsyncMock(return_value=result),
        ) as replay:
            _run(p._try_history_bootstrap())
        assert replay.await_args.kwargs["max_days"] == 3.5
        assert p._history_bootstrap_completed is True


# ── Found in review before release ───────────────────────────────────


class TestReviewFixes:
    def test_a_date_in_another_spelling_is_stored_canonically(self):
        log = CheckpointLog()
        cp = log.add("20261203", KIND_ENVELOPE, "x", today=TODAY)
        assert cp.date == "2026-12-03" and cp.id == "2026-12-03" and cp.era_start == "2026-12-03"

    def test_days_that_cannot_be_run_again_keep_their_runs(self, old_house):
        led, days, _ = _ledger(old_house)
        back = days[len(days) // 2].date  # a checkpoint entered late
        gone = [r["date"] for r in led.valid_records() if r["date"] >= back][:5]
        assert len(gone) == 5
        for d in gone:
            led.inputs.pop(d, None)  # as if pruned after 60 days
        arms = {d: copy.deepcopy(led.records[d]["arms"]) for d in gone}
        total = len(led.valid_records(all_eras=True))
        led.start_era(back, back, freeze_watts=False)
        for d in gone:
            assert led.records[d]["arms"] == arms[d] and led.records[d]["simulated"]
        # Kept for the long run, not counted as the new house's accuracy.
        assert not {r["date"] for r in led.valid_records()} & set(gone)
        assert {r["date"] for r in led.valid_records(all_eras=True)} >= set(gone)
        led.undo_era()
        assert len(led.valid_records(all_eras=True)) >= len(gone)
        assert all("old_model" not in led.records[d] for d in gone)
        assert total >= len(led.valid_records(all_eras=True))

    def test_a_late_checkpoint_does_not_trust_a_mixed_old_model(self, old_house):
        led, days, _ = _ledger(old_house)
        on_time = TwinLedger.from_dict(led.to_dict(), "UTC")
        on_time.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False)
        assert on_time.prior["mixed_days"] == 0 and on_time.era_change(None, None)["trusted"]
        late = days[-20].date
        led.start_era(late, late, freeze_watts=False)
        assert led.prior["mixed_days"] >= 8
        change = led.era_change(None, None)
        assert change["trusted"] is False and change["mixed_days"] == led.prior["mixed_days"]

    def test_the_old_house_is_graded_on_its_own_days(self, old_house):
        led, days, _ = _ledger(old_house)
        late = days[-10].date
        want = len([r for r in led.valid_records() if r["date"] < late][-30:])
        prior = led.start_era(late, late, freeze_watts=False)
        assert prior["days"] == want

    def test_the_old_model_keeps_the_thermostat_settings_it_was_graded_with(self, old_house):
        led, _, _ = _ledger(old_house)
        base = SimpleNamespace(heat_differential=0.5, cool_differential=0.7, heat_balance_point=30.0,
                               rated_power_watts=3300.0, aux_power_watts=9600.0)
        led.start_era(CHECKPOINT, CHECKPOINT, freeze_watts=False, base_model=base)
        assert led.prior["base"]["heat_differential"] == 0.5
        again = TwinLedger.from_dict(led.to_dict(), "UTC")
        assert again.prior["base"] == led.prior["base"]

    def test_runs_are_made_again_after_adding_and_after_undoing(self, clock):
        c = _Coordinator()
        _run(c.async_add_checkpoint(KIND_ENVELOPE, "New windows", "2026-12-08"))
        c._schedule_twin_catch_up.assert_called_once()
        _run(c.async_remove_checkpoint())
        assert c._schedule_twin_catch_up.call_count == 2

    def test_an_open_work_window_starts_the_model_again_when_it_ends(self, clock):
        c = _Coordinator()
        _run(c.async_add_checkpoint(KIND_ENVELOPE, "New windows", TODAY, work_days=3))
        cp = c.checkpoints.latest
        assert cp.window_closed is False
        during = c.profiler
        during._total_observations = 77  # learned while the work went on
        c._checkpoint_day_rolled("2026-12-12")
        assert c.profiler is during
        c._checkpoint_day_rolled(cp.era_start)
        assert c.profiler is not during and c.profiler.total_observations == 0
        assert cp.window_closed is True
        after = c.profiler
        c._checkpoint_day_rolled("2026-12-20")
        assert c.profiler is after
        assert CheckpointLog.from_dict(c.checkpoints.to_dict()).latest.window_closed is True

    def test_a_window_already_over_is_closed_from_the_start(self, clock):
        c = _Coordinator()
        _run(c.async_add_checkpoint(KIND_ENVELOPE, "New windows", "2026-12-01", work_days=3))
        assert c.checkpoints.latest.window_closed is True

    def test_undo_cancels_a_waiting_replay_and_returns_dropped_strip_days(self, clock):
        c = _Coordinator()
        _run(c.async_add_checkpoint(KIND_EQUIPMENT, "Heat pump", "2026-12-08"))
        assert "2026-11-01" not in c.strip_estimates
        c.strip_estimates["2026-12-10"] = 3.0
        unsub = MagicMock()
        c._bootstrap_retry_unsub = unsub
        _run(c.async_remove_checkpoint())
        unsub.assert_called_once()
        assert c._bootstrap_retry_unsub is None
        assert c.strip_estimates == {"2026-11-01": 1.0, "2026-12-08": 2.0, "2026-12-10": 3.0}
        assert [d["d"] for d in c.power_review] == ["2026-11-01", "2026-12-08"]


# ── Found by a checkpoint on the live house ──────────────────────────


class TestLiveRunFixes:
    def test_an_idle_mild_day_counts_toward_the_season_the_old_house_needed(self):
        from custom_components.heatpump_optimizer.learning.twin_ledger import _era_season

        idle = {"actual": {"heat_h": 0.0, "aux_h": 0.0, "cool_h": 0.0, "out": 62.0}}
        assert _era_season(idle, {"heat_h": 1.3, "aux_h": 0.0, "cool_h": 0.0}) == "heat"
        assert _era_season(idle, {"heat_h": 0.0, "aux_h": 0.0, "cool_h": 2.0}) == "cool"
        assert _era_season(idle, {"heat_h": 0.0, "aux_h": 0.0, "cool_h": 0.0}) == "cool"  # 62 F, nothing needed
        ran = {"actual": {"heat_h": 0.0, "aux_h": 0.0, "cool_h": 3.0, "out": 80.0}}
        assert _era_season(ran, {"heat_h": 1.0, "aux_h": 0.0, "cool_h": 0.0}) == "cool"

    def test_undo_puts_back_the_runs_days_had_before(self, old_house):
        led, days, _ = _ledger(old_house)
        back = days[-6].date
        kept = copy.deepcopy({d: r for d, r in led.records.items() if d >= back})
        before = led.accuracy()
        led.start_era(back, back, freeze_watts=False)
        assert all(not led.records[d]["arms"] for d in kept if d in led.inputs)
        led.undo_era({"records": kept})
        assert {d: led.records[d]["arms"] for d in kept} == {d: r["arms"] for d, r in kept.items()}
        assert led.accuracy() == before

    def test_the_houses_figures_wait_until_the_model_has_relearned(self, clock):
        c = _Coordinator()
        c.profiler.confidence = lambda: 0.64
        _run(c.async_add_checkpoint(KIND_ENVELOPE, "New windows", "2026-12-04"))
        c.profiler.confidence = lambda: 0.47  # a week of relearning on the same house
        out = c.checkpoint_payload()
        assert out["facts"] == []
        assert out["relearning"]["facts_ready"] is False and out["relearning"]["facts_days_needed"] == 7

    def test_the_houses_figures_show_once_it_has(self, clock):
        c = _Coordinator()
        c.profiler.confidence = lambda: 0.64
        _run(c.async_add_checkpoint(KIND_ENVELOPE, "New windows", "2026-11-20"))
        c.profiler.confidence = lambda: 0.60
        out = c.checkpoint_payload()
        assert out["relearning"]["facts_ready"] is True
        assert {r["key"] for r in out["facts"]} >= {"time_constant"}
        assert not {r["key"] for r in out["facts"]} & {"kwh_per_hdd", "kwh_per_cdd"}  # no meter days yet
