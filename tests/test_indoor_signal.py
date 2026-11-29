"""The model's indoor temperature: whole-house average on the thermostat's scale."""

from __future__ import annotations

import os

import pytest

from conftest import CC, load_module

mod = load_module(
    "custom_components.heatpump_optimizer.engine.indoor_signal",
    os.path.join(CC, "engine", "indoor_signal.py"),
)
IndoorSignal = mod.IndoorSignal
OFFSET_WINDOW_SAMPLES = mod.OFFSET_WINDOW_SAMPLES


class TestWithoutRoomSensors:
    def test_thermostat_is_the_signal(self):
        signal = IndoorSignal()
        assert signal.update(64.9, 64.9, includes_rooms=False, composition="thermostat") == 64.9
        assert signal.offset is None

    def test_nothing_to_report_without_any_reading(self):
        assert IndoorSignal().update(None, None, includes_rooms=False) is None

    def test_falls_back_to_the_average_if_the_thermostat_is_silent(self):
        assert IndoorSignal().update(None, 63.0, includes_rooms=False) == 63.0


class TestWithRoomSensors:
    def test_first_cycle_reads_like_the_thermostat(self):
        signal = IndoorSignal()
        assert signal.update(65.0, 63.0, includes_rooms=True, composition="average:5") == pytest.approx(65.0)
        assert signal.offset == pytest.approx(2.0)

    def test_moves_like_the_house_not_the_thermostat(self):
        signal = IndoorSignal()
        for _ in range(OFFSET_WINDOW_SAMPLES):
            signal.update(64.0, 63.5, includes_rooms=True, composition="average:5")
        before = signal.update(64.0, 63.5, includes_rooms=True, composition="average:5")
        # The thermostat jumps a degree (a remote sensor took over); the house did not move.
        after = signal.update(65.0, 63.5, includes_rooms=True, composition="average:5")
        assert after - before == pytest.approx(1.0 / OFFSET_WINDOW_SAMPLES, abs=1e-6)
        # The house warms half a degree; the signal follows nearly all of it.
        warmer = signal.update(65.0, 64.0, includes_rooms=True, composition="average:5")
        assert warmer - after == pytest.approx(0.5, abs=0.01)

    def test_offset_settles_on_the_long_run_difference(self):
        signal = IndoorSignal()
        # A day where the thermostat reads 2 F warm for a quarter of it and level otherwise.
        for day in range(4):
            for i in range(OFFSET_WINDOW_SAMPLES):
                thermostat = 65.0 if i < OFFSET_WINDOW_SAMPLES // 4 else 63.0
                signal.update(thermostat, 63.0, includes_rooms=True, composition="average:5")
        assert signal.offset == pytest.approx(0.5, abs=0.25)

    def test_average_alone_keeps_the_last_offset(self):
        signal = IndoorSignal()
        signal.update(64.0, 63.0, includes_rooms=True, composition="average:5")
        # Thermostat excluded this cycle (blend mitigation): no new evidence about the offset.
        assert signal.update(None, 63.2, includes_rooms=True, composition="average:4") == pytest.approx(64.2)
        assert signal.offset == pytest.approx(1.0)


class TestComposition:
    def test_change_is_flagged_once(self):
        signal = IndoorSignal()
        signal.update(64.0, 63.0, includes_rooms=True, composition="average:5")
        assert signal.composition_changed is False
        signal.update(64.0, 63.4, includes_rooms=True, composition="average:4")
        assert signal.composition_changed is True
        signal.update(64.0, 63.4, includes_rooms=True, composition="average:4")
        assert signal.composition_changed is False

    def test_losing_every_room_sensor_is_a_change(self):
        signal = IndoorSignal()
        signal.update(64.0, 63.0, includes_rooms=True, composition="average:5")
        signal.update(64.0, 64.0, includes_rooms=False, composition="thermostat")
        assert signal.composition_changed is True


class TestPersistence:
    def test_round_trip(self):
        signal = IndoorSignal()
        signal.update(64.0, 63.0, includes_rooms=True, composition="average:5")
        restored = IndoorSignal.from_dict(signal.to_dict())
        assert restored.offset == pytest.approx(1.0)
        assert restored.samples == 1

    def test_bad_data_starts_fresh(self):
        assert IndoorSignal.from_dict({"offset": "warm"}).offset is None
        assert IndoorSignal.from_dict(None).samples == 0

    def test_seed_only_fills_an_empty_offset(self):
        signal = IndoorSignal()
        signal.seed(0.6)
        assert signal.offset == pytest.approx(0.6)
        signal.seed(3.0)
        assert signal.offset == pytest.approx(0.6)


ReadingScreen = mod.ReadingScreen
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
