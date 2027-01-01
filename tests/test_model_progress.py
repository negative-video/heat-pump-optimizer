"""The "model is not learning" repair issue: raised for a stuck model, not for one learning something new."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from custom_components.heatpump_optimizer import coordinator_helpers
from custom_components.heatpump_optimizer.coordinator_helpers import HelpersMixin
from custom_components.heatpump_optimizer.learning.performance_profiler import BinAccumulator, PerformanceProfiler


def _fill(profiler, mode: str, lo: int, hi: int, per_bin: int, delta: float) -> None:
    for temp in range(lo, hi + 1):
        profiler._bins[mode][temp] = BinAccumulator(sum_delta=delta * per_bin, sum_sq_delta=delta * delta * per_bin, count=per_bin)


def _check(profiler, days: int = 30):
    """The issue registry's calls after one check: (created, deleted)."""
    coord = HelpersMixin()
    coord.hass = object()
    coord.profiler = profiler
    coord.twin_ledger = SimpleNamespace(inputs={str(i): None for i in range(days)})
    registry = MagicMock()
    registry.IssueSeverity = SimpleNamespace(WARNING="warning")
    with patch.object(coordinator_helpers, "ir", registry):
        coord._check_model_progress()
    return registry.async_create_issue, registry.async_delete_issue


def _first_hours(profiler, mode: str, at: int, delta: float) -> None:
    """34 samples over a few outdoor temperatures, two of them with half an hour each: under 15%."""
    for temp, count in ((at - 2, 4), (at - 1, 4), (at, 6), (at + 1, 6), (at + 2, 5), (at + 3, 5), (at + 4, 4)):
        profiler._bins[mode][temp] = BinAccumulator(sum_delta=delta * count, sum_sq_delta=delta * delta * count, count=count)
    assert 0.0 < profiler.confidence(mode) < 0.15


def _winter_house() -> PerformanceProfiler:
    profiler = PerformanceProfiler()
    _fill(profiler, "heat_1", 0, 55, 40, 1.0)
    _fill(profiler, "resist", 20, 90, 40, -0.5)
    return profiler


def test_the_first_backup_heat_does_not_raise_it():
    # Jan 1: 34 strip samples on a cold morning, after a month at 78%.
    profiler = _winter_house()
    _first_hours(profiler, "auxiliary_heat_1", 24, 2.0)
    created, deleted = _check(profiler)
    assert not created.called
    assert deleted.called


def test_the_first_cooling_day_does_not_raise_it():
    profiler = _winter_house()
    _first_hours(profiler, "cool_1", 72, -3.0)
    created, deleted = _check(profiler)
    assert not created.called
    assert deleted.called


def test_a_week_with_nothing_learned_raises_it():
    profiler = PerformanceProfiler()
    _fill(profiler, "resist", 20, 90, 40, -0.5)  # mild weather: the house only drifted
    created, _ = _check(profiler, days=8)
    assert created.called
    assert created.call_args.kwargs["translation_placeholders"] == {"days": "8", "confidence": "0%"}


def test_not_in_the_first_week():
    created, deleted = _check(PerformanceProfiler(), days=3)
    assert not created.called and not deleted.called
