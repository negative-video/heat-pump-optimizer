"""The hourly record behind the power fit: runtime per cycle, a meter that arrives when it likes."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from custom_components.heatpump_optimizer.learning.power_store import HOUR, REREAD_DAYS, PowerHourStore

T0 = datetime(2026, 1, 12, 5, 0, tzinfo=UTC)  # midnight in New York


def _fill_hour(store, start, action="heating", strip=False, outdoor=30.0, side=None, cycles=12):
    for i in range(cycles):
        store.record_cycle(start + timedelta(minutes=5 * i + 4), 5.0, action, strip, outdoor, side)


def _ts(dt):
    return int(dt.timestamp())


class TestRuntime:
    def test_an_hour_of_cycles(self):
        store = PowerHourStore("America/New_York")
        _fill_hour(store, T0, strip=True, side=["dryer"])
        store.update_meter({_ts(T0): 12.5}, _ts(T0))
        store.update_meter({_ts(T0): 12.5}, _ts(T0))  # an unchanged re-read settles the day
        (row,) = store.rows()
        assert (row.day, row.hod) == ("2026-01-12", 0)
        assert row.heat_h == 1.0 and row.aux_h == 1.0 and row.cool_h == 0.0
        assert row.kwh == 12.5 and row.outdoor == 30.0
        assert row.side == {"dryer": 1.0}

    def test_half_covered_hour_is_left_out(self):
        """A restart mid-hour leaves runtime that hour cannot be trusted to hold."""
        store = PowerHourStore("UTC")
        _fill_hour(store, T0, cycles=6)
        store.update_meter({_ts(T0): 3.0}, _ts(T0))
        store.update_meter({_ts(T0): 3.0}, _ts(T0))
        assert store.rows() == []

    def test_cooling_and_idle(self):
        store = PowerHourStore("UTC")
        _fill_hour(store, T0, action="cooling", outdoor=88.0)
        _fill_hour(store, T0 + timedelta(hours=1), action="idle")
        readings = {_ts(T0): 4.0, _ts(T0) + HOUR: 1.0}
        store.update_meter(readings, _ts(T0))
        store.update_meter(readings, _ts(T0))
        cool, idle = store.rows()
        assert cool.cool_h == 1.0 and cool.heat_h == 0.0
        assert idle.cool_h == 0.0 and idle.heat_h == 0.0


class TestMeter:
    def test_fresh_reading_waits_for_one_unchanged_reread(self):
        store = PowerHourStore("UTC")
        _fill_hour(store, T0)
        assert store.update_meter({_ts(T0): 5.0}, _ts(T0)) is True
        assert store.rows() == []  # published a moment ago: may still move
        assert store.update_meter({_ts(T0): 5.0}, _ts(T0)) is False
        assert len(store.rows()) == 1

    def test_revision_unsettles_the_day(self):
        store = PowerHourStore("UTC")
        _fill_hour(store, T0)
        store.update_meter({_ts(T0): 2.9}, _ts(T0))
        store.update_meter({_ts(T0): 2.9}, _ts(T0))
        assert store.update_meter({_ts(T0): 4.4}, _ts(T0)) is True  # the utility revised it
        assert store.rows() == []
        store.update_meter({_ts(T0): 4.4}, _ts(T0))
        assert store.rows()[0].kwh == 4.4

    def test_withdrawn_hour_is_dropped(self):
        store = PowerHourStore("UTC")
        _fill_hour(store, T0)
        store.update_meter({_ts(T0): 5.0}, _ts(T0))
        assert store.update_meter({}, _ts(T0)) is True
        assert store.meter == {}

    def test_old_days_are_final_and_not_touched_by_a_trailing_read(self):
        store = PowerHourStore("UTC")
        old = T0 - timedelta(days=REREAD_DAYS + 3)
        _fill_hour(store, old)
        _fill_hour(store, T0)
        store.update_meter({_ts(old): 6.0, _ts(T0): 5.0}, _ts(old))
        # The next read only covers the trailing days; the old hour stays, and is usable.
        store.update_meter({_ts(T0): 5.0}, _ts(T0) - HOUR)
        assert [r.kwh for r in store.rows()] == [6.0, 5.0]

    def test_first_read_reaches_back_to_the_first_runtime_hour(self):
        store = PowerHourStore("UTC")
        first = T0 - timedelta(days=40)
        _fill_hour(store, first)
        now = T0 + timedelta(hours=3)
        assert store.meter_read_from(now) == _ts(first)
        store.update_meter({_ts(first): 1.0}, _ts(first))
        assert store.meter_read_from(now) == _ts(now) - REREAD_DAYS * 24 * HOUR

    def test_lag_for_display(self):
        store = PowerHourStore("UTC")
        assert store.meter_lag_hours(T0) is None
        store.update_meter({_ts(T0): 1.0}, _ts(T0))
        assert store.meter_lag_hours(T0 + timedelta(hours=8)) == 7.0  # the hour ended 7 h ago


class TestDirtyAndPersistence:
    def test_dirty_until_fitted(self):
        store = PowerHourStore("UTC")
        assert not store.dirty
        _fill_hour(store, T0)
        assert store.dirty
        store.mark_fitted()
        assert not store.dirty
        store.update_meter({_ts(T0): 5.0}, _ts(T0))
        assert store.dirty
        store.mark_fitted()
        store.update_meter({_ts(T0): 5.0}, _ts(T0))
        assert store.dirty  # unchanged on a re-read: the day has just become usable
        store.mark_fitted()
        store.update_meter({_ts(T0): 5.0}, _ts(T0))
        assert not store.dirty  # nothing new at all

    def test_round_trip(self):
        store = PowerHourStore("America/New_York")
        _fill_hour(store, T0, strip=True, side=["mini_split"])
        store.update_meter({_ts(T0): 12.5}, _ts(T0))
        store.update_meter({_ts(T0): 12.5}, _ts(T0))
        again = PowerHourStore.from_dict(store.to_dict(), "America/New_York")
        assert [r.__dict__ for r in again.rows()] == [r.__dict__ for r in store.rows()]
        assert again.dirty  # refit once after a restart

    def test_from_junk(self):
        assert PowerHourStore.from_dict(None, "UTC").rows() == []
        assert PowerHourStore.from_dict({"hours": [[1, 2]], "meter": [["x"]], "settled": 3}, "UTC").rows() == []

    def test_old_hours_are_pruned(self):
        store = PowerHourStore("UTC")
        _fill_hour(store, T0 - timedelta(days=450))
        store.update_meter({_ts(T0 - timedelta(days=450)): 1.0}, 0)
        _fill_hour(store, T0)
        assert min(store.hours) == _ts(T0)
        assert store.meter == {}


class TestBlindHours:
    def _store(self, outdoor, strip_known, action="heating"):
        store = PowerHourStore("UTC")
        for i in range(12):
            store.record_cycle(T0 + timedelta(minutes=5 * i + 4), 5.0, action, False, outdoor, None, strip_known)
        store.update_meter({_ts(T0): 5.0}, _ts(T0))
        store.update_meter({_ts(T0): 5.0}, _ts(T0))
        return store

    def test_cold_heating_hour_with_no_signal_might_hide_strips(self):
        assert self._store(30.0, strip_known=False).rows()[0].aux_h is None

    def test_mild_or_watched_or_idle_hours_hide_nothing(self):
        assert self._store(55.0, strip_known=False).rows()[0].aux_h == 0.0
        assert self._store(30.0, strip_known=True).rows()[0].aux_h == 0.0
        assert self._store(30.0, strip_known=False, action="idle").rows()[0].aux_h == 0.0

    def test_blind_hours_survive_a_restart_and_old_files_load(self):
        store = self._store(30.0, strip_known=False)
        data = store.to_dict()
        assert PowerHourStore.from_dict(data, "UTC").rows()[0].aux_h is None
        data["hours"] = [row[:8] for row in data["hours"]]  # written before blind hours were kept
        assert PowerHourStore.from_dict(data, "UTC").rows()[0].aux_h == 0.0
