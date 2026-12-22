"""Each consumer of the indoor temperature gets H + b (engine/indoor_signal.py).

H, the house temperature, is what every model learns from: the profiler, the
history replay, the twin and an import. b, the thermostat's offset from it,
is what a simulated thermostat adds before comparing with its setpoint. The
update cycle swaps H + b(now) into the thermostat state for forecasting,
planning and scoring.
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
ROOM_A = "sensor.bedroom_temperature"
ROOM_B = "sensor.office_temperature"


# ── Twin: H and the offset ─────────────────────────────────────────


class _Twin(TwinMixin):
    def __init__(self, house, offset=None):
        self.twin_ledger = MagicMock()
        self.twin_ledger.record_cycle.return_value = None
        self.optimizer_is_controlling = False
        if house is not ...:
            self._house_temp = house
        self._offset = offset

    def _thermostat_offset_sample(self):
        return self._offset

    def _get_current_entry(self, now):
        return None


def _cycle(twin):
    state = SimpleNamespace(
        indoor_temp=64.3,  # H + b(now), as the update cycle leaves it
        hvac_mode="heat",
        target_temp=63.0,
        target_temp_low=None,
        target_temp_high=None,
        hvac_action="idle",
    )
    twin._record_twin_cycle(datetime(2026, 11, 30, 12, 0, tzinfo=UTC), state, 45.0, False, None, False, None)
    return twin.twin_ledger.record_cycle.call_args.kwargs


class TestTwinLiveFeed:
    def test_twin_records_the_house_and_the_offset(self):
        kwargs = _cycle(_Twin(63.6, 0.7))
        assert kwargs["indoor_temp"] == 63.6
        assert kwargs["offset"] == 0.7

    def test_falls_back_to_the_state_before_the_first_cycle(self):
        assert _cycle(_Twin(None))["indoor_temp"] == 64.3
        assert _cycle(_Twin(...))["indoor_temp"] == 64.3


# ── Recorder series: what the backfills are built from ─────────────


class _Dashboard(DashboardMixin):
    def __init__(self, rooms=(), live_offset=None):
        self.hass = SimpleNamespace(config=SimpleNamespace(units=SimpleNamespace(temperature_unit="°F")))
        self.entry = None
        self.climate_entity_id = CLIMATE
        self.sensor_hub = SimpleNamespace(
            _outdoor_temp_entities=[], _indoor_temp_entities=list(rooms), thermostat_sensor_ids=frozenset()
        )
        self.indoor_signal = IndoorSignal()
        if live_offset is not None:
            self.indoor_signal.profile.slots = [live_offset] * 24
            self.indoor_signal.profile.counts = [100] * 24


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
    def test_without_rooms_the_house_is_the_thermostat(self, monkeypatch):
        series = _series(monkeypatch, _Dashboard(), _rows({CLIMATE: _climate}))
        assert series["thermostat_indoor"][-1] == 64.0
        assert series["house"][-1] == 64.0
        assert series["offset"][-1] is None
        assert series["indoor"][-1] == 64.0

    def test_rooms_make_the_house_and_the_offset(self, monkeypatch):
        states = _rows(
            {
                CLIMATE: _climate,
                ROOM_A: lambda step: ("63.0", {"unit_of_measurement": "°F"}),
                ROOM_B: lambda step: ("62.0", {"unit_of_measurement": "°F"}),
            }
        )
        series = _series(monkeypatch, _Dashboard(rooms=[ROOM_A, ROOM_B], live_offset=1.2), states)
        assert series["house"][-1] == 62.5
        assert series["offset"][-1] == 1.5  # 64 at the thermostat, 62.5 in the house
        # The panel's line: H on the thermostat's scale, with the offsets known live.
        assert series["indoor"][-1] == 62.5 + 1.2

    def test_an_unavailable_room_drops_out(self, monkeypatch):
        states = _rows(
            {
                CLIMATE: _climate,
                ROOM_A: lambda step: ("63.0", {"unit_of_measurement": "°F"}),
                ROOM_B: lambda step: ("62.0", {}) if step < 36 else ("unavailable", {}),
            }
        )
        series = _series(monkeypatch, _Dashboard(rooms=[ROOM_A, ROOM_B]), states)
        # B's remembered bias keeps the house where it was when B left.
        assert series["house"][-1] == 62.5


class TestTwinBackfillSource:
    def test_twin_history_replay_reads_the_house_series(self):
        source = (ROOT / "learning" / "twin_ledger.py").read_text()
        replay = source[source.index("def replay_twin_history(") :]
        assert 'series["house"][i]' in replay
        assert "offset=offsets[i]" in replay


# ── Panel and sensor text ──────────────────────────────────────────


class TestNowTabJoin:
    """The Today chart's recorded line and its forecast are both H + b in °F.

    The archive's hourly rows, the payload's ``now.indoor`` and the schedule
    forecast are all on the thermostat's scale, so the panel draws them as
    they come: no offset to add, and one unit conversion for all three.
    """

    def _chart(self):
        panel = (ROOT / "frontend" / "panel.js").read_text()
        return panel[panel.index("function todayChart(") : panel.index("function planTable(")]

    def test_recorded_line_and_forecast_share_one_scale(self):
        chart = self._chart()
        assert "thermostat_offset" not in chart
        assert "const rows = hourRows(d)" in chart
        assert ".map((r) => [mid(r.t), tA(r.in)])" in chart
        assert "in: tA(p.indoor)" in chart

    def test_forecast_starts_from_the_reading_now(self):
        chart = self._chart()
        assert "const inNow = tA(N.indoor);" in chart
        assert "const fcIn = joinNow(inNow," in chart

    def test_stat_tile_shows_the_value_the_forecast_starts_from(self):
        panel = (ROOT / "frontend" / "panel.js").read_text()
        tiles = panel[panel.index("function todayTiles(") : panel.index("function todayChart(")]
        assert 'tile("Indoor", fmt(tA(N.indoor), 1)' in tiles


class TestMonitorOnlyStatus:
    def test_status_says_watching_in_monitor_only(self):
        coordinator = (ROOT / "coordinator.py").read_text()
        body = coordinator[coordinator.index("def status(self) -> str:") :]
        body = body[: body.index("@property")]
        assert body.index("if self._monitor_only:") < body.index('return "controlling"')
        assert 'return "watching"' in body

    def test_panel_banner_only_fires_for_an_active_optimizer(self):
        """The panel's status comes from the coordinator's ``status``, not sensor text.

        Only ``controlling`` says it sets the thermostat; ``watching`` says it does not.
        """
        panel = (ROOT / "frontend" / "panel.js").read_text()
        assert "learning_progress" not in panel
        assert "const st = STATUS[N.status]" in panel
        table = panel[panel.index("const STATUS = {") : panel.index("const BASIS = {")]
        lines = {line.split(":")[0].strip(): line for line in table.splitlines()[1:-1]}
        assert "The thermostat is not changed" in lines["watching"]
        assert "Setting the thermostat" in lines["controlling"]
        assert all("Setting the thermostat" not in text for key, text in lines.items() if key != "controlling")


# ── Fan-only running and the accuracy readout ──────────────────────


class TestFanAndReadoutWiring:
    def _cycle(self):
        return (ROOT / "coordinator.py").read_text()

    def test_the_cycle_builds_h_from_the_rooms_with_what_the_system_is_doing(self):
        source = self._cycle()
        step = source[source.index("step = self.indoor_signal.step(") :]
        step = step[: step.index(")\n")]
        assert "self.sensor_hub.room_readings()" in step
        assert "thermo_state.hvac_action" in step
        assert "thermostat_sensors=self.sensor_hub.thermostat_sensor_ids" in step

    def test_flagged_steps_are_not_learned_as_rates(self):
        source = self._cycle()
        reset = source[source.index("if step.skip_learning:") :]
        reset = reset[: reset.index("thermo_state = self._in_model_terms(thermo_state)")]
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

    def test_simulators_use_the_offset(self):
        source = self._cycle()
        assert "ThermalSimulator(self.model, offset=self._thermostat_offset_at)" in source
        twin = (ROOT / "coordinator_twin.py").read_text()
        assert "ThermalSimulator(model, offset=offset, preheat=ledger.preheat, early_pace=ledger.early_pace_on())" in twin
        assert 'initial_run_minutes=ledger.heat_run_minutes if running == "heat" else None' in twin


class TestFirstPlanStartsFromTheHouse:
    def _source(self):
        return (ROOT / "coordinator.py").read_text()

    def test_no_model_temperature_yet_means_a_peek_not_the_raw_reading(self):
        source = self._source()
        body = source[source.index("def _in_model_terms(self, state):") :]
        body = body[: body.index("def _thermostat_offset_sample")]
        assert "learn=False" in body
        assert body.index("if model_indoor is None:") < body.index("self.indoor_signal.step(")

    def test_the_plan_run_reads_the_thermostat_in_model_terms(self):
        source = self._source()
        run = source[source.index("async def _run_strategic_optimization(") :]
        assert "thermo_state = self._in_model_terms(self.thermostat.read_state())" in run

    def test_recovery_replan_waits_for_this_cycles_reading(self):
        source = self._source()
        flagged = source.index("replan_after_recovery = self._thermostat_was_unavailable")
        signal = source.index("self._model_indoor_temp = self.indoor_signal.model_temperature(")
        replan = source.index("if replan_after_recovery:")
        assert flagged < signal < replan
        assert "await self._run_strategic_optimization()" in source[replan : replan + 200]
