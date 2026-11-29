"""The default model must forecast physically.

Right after an install or a model reset the integration plans with
``PerformanceModel.from_defaults()``. Its drift table once crossed zero at
50 F outdoors for a 72 F house, which is a house that sits 22 F above
outdoors with no heat: with the system off and 60 F outside it forecast 65 F
rising to 74 F in a day. These are the scenarios ``tools/forecast_sanity.py``
runs against a learned model, applied to the default one.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.heatpump_optimizer.engine.data_types import ForecastPoint, ScheduleEntry
from custom_components.heatpump_optimizer.engine.performance_model import (
    DEFAULT_DRIFT_SLOPE,
    DEFAULT_FREE_RUNNING_OFFSET_F,
    NOMINAL_INDOOR_F,
    PerformanceModel,
)
from custom_components.heatpump_optimizer.engine.thermal_simulator import ThermalSimulator

START_F = 65.0
T0 = datetime(2026, 1, 1, tzinfo=UTC)


def _day(model, outdoor, mode, cloud=None, sun=-10.0, start=START_F):
    forecast = [
        ForecastPoint(time=T0 + timedelta(hours=h), outdoor_temp=outdoor, cloud_cover=cloud, sun_elevation=sun)
        for h in range(25)
    ]
    schedule = [ScheduleEntry(start_time=T0, end_time=T0 + timedelta(hours=24), target_temp=63.0, mode=mode)]
    return [p.indoor_temp for p in ThermalSimulator(model).simulate(start, forecast, schedule)]


class TestDefaultDrift:
    def test_house_settles_a_few_degrees_above_outdoors(self):
        model = PerformanceModel.from_defaults()
        for outdoor in (20.0, 45.0, 60.0, 80.0):
            settled = outdoor + DEFAULT_FREE_RUNNING_OFFSET_F
            assert model.passive_drift(outdoor, settled) == pytest.approx(0.0, abs=1e-6)
            assert model.passive_drift(outdoor, settled + 5.0) < 0
            assert model.passive_drift(outdoor, settled - 5.0) > 0

    def test_offset_is_plausible_for_a_house(self):
        # People, appliances and sun hold a house a few degrees up, not twenty.
        assert 3.0 <= DEFAULT_FREE_RUNNING_OFFSET_F <= 12.0

    def test_drift_does_not_depend_on_the_table_anchor(self):
        model = PerformanceModel.from_defaults()
        expected = DEFAULT_DRIFT_SLOPE * (40.0 - 62.0 + DEFAULT_FREE_RUNNING_OFFSET_F)
        assert model.passive_drift(40.0, 62.0) == pytest.approx(expected)
        assert model.indoor_anchor("resist", 40.0) == NOMINAL_INDOOR_F

    @pytest.mark.parametrize("outdoor", [10.0, 30.0, 45.0, 60.0, 80.0, 95.0])
    @pytest.mark.parametrize(("cloud", "sun"), [(0.1, 30.0), (0.9, 30.0), (None, -10.0)])
    @pytest.mark.parametrize("mode", ["off", "heat"])
    def test_a_day_stays_within_physical_bounds(self, outdoor, cloud, sun, mode):
        temps = _day(PerformanceModel.from_defaults(), outdoor, mode, cloud, sun)
        ceiling = max(START_F, outdoor) + 3.0
        floor = min(START_F, outdoor) - 3.0
        if mode == "heat":
            floor = min(floor, 60.0)
        assert max(temps) <= ceiling, f"{outdoor:.0f}F {mode}: reached {max(temps):.1f}"
        assert min(temps) >= floor, f"{outdoor:.0f}F {mode}: fell to {min(temps):.1f}"

    def test_mild_day_with_heat_off_does_not_warm_the_house(self):
        # The case that failed live: 60 F outside, heat off, 65 F indoors.
        temps = _day(PerformanceModel.from_defaults(), 60.0, "off")
        assert max(temps) < 67.5

    def test_cold_day_with_heat_off_cools_toward_outdoors(self):
        temps = _day(PerformanceModel.from_defaults(), 30.0, "off")
        assert temps[-1] < START_F - 8.0
        assert temps[-1] > 30.0


class TestHeatingUnchanged:
    """The offset moves passive drift only: net rates with the system running stay as tabulated."""

    def test_net_heating_rate_at_the_table_anchor(self):
        model = PerformanceModel.from_defaults()
        for outdoor in (10, 30, 50):
            gross = model.gross_hvac_rate("heat", outdoor)
            net = gross + model.passive_drift(outdoor, NOMINAL_INDOOR_F)
            assert net == pytest.approx(0.3 + 0.024 * outdoor)

    def test_net_cooling_rate_at_the_table_anchor(self):
        model = PerformanceModel.from_defaults()
        for outdoor in (75, 85, 95):
            gross = model.gross_hvac_rate("cool", outdoor)
            net = gross + model.passive_drift(outdoor, NOMINAL_INDOOR_F)
            assert net == pytest.approx(-(2.5 - 0.057 * (outdoor - 70)))
