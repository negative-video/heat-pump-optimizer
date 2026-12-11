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
        _fill_hour(store, T0 - timedelta(days=850))
        store.update_meter({_ts(T0 - timedelta(days=850)): 1.0}, 0)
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


# ── History merged in from before the live record ────────────────────


def _day(start, heat=30.0, aux=None, outdoor=30.0, covered=1440.0, hours=24):
    """A twin ``DayInputs`` stand-in: one past day of hourly minutes."""
    from types import SimpleNamespace

    return SimpleNamespace(
        date=start.date().isoformat(),
        start_utc=start.isoformat(),
        hours=hours,
        outdoor=[outdoor] * hours,
        heat_min=[heat] * hours,
        cool_min=[0.0] * hours,
        aux_min=list(aux) if aux is not None else [0.0] * hours,
        covered_min=covered,
    )


def _settle(store, readings, read_from):
    store.update_meter(readings, read_from)
    store.update_meter(readings, read_from)


class TestMergeDays:
    def test_past_days_become_hours(self):
        store = PowerHourStore("UTC")
        past = T0 - timedelta(days=30, hours=5)  # a UTC midnight
        aux = [0.0] * 24
        aux[7] = 20.0
        assert store.merge_days([_day(past, aux=aux)], trusted=True) == 24
        readings = {_ts(past) + h * HOUR: 2.0 for h in range(24)}
        _settle(store, readings, _ts(past))
        rows = store.rows()
        assert len(rows) == 24
        assert rows[0].heat_h == 0.5 and rows[0].outdoor == 30.0 and rows[0].aux_h == 0.0
        assert abs(rows[7].aux_h - 20.0 / 60.0) < 1e-9
        assert all(r.aux_trusted for r in rows)

    def test_live_hours_are_never_overwritten(self):
        store = PowerHourStore("UTC")
        start = T0 - timedelta(hours=5)
        _fill_hour(store, start + timedelta(hours=3), strip=True)
        assert store.merge_days([_day(start)], trusted=True) == 23
        row = store.hours[_ts(start) + 3 * HOUR]
        assert row[0] == 1.0 and row[2] == 1.0  # the live hour, strips and all
        assert row[8] == 0.0  # and still not the thermostat's own count
        assert store.merge_days([_day(start)], trusted=True) == 0

    def test_recorder_days_are_checked_not_trusted(self):
        store = PowerHourStore("UTC")
        past = T0 - timedelta(days=5, hours=5)
        store.merge_days([_day(past)])
        _settle(store, {_ts(past) + h * HOUR: 2.0 for h in range(24)}, _ts(past))
        assert not any(r.aux_trusted for r in store.rows())

    def test_unwatched_days_leave_cold_heating_hours_unknown(self):
        store = PowerHourStore("UTC")
        past = T0 - timedelta(days=5, hours=5)
        store.merge_days([_day(past, heat=45.0)], strip_known=False)
        _settle(store, {_ts(past) + h * HOUR: 2.0 for h in range(24)}, _ts(past))
        assert all(r.aux_h is None for r in store.rows())

    def test_a_day_with_gaps_is_left_out(self):
        store = PowerHourStore("UTC")
        assert store.merge_days([_day(T0 - timedelta(days=5), covered=600.0)]) == 0
        assert store.merge_days([object()]) == 0
        assert not store.dirty

    def test_strips_alone_still_count_as_heating(self):
        store = PowerHourStore("UTC")
        past = T0 - timedelta(days=5, hours=5)
        store.merge_days([_day(past, heat=0.0, aux=[60.0] * 24)], trusted=True)
        assert store.hours[_ts(past)][0] == 1.0 and store.hours[_ts(past)][2] == 1.0

    def test_the_meter_is_read_back_to_the_merged_hours_once(self):
        store = PowerHourStore("UTC")
        _fill_hour(store, T0)
        store.update_meter({_ts(T0): 3.0}, _ts(T0))
        now = T0 + timedelta(hours=2)
        recent = _ts(T0) + 2 * HOUR - REREAD_DAYS * 24 * HOUR
        assert store.meter_read_from(now) == recent
        past = T0 - timedelta(days=200, hours=5)
        store.merge_days([_day(past)], trusted=True)
        assert store.meter_read_from(now) == _ts(past)
        # An empty answer leaves the request standing.
        store.update_meter({}, _ts(past))
        assert store.meter_read_from(now) == _ts(past)
        store.update_meter({_ts(past) + h * HOUR: 2.0 for h in range(24)}, _ts(past))
        assert store.meter_read_from(now) == recent

    def test_old_meter_hours_arrive_settled(self):
        """History published months ago is final on its first read."""
        store = PowerHourStore("UTC")
        _fill_hour(store, T0)
        past = T0 - timedelta(days=200, hours=5)
        store.merge_days([_day(past)], trusted=True)
        readings = {_ts(past) + h * HOUR: 2.0 for h in range(24)}
        readings[_ts(T0)] = 3.0
        store.update_meter(readings, _ts(past))
        assert len([r for r in store.rows() if r.day == past.date().isoformat()]) == 24

    def test_round_trip_keeps_trust_review_and_the_pending_read(self):
        store = PowerHourStore("UTC")
        past = T0 - timedelta(days=30, hours=5)
        store.merge_days([_day(past)], trusted=True)
        assert store.set_review({_ts(past): 0.4, 12345: 1.0}) is True  # an hour not on record is dropped
        assert store.set_review({_ts(past): 0.4}) is False
        back = PowerHourStore.from_dict(store.to_dict(), "UTC")
        assert back.hours == store.hours
        assert back.review == {_ts(past): 0.4}
        assert back.meter_read_from(T0) == _ts(past)

    def test_older_stored_data_loads(self):
        """Files written before trusted hours and the review existed."""
        store = PowerHourStore("UTC")
        _fill_hour(store, T0)
        data = store.to_dict()
        data["hours"] = [item[:-1] for item in data["hours"]]
        del data["review"], data["meter_from"]
        back = PowerHourStore.from_dict(data, "UTC")
        assert back.hours[_ts(T0)][8] == 0.0 and back.review == {}
