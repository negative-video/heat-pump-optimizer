"""The "Next change" sensor: the next entry that changes the target, in local time."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import patch

from custom_components.heatpump_optimizer import coordinator_helpers
from custom_components.heatpump_optimizer.coordinator_helpers import HelpersMixin
from custom_components.heatpump_optimizer.engine.data_types import ScheduleEntry

EST = timezone(timedelta(hours=-5))
NOW = datetime(2026, 12, 3, 19, 32, tzinfo=UTC)  # 2:32 PM in the house


def _plan(targets: list[float], start: datetime = datetime(2026, 12, 3, 19, 0, tzinfo=UTC)):
    entries = [
        ScheduleEntry(start + timedelta(hours=i), start + timedelta(hours=i + 1), t, "heat")
        for i, t in enumerate(targets)
    ]
    return SimpleNamespace(strategic=SimpleNamespace(schedule=SimpleNamespace(entries=entries)))


def _coord(targets):
    coord = HelpersMixin()
    coord.strategic = _plan(targets).strategic
    return coord


class TestNextEntry:
    def test_skips_hours_that_repeat_the_target(self):
        """Dec 3: 59 now and at 3 PM, 63 from 4 PM. The change is at 4 PM."""
        coord = _coord([59, 59, 63, 63])
        entry = coord._get_next_entry(NOW)
        assert entry.target_temp == 63
        assert entry.start_time == datetime(2026, 12, 3, 21, 0, tzinfo=UTC)

    def test_no_change_left(self):
        assert _coord([59, 59, 59])._get_next_entry(NOW) is None

    def test_mode_change_counts(self):
        coord = _coord([59, 59])
        coord.strategic.schedule.entries[1].mode = "cool"
        assert coord._get_next_entry(NOW).mode == "cool"

    def test_no_current_entry_takes_the_first_ahead(self):
        coord = _coord([59, 63])
        early = datetime(2026, 12, 3, 18, 0, tzinfo=UTC)
        assert coord._get_next_entry(early).target_temp == 59


class TestThermostatInCharge:
    """With control off the house follows the thermostat's program, not the plan."""

    def _coord(self, rows, basis="thermostat"):
        """``rows``: (minutes after NOW, heat, cool); the plan says 59 now and 63 at 4 PM."""
        coord = _coord([59, 59, 63, 63])
        coord._forecast_basis = basis
        starts = [NOW + timedelta(minutes=m) for m, _, _ in rows] + [NOW + timedelta(hours=24)]
        coord._own_schedule_entries = [
            ScheduleEntry(starts[i], starts[i + 1], heat, "heat", target_temp_low=heat, target_temp_high=cool)
            for i, (_, heat, cool) in enumerate(rows)
        ]
        return coord

    def test_the_thermostats_step_not_the_plans(self):
        entry = self._coord([(0, 65, 76), (435, 57, 76)])._get_next_entry(NOW)
        assert entry.target_temp == 57

    def test_named_by_the_quarter_hour(self):
        """2:32 PM plus 7 h 15 min is 9:47 PM; the program steps at 9:45."""
        entry = self._coord([(0, 65, 76), (435, 57, 76)])._get_next_entry(NOW)
        assert entry.start_time == datetime(2026, 12, 4, 2, 45, tzinfo=UTC)

    def test_a_step_just_taken_is_not_next(self):
        """At 9:46 PM the 9:45 step is done, though its entry starts at 9:47."""
        coord = self._coord([(0, 65, 76), (435, 57, 76), (915, 65, 76)])
        entry = coord._get_next_entry(NOW + timedelta(minutes=434))
        assert entry.target_temp == 65

    def test_the_cooling_setpoint_moving_alone(self):
        entry = self._coord([(0, 65, 76), (435, 65, 80)])._get_next_entry(NOW)
        assert (entry.target_temp, entry.mode) == (80, "cool")

    def test_a_program_that_never_moves(self):
        assert self._coord([(0, 65, 76)])._get_next_entry(NOW) is None

    def test_the_plan_when_the_optimizer_is_in_control(self):
        entry = self._coord([(0, 65, 76), (435, 57, 76)], basis="plan")._get_next_entry(NOW)
        assert entry.target_temp == 63


class TestTargetSetpoint:
    """Dec 29: control off, the plan at 64 from 2 PM and the thermostat still holding 63."""

    def _target(self, basis="thermostat", hvac_mode="heat_cool", plan_mode="heat", **setpoints):
        coord = _coord([64, 64])
        coord.strategic.mode = plan_mode
        coord._forecast_basis = basis
        fields = {"target_temp": None, "target_temp_low": None, "target_temp_high": None, **setpoints}
        thermostat = SimpleNamespace(hvac_mode=hvac_mode, **fields)
        return coord._target_setpoint(thermostat, coord._get_current_entry(NOW))

    def test_the_thermostats_own_with_control_off(self):
        assert self._target(target_temp_low=63, target_temp_high=75) == 63

    def test_the_plans_with_control_on(self):
        assert self._target(basis="plan", target_temp_low=63, target_temp_high=75) == 64

    def test_the_cooling_side_in_the_cooling_season(self):
        assert self._target(plan_mode="cool", target_temp_low=63, target_temp_high=75) == 75

    def test_a_single_setpoint(self):
        assert self._target(hvac_mode="heat", target_temp=66) == 66
        assert self._target(hvac_mode="cool", target_temp=76, plan_mode="cool") == 76

    def test_nothing_held(self):
        assert self._target(hvac_mode="off") is None
        coord = _coord([64])
        coord._forecast_basis = "thermostat"
        assert coord._target_setpoint(None, None) is None

    def test_the_plans_phase_is_not_the_houses(self):
        coord = _coord([64])
        coord._phase = "pre-heating"
        coord._forecast_basis = "thermostat"
        assert coord._published_phase() == "maintaining"
        coord._forecast_basis = "plan"
        assert coord._published_phase() == "pre-heating"
        coord._phase, coord._forecast_basis = "safe_mode", "thermostat"
        assert coord._published_phase() == "safe_mode"


class TestDescribe:
    def _describe(self, entry, now=NOW):
        with patch.object(coordinator_helpers.dt_util, "as_local", lambda d: d.astimezone(EST)), patch.object(
            coordinator_helpers, "datetime", SimpleNamespace(now=lambda tz=None: now)
        ):
            return HelpersMixin()._describe_next_action(entry)

    def test_local_time(self):
        """21:00 UTC is 4 PM in the house; it once read 9:00 PM."""
        start = datetime(2026, 12, 3, 21, 0, tzinfo=UTC)
        entry = ScheduleEntry(start, start + timedelta(hours=1), 63, "heat")
        assert self._describe(entry) == "Target 63°F at 4:00 PM"

    def test_another_day_names_it(self):
        start = datetime(2026, 12, 4, 11, 0, tzinfo=UTC)  # 6 AM Friday
        entry = ScheduleEntry(start, start + timedelta(hours=1), 63, "heat")
        assert self._describe(entry) == "Target 63°F at Fri 6:00 AM"

    def test_nothing_ahead(self):
        assert HelpersMixin()._describe_next_action(None) == "No upcoming actions"
