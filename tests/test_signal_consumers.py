"""Each consumer of the indoor temperature gets the signal it was built on.

Since 0.6.0 the update cycle swaps the whole-house signal into the
thermostat state. That is right for learning and forecasting. It was wrong
for the twin, whose history and whose simulated thermostat are both the
thermostat's own reading, and it left the Now tab drawing its recorded line
on one scale and its forecast on another.
"""

from __future__ import annotations

import asyncio
import pathlib
import sys
import types
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

from custom_components.heatpump_optimizer.coordinator_dashboard import DashboardMixin
from custom_components.heatpump_optimizer.coordinator_twin import TwinMixin
from custom_components.heatpump_optimizer.engine.indoor_signal import IndoorSignal
from tests.test_history_bootstrap import FakeRecorder, RecorderState, _install_recorder

ROOT = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "heatpump_optimizer"
CLIMATE = "climate.thermostat"
OWN = "sensor.thermostat_temperature"
WEIGHTED = "sensor.optimizer_weighted_indoor_temperature"


# ── Twin: the thermostat's own reading ─────────────────────────────


class _Twin(TwinMixin):
    def __init__(self, own_reading):
        self.twin_ledger = MagicMock()
        self.twin_ledger.record_cycle.return_value = None
        self.optimizer_is_controlling = False
        if own_reading is not ...:
            self._thermostat_indoor_temp = own_reading

    def _get_current_entry(self, now):
        return None


def _cycle(twin):
    state = SimpleNamespace(
        indoor_temp=64.3,  # the whole-house signal, as the update cycle leaves it
        hvac_mode="heat",
        target_temp=63.0,
        target_temp_low=None,
        target_temp_high=None,
        hvac_action="idle",
    )
    twin._record_twin_cycle(datetime(2026, 11, 30, 12, 0, tzinfo=UTC), state, 45.0, False, None, False, None)
    return twin.twin_ledger.record_cycle.call_args.kwargs["indoor_temp"]


class TestTwinLiveFeed:
    def test_twin_records_the_thermostats_own_reading(self):
        assert _cycle(_Twin(63.8)) == 63.8

    def test_falls_back_to_the_state_when_there_is_no_own_reading(self):
        assert _cycle(_Twin(None)) == 64.3
        assert _cycle(_Twin(...)) == 64.3


# ── Recorder series: what the backfills are built from ─────────────


class _Dashboard(DashboardMixin):
    def __init__(self, own=(), offset=None, weighted=False):
        self.hass = SimpleNamespace(config=SimpleNamespace(units=SimpleNamespace(temperature_unit="°F")))
        self.entry = SimpleNamespace(entry_id="abc") if weighted else None
        self.climate_entity_id = CLIMATE
        self.sensor_hub = SimpleNamespace(_outdoor_temp_entities=[], _thermostat_temp_entities=set(own))
        self.indoor_signal = IndoorSignal(offset=offset)


def _rows(entity_values, hours=6):
    """Five-minute rows ending now. ``entity_values``: id -> f(step) -> (state, attributes)."""
    end = datetime.now(UTC).replace(second=0, microsecond=0)
    out = {}
    for entity, make in entity_values.items():
        rows = []
        for step in range(hours * 12):
            when = end - timedelta(minutes=5 * (hours * 12 - step))
            state, attributes = make(step)
            rows.append(RecorderState(state=state, attributes=attributes, last_changed=when, last_updated=when))
        out[entity] = rows
    return out


def _climate(step):
    return "heat", {"current_temperature": 64, "temperature": 63, "hvac_action": "idle"}


def _series(monkeypatch, dashboard, states):
    async def run():
        _install_recorder(monkeypatch, FakeRecorder(asyncio.get_running_loop()), states)
        return await dashboard._async_recorder_series(days=1)

    return asyncio.run(run())


class TestRecorderSeries:
    def test_thermostat_series_is_the_rounded_attribute_without_an_own_sensor(self, monkeypatch):
        series = _series(monkeypatch, _Dashboard(), _rows({CLIMATE: _climate}))
        assert series["thermostat_indoor"][-1] == 64.0

    def test_thermostat_series_uses_its_own_sensor_when_it_has_one(self, monkeypatch):
        states = _rows({CLIMATE: _climate, OWN: lambda step: ("63.72", {"unit_of_measurement": "°F"})})
        series = _series(monkeypatch, _Dashboard(own=[OWN]), states)
        assert series["thermostat_indoor"][-1] == 63.72
        assert series["indoor"][-1] == 63.72  # no weighted history: the thermostat's stands in

    def test_a_nearly_empty_own_sensor_is_not_used(self, monkeypatch):
        states = _rows({CLIMATE: _climate})
        states[OWN] = _rows({OWN: lambda step: ("63.72", {"unit_of_measurement": "°F"})}, hours=1)[OWN][:3]
        series = _series(monkeypatch, _Dashboard(own=[OWN]), states)
        assert series["thermostat_indoor"][-1] == 64.0

    def test_weighted_history_is_put_on_the_thermostats_scale(self, monkeypatch):
        registry = types.ModuleType("homeassistant.helpers.entity_registry")
        registry.async_get = lambda hass: SimpleNamespace(async_get_entity_id=lambda *args: WEIGHTED)
        helpers = sys.modules.get("homeassistant.helpers") or types.ModuleType("homeassistant.helpers")
        monkeypatch.setitem(sys.modules, "homeassistant.helpers", helpers)
        monkeypatch.setitem(sys.modules, "homeassistant.helpers.entity_registry", registry)
        monkeypatch.setattr(helpers, "entity_registry", registry, raising=False)

        states = _rows({CLIMATE: _climate, WEIGHTED: lambda step: ("63.4", {})})
        series = _series(monkeypatch, _Dashboard(offset=0.6, weighted=True), states)
        assert series["indoor"][-1] == 64.0  # 63.4 average + 0.6 offset
        assert series["thermostat_indoor"][-1] == 64.0  # untouched

        plain = _series(monkeypatch, _Dashboard(offset=None, weighted=True), states)
        assert plain["indoor"][-1] == 63.4


class TestTwinBackfillSource:
    def test_twin_history_replay_reads_the_thermostat_series(self):
        source = (ROOT / "learning" / "twin_ledger.py").read_text()
        replay = source[source.index("def replay_twin_history(") :]
        assert 'series["thermostat_indoor"][i]' in replay
        assert 'series["indoor"]' not in replay


# ── Panel and sensor text ──────────────────────────────────────────


class TestNowTabJoin:
    def test_recorded_line_is_shifted_onto_the_forecast_scale(self):
        panel = (ROOT / "frontend" / "panel.js").read_text()
        assert "function dvIndoorShift(states)" in panel
        assert "thermostat_offset" in panel
        timeline = panel[panel.index("function dvTimeline(") : panel.index("function renderNowTab(")]
        assert ".map((p) => [p[0], p[1] + shift])" in timeline

    def test_stat_strip_shows_the_value_the_forecast_starts_from(self):
        panel = (ROOT / "frontend" / "panel.js").read_text()
        strip = panel[panel.index("function dvStatStrip(") : panel.index("function dvP90(")]
        assert "model_temperature" in strip
        assert "indoorNow == null ? fmt(indoor) : dvFmt(indoorNow, 1)" in strip


class TestMonitorOnlyStatus:
    def test_learning_progress_does_not_claim_the_optimizer_is_active(self):
        sensor = (ROOT / "sensor.py").read_text()
        body = sensor[sensor.index("class LearningProgressSensor") :]
        body = body[: body.index("def extra_state_attributes")]
        monitor = body.index('self.coordinator.data.get("monitor_only")')
        assert monitor < body.index('"Optimizer active')
        assert "Monitor only (" in body

    def test_panel_banner_only_fires_for_an_active_optimizer(self):
        panel = (ROOT / "frontend" / "panel.js").read_text()
        assert 'learning?.state?.startsWith("Optimizer active")' in panel
        assert 'startsWith("Monitor only")' not in panel


# ── Fan-only running and the accuracy readout ──────────────────────


class TestFanAndReadoutWiring:
    def _cycle(self):
        return (ROOT / "coordinator.py").read_text()

    def test_the_cycle_tells_the_sensor_hub_what_the_system_is_doing(self):
        assert "effective_thermo_temp, hvac_action=thermo_state.hvac_action" in self._cycle()

    def test_a_fan_disturbed_reading_is_not_evidence_about_the_offset(self):
        assert "if effective_thermo_temp is not None and not fan_hold.active else None" in self._cycle()

    def test_fan_steps_are_not_learned_as_rates(self):
        source = self._cycle()
        reset = source[source.index("self.indoor_signal.composition_changed") :]
        reset = reset[: reset.index("thermo_state = self._in_model_terms(thermo_state)")]
        assert "fan_hold.released" in reset and "fan_hold.unsettled" in reset
        assert "self.profiler._previous_indoor_temp = None" in reset

    def test_the_reality_check_is_scored_in_the_models_temperature(self):
        source = self._cycle()
        # Built after the swap to model terms, from the model's reading.
        swap = source.index("thermo_state = self._in_model_terms(thermo_state)")
        built = source.index("self._model_apparent_temp = calculate_apparent_temperature(")
        assert swap < built
        assert "thermo_state.indoor_temp, self._current_indoor_humidity" in source[built : built + 200]
        assert "apparent_temp=self._model_apparent_temp" in source
        assert "apparent_temp=self._current_apparent_temp" not in source


class TestFirstPlanStartsFromTheHouse:
    def _source(self):
        return (ROOT / "coordinator.py").read_text()

    def test_no_model_temperature_yet_means_an_estimate_not_the_raw_reading(self):
        source = self._source()
        body = source[source.index("def _in_model_terms(self, state):") :]
        body = body[: body.index("def _mark_thermostat_temp_entities")]
        assert "self.sensor_hub.model_indoor_estimate(state.indoor_temp, self.indoor_signal.offset)" in body
        assert body.index("if model_indoor is None:") < body.index("model_indoor_estimate")

    def test_the_plan_run_reads_the_thermostat_in_model_terms(self):
        source = self._source()
        run = source[source.index("async def _run_strategic_optimization(") :]
        assert "thermo_state = self._in_model_terms(self.thermostat.read_state())" in run

    def test_recovery_replan_waits_for_this_cycles_reading(self):
        source = self._source()
        flagged = source.index("replan_after_recovery = self._thermostat_was_unavailable")
        signal = source.index("self._model_indoor_temp = self.indoor_signal.update(")
        replan = source.index("if replan_after_recovery:")
        assert flagged < signal < replan
        assert "await self._run_strategic_optimization()" in source[replan : replan + 200]
