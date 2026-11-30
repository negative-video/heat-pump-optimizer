"""H + b: the house temperature the models learn from, and the thermostat's offset from it."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

import pytest

from conftest import CC, load_module

mod = load_module(
    "custom_components.heatpump_optimizer.engine.indoor_signal",
    os.path.join(CC, "engine", "indoor_signal.py"),
)
IndoorSignal = mod.IndoorSignal
HouseTemperature = mod.HouseTemperature
FanState = mod.FanState
OffsetProfile = mod.OffsetProfile
ReadingScreen = mod.ReadingScreen
FAN_SETTLE_MINUTES = mod.FAN_SETTLE_MINUTES

T0 = datetime(2026, 11, 29, 21, 0, tzinfo=UTC)


def _at(minutes):
    return T0 + timedelta(minutes=minutes)


OUTLIER_F = mod.OUTLIER_F
REJOIN_CYCLES = mod.REJOIN_CYCLES

HOUSE = {"thermostat": 64.5, "sitting": 62.5, "kitchen": 63.0}


class TestReadingScreen:
    def test_normal_rooms_all_count(self):
        kept, moved = ReadingScreen().screen({"thermostat": 64.5, "bedroom": 67.0, "sitting": 62.0, "kitchen": 63.0})
        assert len(kept) == 4
        assert moved is False

    def test_sensor_far_from_the_rest_is_left_out(self):
        screen = ReadingScreen()
        kept, _ = screen.screen({**HOUSE, "kitchen": 45.0})
        assert set(kept) == {"thermostat", "sitting"}

    def test_two_readings_cannot_be_judged(self):
        kept, moved = ReadingScreen().screen({"thermostat": 64.0, "kitchen": 40.0})
        assert len(kept) == 2
        assert moved is False

    def test_returning_sensor_waits_an_hour(self):
        screen = ReadingScreen()
        screen.screen({**HOUSE, "kitchen": 45.0})
        for _ in range(REJOIN_CYCLES - 1):
            kept, _ = screen.screen(HOUSE)
            assert "kitchen" not in kept
        kept, _ = screen.screen(HOUSE)
        assert "kitchen" in kept

    def test_sensor_jumping_alone_is_flagged(self):
        screen = ReadingScreen()
        screen.screen(HOUSE)
        _, moved = screen.screen({**HOUSE, "kitchen": 61.2})  # 1.8 F in one cycle, others still
        assert moved is True

    def test_whole_house_moving_together_is_not_flagged(self):
        screen = ReadingScreen()
        screen.screen(HOUSE)
        _, moved = screen.screen({k: v + 1.5 for k, v in HOUSE.items()})
        assert moved is False

    def test_never_discards_everything(self):
        kept, _ = ReadingScreen().screen({"a": 40.0, "b": 60.0, "c": 80.0})
        assert kept

    def test_fridge_evening_never_reaches_the_average(self):
        """The event that prompted this: one of three sensors fell to 29 F over an evening."""
        screen = ReadingScreen()
        screen.screen(HOUSE)
        kitchen, clean = 63.0, True
        for step in range(60):
            kitchen = max(29.0, kitchen - 1.5) if step < 30 else min(63.0, kitchen + 0.6)
            kept, moved = screen.screen({**HOUSE, "kitchen": kitchen})
            if "kitchen" in kept and not moved and abs(kitchen - 63.0) > 0.01:
                # The only readings that may slip through are within the outlier band and slow.
                clean = clean and abs(kitchen - 63.5) <= OUTLIER_F
        assert clean


ROOMS = {"bedroom": 66.0, "sitting": 62.0, "kitchen": 64.0}


class TestHouseTemperature:
    def test_plain_mean_when_every_sensor_answers(self):
        house = HouseTemperature()
        value, moved, used = house.update(ROOMS)
        assert value == pytest.approx(64.0)
        assert used == ("bedroom", "kitchen", "sitting")
        value, _, _ = house.update(ROOMS)
        assert value == pytest.approx(64.0)

    def test_a_sensor_dropping_out_does_not_move_the_house(self):
        house = HouseTemperature()
        house.update(ROOMS)
        without_bedroom = {k: v for k, v in ROOMS.items() if k != "bedroom"}
        value, _, used = house.update(without_bedroom)
        assert "bedroom" not in used
        assert value == pytest.approx(64.0)  # a plain mean would read 63.0

    def test_a_new_sensor_joins_without_a_step(self):
        house = HouseTemperature()
        house.update(ROOMS)
        value, _, _ = house.update({**ROOMS, "attic_room": 70.0})
        assert value == pytest.approx(64.0)
        assert house.bias["attic_room"] == pytest.approx(6.0)

    def test_a_peek_remembers_nothing(self):
        house = HouseTemperature()
        house.update(ROOMS, learn=False)
        assert house.bias == {}

    def test_no_readings_no_house(self):
        assert HouseTemperature().update({}) == (None, False, ())


class TestFanState:
    def test_fan_then_settle(self):
        fan = FanState()
        fan.track("fan", _at(0))
        assert fan.active
        fan.track("idle", _at(FAN_SETTLE_MINUTES - 5))
        assert fan.active
        fan.track("idle", _at(FAN_SETTLE_MINUTES + 5))
        assert not fan.active

    def test_heating_ends_it_at_once(self):
        fan = FanState()
        fan.track("fan", _at(0))
        fan.track("heating", _at(5))
        assert not fan.active


class TestOffsetProfile:
    def test_empty_profile_is_zero(self):
        assert OffsetProfile().at(T0) == 0.0

    def test_each_hour_keeps_its_own_offset(self):
        profile = OffsetProfile()
        for day in range(3):
            base = T0.replace(hour=0) + timedelta(days=day)
            for minute in range(0, 24 * 60, 5):
                when = base + timedelta(minutes=minute)
                profile.record(2.0 if when.hour < 6 else 0.5, when)
        assert profile.at(T0.replace(hour=3, minute=30)) == pytest.approx(2.0)
        assert profile.at(T0.replace(hour=12, minute=30)) == pytest.approx(0.5)
        # Half way between the 05:30 and 06:30 centres: half way between offsets.
        assert profile.at(T0.replace(hour=6, minute=0)) == pytest.approx(1.25)

    def test_an_hour_with_no_samples_uses_the_mean(self):
        profile = OffsetProfile()
        profile.record(1.0, T0.replace(hour=10, minute=30))
        assert profile.at(T0.replace(hour=20, minute=30)) == pytest.approx(1.0)

    def test_local_hours(self):
        from zoneinfo import ZoneInfo

        profile = OffsetProfile(ZoneInfo("America/New_York"))
        profile.record(3.0, datetime(2026, 11, 29, 8, 30, tzinfo=UTC))  # 03:30 local
        assert profile.slots[3] == pytest.approx(3.0)

    def test_round_trip(self):
        profile = OffsetProfile()
        profile.record(1.5, T0)
        again = OffsetProfile.from_dict(profile.to_dict())
        assert again.slots == profile.slots
        assert again.counts == profile.counts


class TestStep:
    def test_without_room_sensors_the_thermostat_is_the_house(self):
        signal = IndoorSignal()
        step = signal.step({}, 64.0, "idle", T0)
        assert step.house == 64.0
        assert step.includes_rooms is False
        assert step.offset is None
        assert signal.model_temperature(step, T0) == 64.0

    def test_with_rooms_the_offset_is_sampled(self):
        signal = IndoorSignal()
        step = signal.step(ROOMS, 65.0, "idle", T0)
        assert step.house == pytest.approx(64.0)
        assert step.offset == pytest.approx(1.0)
        assert signal.model_temperature(step, T0) == pytest.approx(65.0)

    def test_fan_sets_the_thermostat_sensor_aside_and_takes_no_offset(self):
        signal = IndoorSignal()
        rooms = {**ROOMS, "sensor.stat": 64.0}
        signal.step(rooms, 64.5, "idle", _at(0), thermostat_sensors={"sensor.stat"})
        # The fan drags the thermostat-mounted sensor toward the rooms.
        step = signal.step({**rooms, "sensor.stat": 62.0}, 63.0, "fan", _at(5), thermostat_sensors={"sensor.stat"})
        assert "sensor.stat" not in step.composition
        assert step.house == pytest.approx(64.0)
        assert step.offset is None

    def test_fan_without_rooms_is_not_learned_from(self):
        signal = IndoorSignal()
        signal.step({}, 64.0, "idle", _at(0))
        assert signal.step({}, 63.0, "fan", _at(5)).skip_learning is True

    def test_composition_change_is_flagged(self):
        signal = IndoorSignal()
        signal.step(ROOMS, 64.0, "idle", _at(0))
        assert signal.step(ROOMS, 64.0, "idle", _at(5)).skip_learning is False
        fewer = {k: v for k, v in ROOMS.items() if k != "kitchen"}
        assert signal.step(fewer, 64.0, "idle", _at(10)).skip_learning is True

    def test_a_peek_changes_nothing(self):
        signal = IndoorSignal()
        signal.step(ROOMS, 65.0, "idle", T0, learn=False)
        assert signal.profile.empty
        assert signal.last is None


class TestBlendingIsNotLearnedAsWeather:
    """The review's finding: an Ecobee that blends its bedroom sensor at night.

    The house holds a constant 64 F. The thermostat reads the house by day and
    3 F warm from 22:00 to 06:00. The old running-mean offset turned that into
    a ramp the model learned as drift; H must not move at all.
    """

    def test_house_is_flat_and_the_profile_finds_the_night_offset(self):
        signal = IndoorSignal()
        houses = []
        for minute in range(0, 14 * 24 * 60, 5):
            when = T0.replace(hour=0) + timedelta(minutes=minute)
            blended = 64.0 + (3.0 if when.hour >= 22 or when.hour < 6 else 0.0)
            step = signal.step({"a": 63.0, "b": 65.0, "c": 64.0}, blended, "idle", when)
            houses.append(step.house)
        assert max(houses) - min(houses) == pytest.approx(0.0)
        assert signal.offset_at(T0.replace(hour=2, minute=30)) == pytest.approx(3.0, abs=0.01)
        assert signal.offset_at(T0.replace(hour=14, minute=30)) == pytest.approx(0.0, abs=0.01)


class TestPersistence:
    def test_round_trip(self):
        signal = IndoorSignal()
        signal.step(ROOMS, 65.0, "idle", T0)
        again = IndoorSignal.from_dict(signal.to_dict())
        assert again.house.bias == pytest.approx(signal.house.bias)
        assert again.profile.slots == signal.profile.slots

    def test_bad_data_starts_fresh(self):
        again = IndoorSignal.from_dict({"bias": "nonsense", "profile": {"slots": [1]}})
        assert again.house.bias == {}
        assert again.profile.empty

    def test_old_single_offset_seeds_every_hour(self):
        again = IndoorSignal.from_dict({"offset": 0.8, "samples": 500})
        assert again.offset_at(T0) == pytest.approx(0.8)

    def test_seed_only_fills_what_is_empty(self):
        replay = IndoorSignal()
        replay.step(ROOMS, 65.0, "idle", T0)
        live = IndoorSignal()
        live.seed(replay)
        assert live.offset_at(T0) == pytest.approx(1.0)
        assert live.house.bias == pytest.approx(replay.house.bias)
        other = IndoorSignal()
        other.step(ROOMS, 67.0, "idle", T0)
        live.seed(other)
        assert live.offset_at(T0) == pytest.approx(1.0)
