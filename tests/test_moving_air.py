"""What the sensors read apart from the house while air is blown (engine/moving_air.py)."""

from __future__ import annotations

import math

import pytest

from custom_components.heatpump_optimizer.engine.moving_air import (
    MARKS_MIN,
    MIN_RUNS,
    TAUS_MIN,
    AirTracker,
    MovingAir,
    blown,
    learn_air,
)

RATE = 2.0  # F per hour the machine really puts into the house


def _apart(f, minutes):
    return sum(v * (1 - math.exp(-minutes / tau)) for v, tau in zip(f, TAUS_MIN, strict=True))


def _runs(f, n=MIN_RUNS, rate=RATE, drift=-0.5):
    return [[drift, 30.0, *((drift + rate) * m / 60 + _apart(f, m) for m in MARKS_MIN)] for _ in range(n)]


def _track(action, readings, aux=False, still=8):
    tracker = AirTracker()
    for _ in range(still):
        tracker.note(5.0, action="idle", aux=False, reading=68.0, outdoor=30.0)
    for value in readings:
        tracker.note(5.0, action=action, aux=aux, reading=value, outdoor=30.0)
    return tracker


class TestTracker:
    def test_a_rested_start_is_noted_through_its_marks(self):
        got = _track("heating", [68.0, 67.6, 67.5, 67.6, 67.7, 67.9, 68.1, 68.3, 68.5]).finish()
        assert got == {"air_heat": [[0.0, 30.0, -0.4, -0.5, -0.3, 0.1, 0.5]]}

    def test_a_short_run_leaves_the_rest_open(self):
        tracker = _track("cooling", [68.0, 67.8, 67.5])
        tracker.note(5.0, action="idle", aux=False, reading=67.4, outdoor=90.0)
        assert tracker.finish()["air_cool"] == [[0.0, 30.0, -0.2, -0.5, None, None, None]]

    def test_a_start_without_rest_or_with_strips_says_nothing(self):
        assert _track("heating", [68.0, 67.5], still=3).finish() == {}
        assert _track("heating", [68.0, 67.5], aux=True).finish() == {}

    def test_a_look_does_not_end_the_run_being_followed(self):
        tracker = _track("fan", [68.0, 67.9])
        tracker.snapshot()
        assert AirTracker.from_dict(tracker.to_dict()).finish() == tracker.finish() != {}


class TestLearned:
    @pytest.mark.parametrize("f", [(-0.6, 0.0), (-0.4, 0.8), (-0.9, -0.8)])
    def test_the_dip_and_the_lead_are_told_from_the_heat(self, f):
        got = learn_air({"air_heat": _runs(f)}, lambda _mode, _outdoor: RATE)["heat"]["f"]
        for minutes in MARKS_MIN:
            assert _apart(got, minutes) == pytest.approx(_apart(f, minutes), abs=0.1)

    def test_the_fan_moves_air_and_heats_nothing(self):
        got = learn_air({"air_fan": _runs((-0.2, -0.1), rate=0.0)}, lambda _mode, _outdoor: 99.0)
        assert -0.35 < sum(got["fan"]["f"]) < -0.2

    def test_a_few_runs_are_not_enough(self):
        assert learn_air({"air_heat": _runs((-0.6, 0.0), n=MIN_RUNS - 1)}, lambda *_a: RATE) is None


class TestMovingAir:
    def test_it_comes_back_once_the_air_is_still(self):
        learned = {"heat": {"f": [-0.6, 0.2]}}
        air = MovingAir()
        air.step(60.0, "heat")
        assert air.apart(learned) < -0.35
        air.step(240.0, None)
        assert air.apart(learned) == pytest.approx(0.0, abs=0.01)
        assert MovingAir(air.units).units == air.units

    def test_strips_warm_the_air_that_dips_it(self):
        """Counted as an ordinary run, strips looked a third weaker and ran a quarter too long."""
        assert blown("heating") == "heat"
        assert blown("heating", strips=True) is None
        assert blown("fan") == "fan" and blown("idle") is None and blown(None) is None
