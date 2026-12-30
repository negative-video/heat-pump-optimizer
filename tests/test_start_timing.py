"""When the equipment starts next, and the range around it (engine/start_timing.py)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from custom_components.heatpump_optimizer.coordinator_twin import TwinMixin
from custom_components.heatpump_optimizer.engine.data_types import ForecastPoint, ScheduleEntry
from custom_components.heatpump_optimizer.engine.performance_model import PerformanceModel
from custom_components.heatpump_optimizer.engine.start_timing import (
    EARLY,
    LATE,
    MARGINS_MIN,
    MIDDLE,
    NextStart,
    StartWatch,
    gap_left,
    next_start,
)
from custom_components.heatpump_optimizer.engine.thermal_simulator import ThermalSimulator
from custom_components.heatpump_optimizer.engine.twin import DayInputs, RunTracker
from custom_components.heatpump_optimizer.engine.twin_house import TwinFit, learn_reading
from custom_components.heatpump_optimizer.learning.twin_ledger import TwinLedger

NOW = datetime(2026, 1, 12, 18, 0, tzinfo=UTC)


def _at(minutes: float) -> datetime:
    return NOW + timedelta(minutes=minutes)


class _House:
    """Drifts and heats at fixed rates, with a thermostat that starts 1.1 F low."""

    heat_differential = cool_differential = 1.0
    heat_balance_point = 25.0

    def __init__(self, drift: float = -0.5, reading: dict | None = None):
        self.drift = drift
        self.reading = {"on_f": 1.1, "off_f": 0.0} if reading is None else reading

    def passive_drift(self, *_a, **_k):
        return self.drift

    def heating_delta(self, *_a):
        return 3.0

    def cooling_delta(self, *_a):
        return -3.0

    aux_heating_delta = heating_delta


def _run(house, start=68.0, target=68.0, mode="heat", lean=0.0, gap=0.0, hours=12, **kwargs):
    weather = [ForecastPoint(time=NOW + timedelta(hours=h), outdoor_temp=40.0) for h in range(hours + 1)]
    entries = [ScheduleEntry(NOW, _at(60 * hours), target, mode)]
    return ThermalSimulator(house, lean=lean).simulate(start, weather, entries, initial_gap=gap, **kwargs)


def _first(points) -> float | None:
    return next(((p.time - NOW).total_seconds() / 60 for p in points if p.hvac_running), None)


class TestTheSimulatedStart:
    def test_it_decides_on_what_the_thermostat_reads_now(self):
        plain = _first(_run(_House()))
        assert plain == 135
        assert _first(_run(_House(), gap=-0.5)) < plain < _first(_run(_House(), gap=0.5))

    def test_the_gap_fades_and_never_shows_in_the_forecast(self):
        assert gap_left(0) == 1.0 and gap_left(240) < 0.15
        assert _run(_House(), gap=-0.5)[0].indoor_temp == 68.0
        # A gap that lasted would start the heat an hour later; most of it is gone by then.
        assert _first(_run(_House(), gap=0.5)) - 135 < 40

    def test_a_lean_moves_the_first_start_and_nothing_after_it(self):
        first = [_first(_run(_House(), lean=z)) for z in (EARLY, MIDDLE, 0.0, LATE)]
        assert first == sorted(first) and len(set(first)) == 4
        points = _run(_House(), lean=EARLY)
        starts = [
            b.indoor_temp for a, b in zip(points, points[1:], strict=False) if b.hvac_running and not a.hvac_running
        ]
        assert starts[0] > 67.3 and all(t == pytest.approx(66.9, abs=0.1) for t in starts[1:])

    def test_a_run_in_progress_is_not_leaned_on(self):
        on = {"initial_hvac_on": True, "initial_mode": "heat"}
        house = _House()
        assert [p.indoor_temp for p in _run(house, start=66.0, lean=EARLY, **on)] == [
            p.indoor_temp for p in _run(house, start=66.0, **on)
        ]

    def test_cooling_starts_and_stops_where_this_thermostat_does(self):
        def turns(reading):
            points = _run(_House(drift=0.5, reading=reading), start=75.0, target=75.0, mode="cool")
            on = [
                a.indoor_temp for a, b in zip(points[1:], points, strict=False) if a.hvac_running and not b.hvac_running
            ]
            off = [
                a.indoor_temp for a, b in zip(points[1:], points, strict=False) if b.hvac_running and not a.hvac_running
            ]
            return on[0], off[0]

        assert turns({}) == pytest.approx((75.5, 74.5), abs=0.26)
        assert turns({"cool_on_f": 0.9, "cool_off_f": 0.2}) == pytest.approx((75.9, 74.8), abs=0.26)
        assert turns({"cool_on_f": 0.9})[0] == pytest.approx(75.9, abs=0.1)


class TestCoolingRunsAreLearned:
    def _tracker(self, runs=25):
        tracker = RunTracker()
        for _ in range(runs):
            for reading, cooling in [(75.5, False)] * 3 + [(75.9, True), (75.5, True), (75.1, True), (74.9, False)]:
                tracker.note(
                    5.0,
                    heating=False,
                    cooling=cooling,
                    aux=False,
                    reading=reading,
                    heat_sp=60.0,
                    cool_sp=75.0,
                    outdoor=88.0,
                )
        return tracker

    def test_from_the_samples_to_the_model(self):
        got = learn_reading(self._tracker().finish())
        assert got == {"cool_on_f": 0.9, "cool_off_f": 0.1}

    def test_runs_that_dry_the_house_count_in_the_stop(self):
        starts = [[0.9, None, 88.0]] * 40
        usual = learn_reading({"cool_starts": starts, "cool_stops": [[0.0, 0.0]] * 40})
        mixed = learn_reading({"cool_starts": starts, "cool_stops": [[0.0, 0.0]] * 30 + [[-1.6, 0.0]] * 10})
        assert usual["cool_off_f"] == 0.0 and mixed["cool_off_f"] == 0.4

    def test_a_restart_in_the_middle_of_a_run(self):
        tracker = self._tracker(1)
        tracker.note(
            5.0, heating=False, cooling=True, aux=False, reading=75.9, heat_sp=60.0, cool_sp=75.0, outdoor=88.0
        )
        again = RunTracker.from_dict(tracker.to_dict())
        assert again.finish() == tracker.finish() and "cool_starts" in again.snapshot()

    def test_an_updated_home_learns_them_from_days_it_already_holds(self):
        """The import after the update names days whose heating runs are in already."""
        fit, day = (
            TwinFit(40.0, -83.0),
            DayInputs.from_dict({"date": "2026-07-01", "start_utc": "2026-07-01T04:00:00+00:00", "hours": 24}),
        )
        day.heat_runs = {"starts": [[1.0, None, 40.0]]}
        assert fit.note_runs(day)
        day.heat_runs = {"starts": [[1.0, None, 40.0]], "cool_starts": [[0.9, None, 88.0]]}
        assert fit.note_runs(day) and not fit.note_runs(day)
        assert len(fit.heat_runs["starts"]) == 1 and len(fit.heat_runs["cool_starts"]) == 1


class TestTheRange:
    def _range(self, house, margins=(0.0, 0.0), start=68.0):
        return next_start(NOW, _at(720), "thermostat", lambda z: _run(house, start=start, lean=z), margins)

    def test_in_order_and_wider_with_margins(self):
        bare, wide = self._range(_House()), self._range(_House(), (30.0, 60.0))
        assert bare.mode == "heat" and NOW <= bare.earliest < bare.at < bare.latest
        assert bare.earliest - wide.earliest == timedelta(minutes=30)
        assert wide.latest - bare.latest == timedelta(minutes=60)
        assert (wide.soonest, wide.last) == (bare.soonest, bare.last)

    def test_a_fast_house_is_surer_than_one_levelling_off(self):
        fast, slow = self._range(_House(drift=-2.0)), self._range(_House(drift=-0.3))
        assert (slow.latest - slow.earliest) > 3 * (fast.latest - fast.earliest)

    def test_what_may_not_happen_is_said_so(self):
        assert self._range(_House(drift=0.5)) is None
        level = self._range(_House(drift=0.0), start=67.4)
        assert level.latest is None and level.earliest > NOW

    def test_it_never_begins_in_the_past(self):
        assert self._range(_House(), (300.0, 0.0)).earliest == NOW


def _found(soonest=60, at=90, last=120, margin=(45, 60), made=0, **over) -> NextStart:
    fields = {
        "made": _at(made), "until": _at(made + 720), "basis": "thermostat", "mode": "heat",
        "soonest": _at(soonest), "last": None if last is None else _at(last),
        "earliest": _at(max(made, soonest - margin[0])), "at": None if at is None else _at(at),
        "latest": None if last is None else _at(last + margin[1]),
    }  # fmt: skip
    return NextStart(**{**fields, **over})


class TestTheWatch:
    def _settle(self, watch, started, found=None):
        watch.hold(found or _found())
        watch.note(_at(started - 5), "idle", "heat")
        watch.note(_at(started), "heating", "heat")
        return watch.results[-1]

    def test_what_is_written_down(self):
        watch = StartWatch()
        assert self._settle(watch, 95) == ["2026-01-12", 0, 0, 5, True]
        assert self._settle(watch, 40) == ["2026-01-12", 20, 0, -50, True]  # within the margin
        assert self._settle(watch, 5) == ["2026-01-12", 55, 0, -85, False]
        assert self._settle(watch, 200) == ["2026-01-12", 0, 80, 110, False]
        assert watch.open is None

    def test_the_first_range_of_a_rest_is_the_one_judged(self):
        watch = StartWatch()
        watch.hold(_found())
        watch.hold(_found(soonest=300, at=320, last=340))
        assert watch.open.at == _at(90)

    def test_no_start_at_all(self):
        watch = StartWatch()
        watch.hold(_found())
        watch.note(_at(720), "idle", "heat")
        assert watch.results[-1] == ["2026-01-12", 0, 600, None, False]
        watch.hold(_found(at=None, last=None))
        watch.note(_at(720), "idle", "heat")
        assert watch.results[-1][4] is True  # it had said so

    def test_a_system_switched_off_or_handed_over_is_not_judged(self):
        watch = StartWatch()
        watch.hold(_found())
        watch.note(_at(10), "off", "off")
        assert watch.open is None and not watch.results
        watch.hold(_found())
        watch.hold(_found(soonest=300, basis="plan"))
        assert watch.open.basis == "plan" and not watch.results

    def test_margins_follow_what_this_home_needed(self):
        watch = StartWatch()
        for i in range(19):
            self._settle(watch, 95 if i % 4 else 40)
        assert watch.margins == MARGINS_MIN and watch.score() is None
        for i in range(81):
            self._settle(watch, 95 if i % 4 else 40)
        assert watch.margins == (20, 5.0)  # a quarter came 20 minutes sooner, none later
        assert watch.score() == {"count": 100, "within": 100, "typical_off_min": 5}

    def test_nine_in_ten_on_each_side(self):
        """The margin learned from a hundred starts holds nine in ten of the next."""
        watch = StartWatch()
        late = [round(90 * (i * 0.618034 % 1)) for i in range(300)]
        for minutes in late[:100]:
            self._settle(watch, 120 + minutes)
        held = sum(m <= watch.margins[1] for m in late[100:]) / 200
        assert 0.86 <= held <= 0.96


class TestTheLedger:
    def test_settled_by_the_live_cycle_and_kept_over_a_restart(self):
        led = TwinLedger("UTC", 40.0, -83.0)
        led.starts.hold(_found())
        led = TwinLedger.from_dict(led.to_dict(), "UTC")
        assert led.starts.open == _found()
        common = {"indoor_temp": 67.0, "outdoor_temp": 40.0, "hvac_mode": "heat", "target_temp": 68.0}
        led.record_cycle(_at(90), hvac_action="idle", **common)
        led.record_cycle(_at(95), hvac_action="heating", **common)
        assert TwinLedger.from_dict(led.to_dict(), "UTC").starts.results == [["2026-01-12", 0, 0, 5, True]]

    def test_a_ledger_from_before_this_or_with_a_broken_record_loads(self):
        data = TwinLedger("UTC", 40.0, -83.0).to_dict()
        for starts in (None, {"open": {"made": 3}}):
            assert TwinLedger.from_dict({**data, "starts": starts}, "UTC").starts.margins == MARGINS_MIN

    def test_a_background_job_does_not_lose_the_record(self):
        """An import works on a copy taken before it began and puts that in place."""
        coord = _coordinator()
        copy = TwinLedger.from_dict(coord.twin_ledger.to_dict(), "UTC")
        coord.twin_ledger.starts.hold(_found())
        coord.twin_ledger.starts.results.append(["2026-01-12", 0, 0, 5, True])
        coord._merge_twin_ledger(copy)
        assert coord.twin_ledger is copy and copy.starts.results and copy.starts.open is not None


class _Coordinator(TwinMixin):
    def _get_active_model(self):
        return PerformanceModel.from_defaults()


def _coordinator(basis="thermostat", entries=()):
    coord = _Coordinator()
    coord.twin_ledger = TwinLedger("UTC", 40.0, -83.0)
    coord._forecast_basis = basis
    coord.strategic = SimpleNamespace(schedule=SimpleNamespace(entries=list(entries)))
    coord.jobs = 0

    async def job(work):
        coord.jobs += 1
        return work()

    coord.hass = SimpleNamespace(async_add_executor_job=job)
    return coord


def _state(**over):
    fields = {"indoor_temp": 66.0, "hvac_mode": "heat", "hvac_action": "idle", "target_temp": 66.0}
    return SimpleNamespace(**{**fields, "target_temp_low": None, "target_temp_high": None, **over})


WEATHER = [ForecastPoint(time=NOW + timedelta(hours=h), outdoor_temp=20.0, sun_elevation=-10.0) for h in range(30)]


class TestPublishing:
    def _refresh(self, coord, minutes=0, **state):
        asyncio.run(coord._async_refresh_next_start(_at(minutes), _state(**state), WEATHER))
        return coord._next_start_data()

    def test_published_and_held_for_judging(self):
        coord = _coordinator()
        shown = self._refresh(coord)
        assert shown["mode"] == "heat"
        assert shown["earliest"] <= shown["likely"] <= shown["latest"]
        assert coord.twin_ledger.starts.open is not None

    def test_nothing_while_it_runs_is_off_or_has_no_weather(self):
        coord = _coordinator()
        self._refresh(coord)
        assert self._refresh(coord, 5, hvac_action="heating") is None
        assert self._refresh(coord, 10, hvac_mode="off", hvac_action="off") is None
        asyncio.run(coord._async_refresh_next_start(_at(15), _state(), []))
        assert coord._next_start_data() is None

    def test_worked_out_again_when_it_should_be(self):
        coord = _coordinator()
        self._refresh(coord)
        self._refresh(coord, 5)
        assert coord.jobs == 1
        self._refresh(coord, 10, target_temp=69.0)  # changed by hand
        assert coord.jobs == 2
        self._refresh(coord, 41, target_temp=69.0)  # half an hour old
        assert coord.jobs == 3

    def test_the_setpoints_of_whoever_is_in_charge(self):
        """The plan holds 60 all evening; the thermostat, left alone, holds 66."""
        entries = [ScheduleEntry(_at(-60), _at(60 * 24), 60.0, "heat")]
        own, plan = _coordinator("thermostat", entries), _coordinator("plan", entries)
        self._refresh(own)
        self._refresh(plan)
        assert plan._next_start is None or plan._next_start.earliest > own._next_start.at
        assert own._next_start.basis == "thermostat"

    def test_a_failure_is_noted_and_the_cycle_goes_on(self):
        coord = _coordinator()
        self._refresh(coord)
        coord.strategic = None
        coord._forecast_basis = "plan"
        assert self._refresh(coord, 5) is None
        assert "next_start" in str(coord.__dict__)
