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
