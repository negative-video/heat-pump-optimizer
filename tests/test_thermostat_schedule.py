"""The forecast follows the thermostat's own schedule when the optimizer is not in control.

In monitor-only mode the house does what the thermostat's program says, not
what the optimizer's plan says. Forecasting the plan ran 2.4 F cold a day
ahead on a house whose thermostat recovers at 6:30 while the plan would
recover at 9:00.
"""

from __future__ import annotations

import pathlib
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

from custom_components.heatpump_optimizer.coordinator_twin import TwinMixin
from custom_components.heatpump_optimizer.engine.data_types import ForecastPoint, ScheduleEntry
from custom_components.heatpump_optimizer.engine.performance_model import PerformanceModel
from custom_components.heatpump_optimizer.engine.thermal_simulator import ThermalSimulator
from custom_components.heatpump_optimizer.engine.thermostat_schedule import (
    expected_entries,
    expected_rows,
    typical_schedule,
)
from custom_components.heatpump_optimizer.engine.twin import DayInputs
from custom_components.heatpump_optimizer.learning.twin_ledger import TwinLedger

ROOT = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "heatpump_optimizer"

# Setback to 59 overnight, back to 64 at 06:30, down again at 22:00.
WEEKDAY = [[0, "heat", 59.0, None], [390, "heat", 64.0, None], [1320, "heat", 59.0, None]]
# Weekends recover later, at 08:00.
WEEKEND = [[0, "heat", 59.0, None], [480, "heat", 64.0, None], [1320, "heat", 59.0, None]]


def _day(day: str, setpoints: list[list], controlled: float = 0.0) -> DayInputs:
    d = date.fromisoformat(day)
    hours = 24
    return DayInputs(
        date=day,
        start_utc=datetime(d.year, d.month, d.day, tzinfo=UTC).isoformat(),
        hours=hours,
        outdoor=[40.0] * hours,
        cloud=[None] * hours,
        sun_up=[None] * hours,
        indoor_start=62.0,
        indoor=[62.0] * hours,
        setpoints=setpoints,
        plan=[],
        heat_min=[0.0] * hours,
        cool_min=[0.0] * hours,
        aux_min=[0.0] * hours,
        aux_runs=[],
        controlled=controlled,
        covered_min=hours * 60.0,
        source="live",
    )


def _history(first: str = "2026-11-16", days: int = 10) -> list[DayInputs]:
    """Ten days from a Monday: weekdays on one schedule, the weekend on another."""
    d0 = date.fromisoformat(first)
    out = []
    for i in range(days):
        d = d0 + timedelta(days=i)
        out.append(_day(d.isoformat(), WEEKEND if d.weekday() >= 5 else WEEKDAY))
    return out


def _target_at(entries: list[ScheduleEntry], when: datetime) -> float:
    return next(e.target_temp for e in entries if e.start_time <= when < e.end_time)


class TestTypicalSchedule:
    def test_needs_two_days(self):
        days = _history(days=1)
        assert typical_schedule(days, "2026-11-17", UTC) is None
        assert typical_schedule(_history(days=2), "2026-11-18", UTC) is not None

    def test_two_weekdays_are_enough_and_cover_the_weekend_too(self):
        typical = typical_schedule(_history(days=2), "2026-11-18", UTC)
        # Slot 28 is 07:00: recovered on the weekday schedule.
        assert typical["weekday"][28] == ["heat", 64.0, None]
        assert typical["weekend"][28] == ["heat", 64.0, None]

    def test_weekend_gets_its_own_schedule_once_there_are_two_weekend_days(self):
        typical = typical_schedule(_history(), "2026-11-26", UTC)
        assert typical["weekday"][28] == ["heat", 64.0, None]
        assert typical["weekend"][28] == ["heat", 59.0, None]  # weekends recover at 08:00
        assert typical["weekend"][33] == ["heat", 64.0, None]

    def test_days_the_optimizer_controlled_are_left_out(self):
        days = [_day(d.date, [[0, "heat", 70.0, None]], controlled=1.0) for d in _history(days=5)]
        assert typical_schedule(days, "2026-11-21", UTC) is None

    def test_today_is_not_its_own_history(self):
        days = _history(days=2)
        assert typical_schedule(days, "2026-11-17", UTC) is None


# Fridays set back half an hour early, as on the owner's thermostat.
FRIDAY = [[0, "heat", 59.0, None], [390, "heat", 64.0, None], [1290, "heat", 59.0, None]]


class TestADayWithItsOwnTimes:
    def _weeks(self, days: int = 26) -> list[DayInputs]:
        """From Monday Nov 30 to Christmas Day."""
        out = _history("2026-11-30", days)
        return [_day(d.date, FRIDAY) if date.fromisoformat(d.date).weekday() == 4 else d for d in out]

    def _friday_evening(self, history: list[DayInputs]) -> list[tuple[str, float]]:
        """The steps expected from noon on Friday, January 1."""
        start = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
        entries = expected_entries(history, start, start + timedelta(hours=12), UTC, ("heat", 64.0, None))
        return [(e.start_time.strftime("%H:%M"), e.target_temp) for e in entries[1:]]

    def test_an_early_friday_is_expected_on_friday(self):
        assert self._friday_evening(self._weeks()) == [("21:30", 59.0)]

    def test_other_days_keep_the_usual_time(self):
        typical = typical_schedule(self._weeks(), "2026-12-26", UTC)
        assert set(typical["own"]) == {4}
        # Thursday evening into Friday: 22:00, though the next day is a Friday.
        rows = expected_rows(typical, datetime(2026, 12, 24, 12, 0, tzinfo=UTC), 36 * 60, UTC, ("heat", 64.0, None))
        steps = [(r[0] // 60 + 12, r[0] % 60, r[2]) for r in rows[1:]]
        assert steps == [(22, 0, 59.0), (30, 30, 64.0), (45, 30, 59.0)]

    def test_one_odd_friday_is_not_a_habit(self):
        history = [_day(d.date, WEEKDAY) if d.date == "2026-12-18" else d for d in self._weeks()]
        assert self._friday_evening(history) == [("22:00", 59.0)]

    def test_two_fridays_away_are_not_a_habit(self):
        """Two alike by chance do not make a new step: only a usual one may move."""
        away = [*FRIDAY[:2], [600, "heat", 58.0, None], [1020, "heat", 64.0, None], FRIDAY[2]]
        history = [_day(d.date, away) if d.date in ("2026-12-18", "2026-12-25") else d for d in self._weeks()]
        friday = typical_schedule(history, "2027-01-01", UTC)["own"][4]
        assert {slot[1] for slot in friday} == {59.0, 64.0}
        assert friday[86] == ["heat", 59.0, None]  # 21:30, still early

    def test_a_changed_setting_is_followed_after_two_weeks(self):
        history = [_day(d.date, WEEKDAY) if d.date in ("2026-12-04", "2026-12-11") else d for d in self._weeks()]
        assert self._friday_evening(history) == [("21:30", 59.0)]


class TestExpectedRows:
    def _typical(self):
        return typical_schedule(_history(), "2026-11-26", UTC)

    def test_follows_the_usual_recovery_time(self):
        # Thursday 03:00, setback in force: the schedule recovers at 06:30.
        start = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)
        rows = expected_rows(self._typical(), start, 24 * 60, UTC, ("heat", 59.0, None))
        assert rows[0] == [0, "heat", 59.0, None]
        assert rows[1] == [210, "heat", 64.0, None]  # 06:30
        assert rows[2][0] == 19 * 60 and rows[2][2] == 59.0  # 22:00

    def test_a_manual_change_is_held_until_the_next_scheduled_period(self):
        # Someone set 68 at 10:00. The schedule next changes at 22:00.
        start = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)
        rows = expected_rows(self._typical(), start, 24 * 60, UTC, ("heat", 68.0, None))
        assert rows[0] == [0, "heat", 68.0, None]
        assert rows[1] == [12 * 60, "heat", 59.0, None]
        assert rows[2][2] == 64.0

    def test_weekend_days_use_the_weekend_schedule(self):
        # Friday 23:00 into Saturday: recovery at 08:00, not 06:30.
        start = datetime(2026, 11, 27, 23, 0, tzinfo=UTC)
        rows = expected_rows(self._typical(), start, 12 * 60, UTC, ("heat", 59.0, None))
        assert rows[1] == [9 * 60, "heat", 64.0, None]

    def test_thermostat_off_stays_off(self):
        start = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)
        assert expected_rows(self._typical(), start, 24 * 60, UTC, ("off", None, None)) == [[0, "off", None, None]]

    def test_mode_now_wins_over_the_mode_in_the_history(self):
        # History is all heat. In heat_cool the cool setpoint has no history
        # to follow, so it is held; the heat setpoint follows the schedule.
        start = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)
        rows = expected_rows(self._typical(), start, 6 * 60, UTC, ("heat_cool", 59.0, 76.0))
        assert rows[0] == [0, "heat_cool", 59.0, 76.0]
        assert rows[1] == [210, "heat_cool", 64.0, 76.0]

    def test_small_wobble_in_the_typical_setpoint_does_not_end_a_hold(self):
        typical = self._typical()
        typical["weekday"][41] = ["heat", 64.2, None]  # 10:15
        start = datetime(2026, 11, 26, 10, 0, tzinfo=UTC)
        rows = expected_rows(typical, start, 6 * 60, UTC, ("heat", 68.0, None))
        assert rows == [[0, "heat", 68.0, None]]


class TestExpectedEntries:
    def test_entries_cover_the_window(self):
        start = datetime(2026, 11, 26, 3, 5, tzinfo=UTC)
        end = start + timedelta(hours=30)
        entries = expected_entries(_history(), start, end, UTC, ("heat", 59.0, None))
        assert entries[0].start_time == start
        assert entries[-1].end_time == end
        assert all(a.end_time == b.start_time for a, b in zip(entries, entries[1:], strict=False))
        assert _target_at(entries, datetime(2026, 11, 26, 6, 0, tzinfo=UTC)) == 59.0
        assert _target_at(entries, datetime(2026, 11, 26, 7, 0, tzinfo=UTC)) == 64.0
        assert {e.reason for e in entries} == {"thermostat schedule"}

    def test_without_history_the_current_setpoint_is_held(self):
        start = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)
        end = start + timedelta(hours=24)
        entries = expected_entries([], start, end, UTC, ("heat", 62.0, None))
        assert [(e.start_time, e.end_time, e.mode, e.target_temp) for e in entries] == [(start, end, "heat", 62.0)]

    def test_without_history_an_off_thermostat_stays_off(self):
        start = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)
        entries = expected_entries([], start, start + timedelta(hours=24), UTC, ("off", None, None))
        assert [e.mode for e in entries] == ["off"]

    def test_nothing_for_a_window_too_short_to_simulate(self):
        start = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)
        assert expected_entries(_history(), start, start + timedelta(minutes=2), UTC, ("heat", 59.0, None)) is None


class _Coordinator(TwinMixin):
    def __init__(self, days: list[DayInputs]):
        self.twin_ledger = TwinLedger("UTC", 40.0, -80.0)
        for day in days:
            self.twin_ledger.inputs[day.date] = day


def _thermostat(**over):
    state = {
        "indoor_temp": 60.0,
        "hvac_mode": "heat",
        "target_temp": 59.0,
        "target_temp_low": None,
        "target_temp_high": None,
        "hvac_action": "idle",
    }
    state.update(over)
    return SimpleNamespace(**state)


def _weather(start: datetime, hours: int = 30, outdoor: float = 35.0) -> list[ForecastPoint]:
    return [
        ForecastPoint(time=start + timedelta(hours=h), outdoor_temp=outdoor, cloud_cover=None, sun_elevation=-10.0)
        for h in range(hours + 1)
    ]


class TestForecastSimulation:
    NOW = datetime(2026, 11, 26, 3, 0, tzinfo=UTC)
    END = NOW + timedelta(hours=24)

    def _simulate(self, days=None, **thermostat):
        coordinator = _Coordinator(_history() if days is None else days)
        return coordinator._thermostat_schedule_simulation(
            self.NOW, self.END, _thermostat(**thermostat), _weather(self.NOW), PerformanceModel.from_defaults()
        )

    def test_keeps_the_setpoints_it_followed_for_the_panel(self):
        coordinator = _Coordinator(_history())
        simulation = coordinator._thermostat_schedule_simulation(
            self.NOW, self.END, _thermostat(), _weather(self.NOW), PerformanceModel.from_defaults()
        )
        assert simulation
        kept = coordinator._own_schedule_entries
        assert kept and kept[0].start_time <= self.NOW + timedelta(hours=1)
        assert all(e.target_temp is not None for e in kept)

    def test_forgets_them_when_there_is_nothing_to_follow(self):
        coordinator = _Coordinator(_history())
        coordinator._own_schedule_entries = ["stale"]
        assert coordinator._thermostat_schedule_simulation(self.NOW, self.NOW, _thermostat(), _weather(self.NOW), PerformanceModel.from_defaults()) is None
        assert coordinator._own_schedule_entries is None

    def _temp_at(self, simulation, hour: int) -> float:
        when = self.NOW.replace(hour=hour)
        return min(simulation, key=lambda p: abs((p.time - when).total_seconds())).indoor_temp

    def test_recovers_when_the_thermostat_does(self):
        simulation = self._simulate()
        assert simulation[0].time == self.NOW
        assert self._temp_at(simulation, 6) < 61.0  # still set back at 06:00
        assert self._temp_at(simulation, 9) > 62.4  # recovered well before 09:00, and cycling at 63

    def test_against_a_plan_that_recovers_later(self):
        # The plan this replaced: hold 59 until 09:00. At 08:00 the two
        # forecasts are degrees apart, and the house follows the thermostat.
        plan = [
            ScheduleEntry(start_time=self.NOW, end_time=self.NOW.replace(hour=9), target_temp=59.0, mode="heat"),
            ScheduleEntry(start_time=self.NOW.replace(hour=9), end_time=self.END, target_temp=64.0, mode="heat"),
        ]
        planned = ThermalSimulator(PerformanceModel.from_defaults()).simulate(60.0, _weather(self.NOW), plan)
        own = self._simulate()
        assert self._temp_at(own, 8) - self._temp_at(planned, 8) > 2.0

    def test_without_history_the_house_is_held_at_the_current_setpoint(self):
        # Not a passive drift toward 35 F outdoors: the thermostat is heating.
        simulation = self._simulate(days=[])
        assert min(p.indoor_temp for p in simulation) > 58.0
        assert any(p.hvac_running for p in simulation)

    def test_nothing_without_an_indoor_reading(self):
        assert self._simulate(indoor_temp=None) is None

    def test_a_running_compressor_keeps_running(self):
        # 59.2 F with the target at 59: inside the differential. A resting
        # thermostat would wait; one that is already heating finishes the cycle.
        idle = self._simulate(indoor_temp=59.2, hvac_action="idle")
        heating = self._simulate(indoor_temp=59.2, hvac_action="heating")
        assert not idle[0].hvac_running
        assert heating[0].hvac_running


class TestNightIsNotSunny:
    """A forecast without sun elevation reads a clear night as a sunny day."""

    def _model(self):
        model = PerformanceModel.from_defaults()
        model._solar_resist_trendlines = {
            "sunny": {"slope": 0.0145, "intercept": -0.70, "temp_range": [30.0, 70.0]},
            "night": {"slope": 0.0203, "intercept": -1.23, "temp_range": [30.0, 70.0]},
        }
        return model

    def _night(self, sun_elevation):
        start = datetime(2026, 11, 30, 3, 0, tzinfo=UTC)
        weather = [
            ForecastPoint(time=start + timedelta(hours=h), outdoor_temp=50.0, cloud_cover=0.1, sun_elevation=sun_elevation)
            for h in range(9)
        ]
        schedule = [ScheduleEntry(start_time=start, end_time=start + timedelta(hours=8), target_temp=55.0, mode="heat")]
        return ThermalSimulator(self._model()).simulate(64.0, weather, schedule)

    def test_with_sun_elevation_the_house_cools_overnight(self):
        with_sun = self._night(-30.0)
        without = self._night(None)
        assert with_sun[-1].indoor_temp < without[-1].indoor_temp - 0.5


class TestSimulatorStartsMidCycle:
    def test_initial_mode_seeds_the_hysteresis(self):
        start = datetime(2026, 1, 1, tzinfo=UTC)
        schedule = [ScheduleEntry(start_time=start, end_time=start + timedelta(hours=2), target_temp=65.0, mode="heat")]
        simulator = ThermalSimulator(PerformanceModel.from_defaults())
        resting = simulator.simulate(65.2, _weather(start, 3), schedule)
        running = simulator.simulate(65.2, _weather(start, 3), schedule, initial_hvac_on=True, initial_mode="heat")
        assert not resting[0].hvac_running
        assert running[0].hvac_running


class TestWiring:
    """Source checks: the coordinator needs Home Assistant to run."""

    def test_coordinator_forecasts_the_thermostat_when_not_in_control(self):
        source = (ROOT / "coordinator.py").read_text()
        assert "not self._optimizer_would_control" in source
        assert "self._thermostat_schedule_simulation(" in source
        assert 'self._forecast_basis = "thermostat"' in source

    def test_controlling_still_needs_an_active_plan(self):
        source = (ROOT / "coordinator.py").read_text()
        assert "return bool(self._active and self._optimizer_would_control)" in source

    def test_forecast_basis_is_published(self):
        assert '"forecast_basis"' in (ROOT / "coordinator_data_builder.py").read_text()
        assert '"forecast_basis"' in (ROOT / "coordinator_dashboard.py").read_text()
        assert 'attrs["forecast_basis"]' in (ROOT / "sensor.py").read_text()

    def test_every_plan_gets_sun_elevation(self):
        # The plan run fetches its own forecast when it is not handed one.
        source = (ROOT / "coordinator.py").read_text()
        run = source[source.index("async def _run_strategic_optimization(") :]
        run = run[: run.index("self.strategic.optimize,")]
        assert "populate_sun_elevation(" in run

    def test_saved_options_reload_the_entry(self):
        source = (ROOT / "__init__.py").read_text()
        assert "entry.add_update_listener(_async_options_updated)" in source
        assert "await hass.config_entries.async_reload(entry.entry_id)" in source
