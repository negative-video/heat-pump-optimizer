"""Tests for the history bootstrap module."""

import importlib
import importlib.util
import os
import sys
import types
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest

# ── Module loading (same pattern as other tests) ─────────────────────

PROJECT_ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, PROJECT_ROOT)

CC = os.path.join(PROJECT_ROOT, "custom_components", "heatpump_optimizer")

pkg = types.ModuleType("custom_components")
pkg.__path__ = [os.path.join(PROJECT_ROOT, "custom_components")]
sys.modules.setdefault("custom_components", pkg)

ho = types.ModuleType("custom_components.heatpump_optimizer")
ho.__path__ = [CC]
sys.modules.setdefault("custom_components.heatpump_optimizer", ho)

engine = types.ModuleType("custom_components.heatpump_optimizer.engine")
engine.__path__ = [os.path.join(CC, "engine")]
sys.modules.setdefault("custom_components.heatpump_optimizer.engine", engine)

learning = types.ModuleType("custom_components.heatpump_optimizer.learning")
learning.__path__ = [os.path.join(CC, "learning")]
sys.modules.setdefault("custom_components.heatpump_optimizer.learning", learning)


def _load(full_name: str, path: str):
    spec = importlib.util.spec_from_file_location(full_name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = mod
    spec.loader.exec_module(mod)
    return mod


# Mock HA dependencies before loading our modules
ha_const = types.ModuleType("homeassistant.const")
ha_const.UnitOfTemperature = type("UnitOfTemperature", (), {
    "CELSIUS": "°C",
    "FAHRENHEIT": "°F",
})
sys.modules.setdefault("homeassistant", types.ModuleType("homeassistant"))
sys.modules["homeassistant"].__path__ = []  # type: ignore[attr-defined]
sys.modules.setdefault("homeassistant.const", ha_const)

ha_core = types.ModuleType("homeassistant.core")
ha_core.HomeAssistant = MagicMock  # type: ignore[attr-defined]
sys.modules.setdefault("homeassistant.core", ha_core)

ha_util = types.ModuleType("homeassistant.util")
ha_util.__path__ = []  # type: ignore[attr-defined]
sys.modules.setdefault("homeassistant.util", ha_util)

ha_unit_conversion = types.ModuleType("homeassistant.util.unit_conversion")


class _MockTempConverter:
    @staticmethod
    def convert(value, from_unit, to_unit):
        if from_unit == "°C" and to_unit == "°F":
            return value * 9 / 5 + 32
        return value


ha_unit_conversion.TemperatureConverter = _MockTempConverter  # type: ignore[attr-defined]
sys.modules.setdefault("homeassistant.util.unit_conversion", ha_unit_conversion)

# Load data_types (dependency of baseline_capture)
data_types_mod = _load(
    "custom_components.heatpump_optimizer.engine.data_types",
    os.path.join(CC, "engine", "data_types.py"),
)


# Load performance_profiler
pp_mod = _load(
    "custom_components.heatpump_optimizer.learning.performance_profiler",
    os.path.join(CC, "learning", "performance_profiler.py"),
)
learning.performance_profiler = pp_mod

# Load history_bootstrap
hb_mod = _load(
    "custom_components.heatpump_optimizer.learning.history_bootstrap",
    os.path.join(CC, "learning", "history_bootstrap.py"),
)
learning.history_bootstrap = hb_mod

PerformanceProfiler = pp_mod.PerformanceProfiler
HistoryDataPoint = hb_mod.HistoryDataPoint
BootstrapResult = hb_mod.BootstrapResult
_bootstrap_profiler = hb_mod._bootstrap_profiler
_build_aligned_timeline = hb_mod._build_aligned_timeline
_interpolate_numeric = hb_mod._interpolate_numeric
_forward_fill_str = hb_mod._forward_fill_str
_forward_fill_numeric = hb_mod._forward_fill_numeric
GRID_INTERVAL_MINUTES = hb_mod.GRID_INTERVAL_MINUTES
IndoorSignal = hb_mod.IndoorSignal


# ── Mock HA state objects ────────────────────────────────────────────────


@dataclass
class MockState:
    """Mimics homeassistant.core.State for testing."""

    state: str
    attributes: dict[str, Any]
    last_changed: datetime


def _make_climate_states(
    start: datetime,
    hours: float = 24.0,
    interval_minutes: int = 5,
    indoor_temp_f: float = 72.0,
    setpoint_f: float = 74.0,
    hvac_mode: str = "cool",
    hvac_action: str = "idle",
) -> list[MockState]:
    """Generate a sequence of mock climate entity states."""
    states = []
    t = start
    end = start + timedelta(hours=hours)
    while t <= end:
        attrs = {
            "current_temperature": indoor_temp_f,
            "temperature": setpoint_f,
            "hvac_action": hvac_action,
        }
        states.append(MockState(state=hvac_mode, attributes=attrs, last_changed=t))
        t += timedelta(minutes=interval_minutes)
    return states


# ── Interpolation tests ─────────────────────────────────────────────────


class TestInterpolation:
    """Test numeric interpolation and forward-fill helpers."""

    def test_interpolate_exact_match(self):
        t0 = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
        timeline = [(t0, 72.0)]
        assert _interpolate_numeric(timeline, t0, 15) == 72.0

    def test_interpolate_between_points(self):
        t0 = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
        t1 = t0 + timedelta(minutes=10)
        timeline = [(t0, 70.0), (t1, 80.0)]
        mid = t0 + timedelta(minutes=5)
        result = _interpolate_numeric(timeline, mid, 15)
        assert result == pytest.approx(75.0)

    def test_interpolate_empty_timeline(self):
        t = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
        assert _interpolate_numeric([], t, 15) is None

    def test_interpolate_beyond_gap(self):
        t0 = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
        timeline = [(t0, 72.0)]
        target = t0 + timedelta(minutes=20)
        assert _interpolate_numeric(timeline, target, 15) is None

    def test_interpolate_within_gap_from_end(self):
        t0 = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
        timeline = [(t0, 72.0)]
        target = t0 + timedelta(minutes=10)
        assert _interpolate_numeric(timeline, target, 15) == 72.0

    def test_forward_fill_str(self):
        t0 = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
        timeline = [
            (t0, "cool"),
            (t0 + timedelta(hours=2), "heat"),
        ]
        assert _forward_fill_str(timeline, t0 + timedelta(hours=1)) == "cool"
        assert _forward_fill_str(timeline, t0 + timedelta(hours=3)) == "heat"
        assert _forward_fill_str(timeline, t0 - timedelta(hours=1)) is None

    def test_forward_fill_numeric(self):
        t0 = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
        timeline = [(t0, 74.0), (t0 + timedelta(hours=1), 72.0)]
        assert _forward_fill_numeric(timeline, t0 + timedelta(minutes=30)) == 74.0
        assert _forward_fill_numeric([], t0) is None


# ── Timeline building tests ──────────────────────────────────────────────


class TestBuildAlignedTimeline:
    """Test the timeline alignment and resampling."""

    def test_basic_alignment(self):
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
        end = start + timedelta(hours=1)

        climate_states = _make_climate_states(
            start, hours=1, indoor_temp_f=72.0, hvac_action="cooling"
        )
        outdoor_states = [(start, 85.0), (end, 85.0)]

        points = _build_aligned_timeline(
            climate_states=climate_states,
            outdoor_states=outdoor_states,
            room_timelines={},
            humidity_states=[],
            wind_states=[],
            start_time=start,
            end_time=end,
        )

        # 1 hour / 5 min = 12 intervals + 1 (inclusive) = 13 grid points
        assert len(points) == 13

        valid = [p for p in points if p.valid]
        assert len(valid) == 13

        assert points[0].indoor_temp == pytest.approx(72.0)
        assert points[0].outdoor_temp == pytest.approx(85.0)
        assert points[0].hvac_mode == "cool"
        assert points[0].hvac_running is True
        assert points[0].hvac_action == "cooling"

    def test_missing_outdoor_temp(self):
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
        end = start + timedelta(hours=1)

        climate_states = _make_climate_states(start, hours=1)

        points = _build_aligned_timeline(
            climate_states=climate_states,
            outdoor_states=[],
            room_timelines={},
            humidity_states=[],
            wind_states=[],
            start_time=start,
            end_time=end,
        )

        valid = [p for p in points if p.valid]
        assert len(valid) == 0

    def test_setpoint_captured(self):
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
        end = start + timedelta(minutes=10)

        climate_states = _make_climate_states(
            start, hours=0.17, setpoint_f=74.0
        )
        outdoor_states = [(start, 85.0), (end, 85.0)]

        points = _build_aligned_timeline(
            climate_states=climate_states,
            outdoor_states=outdoor_states,
            room_timelines={},
            humidity_states=[],
            wind_states=[],
            start_time=start,
            end_time=end,
        )

        assert points[0].setpoint == pytest.approx(74.0)


# ── EKF batch feeding tests ─────────────────────────────────────────────


class TestBootstrapProfiler:
    """Test performance profiler from historical data."""

    def test_profiler_populated(self):
        profiler = PerformanceProfiler()
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)

        points = []
        for i in range(24):
            t = start + timedelta(minutes=5 * i)
            points.append(
                HistoryDataPoint(
                    timestamp=t,
                    indoor_temp=72.0 - 0.05 * i,
                    outdoor_temp=90.0,
                    hvac_mode="cool",
                    hvac_running=True,
                    hvac_action="cooling",
                    setpoint=74.0,
                    humidity=None,
                    wind_speed_mph=None,
                )
            )

        count = _bootstrap_profiler(profiler, points)

        assert count == 24
        assert profiler.total_observations > 0

    def test_profiler_resets_on_gaps(self):
        profiler = PerformanceProfiler()
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)

        points = [
            HistoryDataPoint(
                timestamp=start,
                indoor_temp=72.0,
                outdoor_temp=90.0,
                hvac_mode="cool",
                hvac_running=True,
                hvac_action="cooling",
                setpoint=74.0,
                humidity=None,
                wind_speed_mph=None,
            ),
            HistoryDataPoint(
                timestamp=start + timedelta(minutes=5),
                indoor_temp=None,
                outdoor_temp=None,
                hvac_mode="cool",
                hvac_running=False,
                hvac_action="idle",
                setpoint=74.0,
                humidity=None,
                wind_speed_mph=None,
            ),
            HistoryDataPoint(
                timestamp=start + timedelta(minutes=10),
                indoor_temp=71.5,
                outdoor_temp=90.0,
                hvac_mode="cool",
                hvac_running=True,
                hvac_action="cooling",
                setpoint=74.0,
                humidity=None,
                wind_speed_mph=None,
            ),
        ]

        _bootstrap_profiler(profiler, points)

        assert profiler._previous_indoor_temp == 71.5


# ── HistoryDataPoint tests ──────────────────────────────────────────────


class TestHistoryDataPoint:
    """Test the data point validity logic."""

    def test_valid_point(self):
        p = HistoryDataPoint(
            timestamp=datetime.now(timezone.utc),
            indoor_temp=72.0,
            outdoor_temp=85.0,
            hvac_mode="cool",
            hvac_running=False,
            hvac_action="idle",
            setpoint=74.0,
            humidity=None,
            wind_speed_mph=None,
        )
        assert p.valid is True

    def test_invalid_no_indoor(self):
        p = HistoryDataPoint(
            timestamp=datetime.now(timezone.utc),
            indoor_temp=None,
            outdoor_temp=85.0,
            hvac_mode="cool",
            hvac_running=False,
            hvac_action="idle",
            setpoint=74.0,
            humidity=None,
            wind_speed_mph=None,
        )
        assert p.valid is False

    def test_invalid_no_outdoor(self):
        p = HistoryDataPoint(
            timestamp=datetime.now(timezone.utc),
            indoor_temp=72.0,
            outdoor_temp=None,
            hvac_mode="cool",
            hvac_running=False,
            hvac_action="idle",
            setpoint=74.0,
            humidity=None,
            wind_speed_mph=None,
        )
        assert p.valid is False


# ── The recorder path, as a real Home Assistant presents it ────────────────

import asyncio  # noqa: E402

_state_timestamp = hb_mod._state_timestamp
async_bootstrap_from_history = hb_mod.async_bootstrap_from_history


@dataclass
class RecorderState:
    """A recorder row: last_changed only moves when the state string does."""

    state: str
    attributes: dict[str, Any]
    last_changed: datetime
    last_updated: datetime


class FakeRecorder:
    """Stands in for the recorder instance.

    ``async_db_ready`` is a future, as in Home Assistant; ``ready`` is what it
    resolves to, or None to leave it pending.
    """

    def __init__(self, loop, ready=True, as_event=False):
        if as_event:
            self.async_db_ready = asyncio.Event()
            if ready:
                self.async_db_ready.set()
        else:
            self.async_db_ready = loop.create_future()
            if ready is not None:
                self.async_db_ready.set_result(ready)

    async def async_add_executor_job(self, func, *args):
        return func(*args)


def _install_recorder(monkeypatch, recorder, states):
    """Register stub recorder modules that hand back ``recorder`` and ``states``."""
    rec_mod = types.ModuleType("homeassistant.components.recorder")
    rec_mod.__path__ = []  # type: ignore[attr-defined]
    rec_mod.get_instance = lambda hass: recorder  # type: ignore[attr-defined]
    hist_mod = types.ModuleType("homeassistant.components.recorder.history")
    hist_mod.get_significant_states = lambda hass, start, end, entity_ids, *rest: states  # type: ignore[attr-defined]
    if "homeassistant.components" not in sys.modules:
        components = types.ModuleType("homeassistant.components")
        components.__path__ = []  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "homeassistant.components", components)
    monkeypatch.setitem(sys.modules, "homeassistant.components.recorder", rec_mod)
    monkeypatch.setitem(sys.modules, "homeassistant.components.recorder.history", hist_mod)


def _heat_cool_history(hours: float = 6.0) -> dict[str, list[RecorderState]]:
    """A thermostat left in heat_cool: every row shares one old last_changed."""
    end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    start = end - timedelta(hours=hours)
    mode_set = start - timedelta(days=3)
    climate, outdoor = [], []
    t, i = start, 0
    while t <= end:
        heating = (i // 6) % 2 == 0  # 30 minutes on, 30 off
        climate.append(
            RecorderState(
                state="heat_cool",
                attributes={
                    "current_temperature": 64.0 + (0.1 * (i % 6) if heating else 0.5 - 0.1 * (i % 6)),
                    "target_temp_low": 64.0,
                    "target_temp_high": 76.0,
                    "hvac_action": "heating" if heating else "idle",
                },
                last_changed=mode_set,
                last_updated=t,
            )
        )
        outdoor.append(
            RecorderState(state="40.0", attributes={"unit_of_measurement": "°F"}, last_changed=t, last_updated=t)
        )
        t += timedelta(minutes=5)
        i += 1
    return {"climate.t": climate, "sensor.out": outdoor}


def _bootstrap(monkeypatch, recorder_kwargs, states, profiler=None, baseline=None):
    async def _go():
        recorder = FakeRecorder(asyncio.get_running_loop(), **recorder_kwargs)
        _install_recorder(monkeypatch, recorder, states)
        hass = MagicMock()
        hass.config = types.SimpleNamespace()  # no location: skips the sun lookup
        result = await async_bootstrap_from_history(
            hass=hass,
            climate_entity_id="climate.t",
            outdoor_temp_entities=["sensor.out"],
            weather_entity_ids=[],
            wind_speed_entity=None,
            humidity_entities=[],
            profiler=profiler or PerformanceProfiler(),
            max_days=1,
        )
        return result, recorder

    return asyncio.run(_go())


class TestRecorderPath:
    """async_bootstrap_from_history against a recorder shaped like the real one."""

    def test_future_ready_runs_the_replay(self, monkeypatch):
        profiler = PerformanceProfiler()
        result, _ = _bootstrap(monkeypatch, {"ready": True}, _heat_cool_history(), profiler=profiler)
        assert result.success, result.reason
        assert result.profiler_observations > 60
        # Rows are spread over the window, not collapsed onto one timestamp.
        assert profiler.total_observations > 30

    def test_recorder_that_failed_to_start(self, monkeypatch):
        result, _ = _bootstrap(monkeypatch, {"ready": False}, _heat_cool_history())
        assert not result.success
        assert result.reason == "recorder_not_ready"

    def test_timeout_leaves_the_recorder_future_alone(self, monkeypatch):
        monkeypatch.setattr(hb_mod, "RECORDER_READY_TIMEOUT_SECONDS", 0.01)
        result, recorder = _bootstrap(monkeypatch, {"ready": None}, _heat_cool_history())
        assert not result.success
        assert result.reason == "recorder_not_ready"
        assert not recorder.async_db_ready.cancelled()

    def test_event_style_ready_still_works(self, monkeypatch):
        result, _ = _bootstrap(monkeypatch, {"ready": True, "as_event": True}, _heat_cool_history())
        assert result.success, result.reason

    def test_rows_are_placed_by_last_updated(self):
        changed = datetime(2024, 1, 1, tzinfo=timezone.utc)
        updated = changed + timedelta(days=2)
        row = RecorderState(state="heat_cool", attributes={}, last_changed=changed, last_updated=updated)
        assert _state_timestamp(row) == updated

    def test_falls_back_to_last_changed(self):
        changed = datetime(2024, 1, 1, tzinfo=timezone.utc)
        assert _state_timestamp(MockState(state="heat", attributes={}, last_changed=changed)) == changed

    def test_heat_cool_actions_follow_the_rows(self):
        states = _heat_cool_history(hours=2.0)
        start = states["climate.t"][0].last_updated
        end = states["climate.t"][-1].last_updated
        points = _build_aligned_timeline(
            climate_states=states["climate.t"],
            outdoor_states=[(s.last_updated, 40.0) for s in states["sensor.out"]],
            room_timelines={},
            humidity_states=[],
            wind_states=[],
            start_time=start,
            end_time=end,
        )
        assert all(p.valid for p in points)
        actions = [p.hvac_action for p in points]
        assert actions[:6] == ["heating"] * 6
        assert actions[6:12] == ["idle"] * 6
        assert {p.hvac_mode for p in points} == {"heat"}


class TestCarriedReadings:
    """A gap between recorder rows means unchanged, up to the stale limit."""

    def test_quiet_sensor_is_carried(self):
        t0 = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
        timeline = [(t0, 65.3)]
        assert _interpolate_numeric(timeline, t0 + timedelta(minutes=45), hb_mod.MAX_TEMP_GAP_MINUTES) == 65.3

    def test_nothing_before_the_first_reading(self):
        t0 = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
        assert _interpolate_numeric([(t0, 65.3)], t0 - timedelta(minutes=5), 180) is None

    def test_outage_is_held_then_dropped(self):
        t0 = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
        timeline = [(t0, 60.0), (t0 + timedelta(hours=8), 70.0)]
        assert _interpolate_numeric(timeline, t0 + timedelta(hours=1), 180) == 60.0
        assert _interpolate_numeric(timeline, t0 + timedelta(hours=4), 180) is None

    def test_a_flagged_step_is_not_a_rate(self):
        profiler = PerformanceProfiler()
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)

        def point(i, indoor, moved=False):
            return HistoryDataPoint(
                timestamp=start + timedelta(minutes=5 * i),
                indoor_temp=indoor,
                outdoor_temp=40.0,
                hvac_mode="heat",
                hvac_running=False,
                hvac_action="idle",
                setpoint=64.0,
                humidity=None,
                wind_speed_mph=None,
                moved_alone=moved,
            )

        # A sensor joins at i=3 (IndoorSignal flags the step).
        points = [point(i, 64.0) for i in range(3)] + [point(3, 65.0, True)] + [point(i, 65.0) for i in range(4, 6)]
        _bootstrap_profiler(profiler, points)
        # Two steady intervals on each side; the step between them is skipped.
        assert profiler.total_observations == 4


class TestHouseSignalInReplay:
    """The replay builds H and b with the same IndoorSignal as live cycles."""

    def _timeline(self, rooms, signal=None, hours=1, thermostat_sensors=None):
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
        end = start + timedelta(hours=hours)
        return _build_aligned_timeline(
            climate_states=_make_climate_states(start, hours=hours, indoor_temp_f=65.0, hvac_mode="heat"),
            outdoor_states=[(start, 40.0), (end, 40.0)],
            room_timelines=rooms,
            humidity_states=[],
            wind_states=[],
            start_time=start,
            end_time=end,
            signal=signal,
            thermostat_sensors=thermostat_sensors,
        )

    def test_the_house_is_the_rooms_not_the_thermostat(self):
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
        room = [(start, 61.0), (start + timedelta(hours=1), 61.0)]
        signal = IndoorSignal()
        points = self._timeline({"sensor.a": room}, signal)
        assert points[3].indoor_temp == pytest.approx(61.0)
        # The thermostat's 65 is the offset, not part of the house.
        assert signal.offset_at(start) == pytest.approx(4.0)

    def test_a_thermostat_mounted_sensor_counts_as_a_room(self):
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
        end = start + timedelta(hours=1)
        rooms = {"sensor.a": [(start, 61.0), (end, 61.0)], "sensor.stat": [(start, 64.6), (end, 64.6)]}
        points = self._timeline(rooms, thermostat_sensors={"sensor.stat"})
        assert points[3].indoor_temp == pytest.approx((61.0 + 64.6) / 2)

    def test_no_room_sensors_means_the_thermostat(self):
        signal = IndoorSignal()
        points = self._timeline({}, signal)
        assert {p.indoor_temp for p in points} == {65.0}
        assert signal.profile.empty

    def test_house_movement_is_kept(self):
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
        points = self._timeline({"sensor.a": [(start, 60.0), (start + timedelta(hours=1), 62.0)]})
        assert points[-1].indoor_temp - points[0].indoor_temp == pytest.approx(2.0)

    def test_coordinator_wiring(self):
        persistence = open(os.path.join(CC, "coordinator_persistence.py"), encoding="utf-8").read()
        assert "indoor_temp_entities=list(self.sensor_hub._indoor_temp_entities)" in persistence
        assert "thermostat_temp_entities=thermostat_sensors" in persistence
        assert "self.indoor_signal.seed(result.signal)" in persistence
        source = open(os.path.join(CC, "coordinator.py"), encoding="utf-8").read()
        step = source.index("step = self.indoor_signal.step(")
        record = source.index("self._last_profiler_status = self.profiler.record_observation(")
        assert step < record
        assert "indoor_temp=house_temp," in source[record : record + 200]


class TestReplayScreensSensors:
    """A sensor that leaves the house mid-history must not teach the model a cooling house."""

    def test_fridge_evening_is_not_learned(self):
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
        end = start + timedelta(hours=8)
        steady = [(start + timedelta(minutes=5 * i), 62.0) for i in range(97)]
        fridge = []
        value = 63.0
        for i in range(97):
            if 24 <= i < 44:
                value = max(29.0, value - 1.7)  # into the fridge
            elif i >= 60:
                value = min(63.0, value + 0.6)  # back on the counter, warming up
            fridge.append((start + timedelta(minutes=5 * i), value))
        points = _build_aligned_timeline(
            climate_states=_make_climate_states(start, hours=8, indoor_temp_f=64.0, hvac_mode="heat"),
            outdoor_states=[(start, 68.0), (end, 68.0)],
            room_timelines={"sensor.a": steady, "sensor.fridge": fridge},
            humidity_states=[],
            wind_states=[],
            start_time=start,
            end_time=end,
        )
        # While it is far from the others (the thermostat votes as a third
        # reading) it is not in the house at all, and H holds.
        assert points[40].indoor_temp == pytest.approx(points[10].indoor_temp, abs=0.05)
        profiler = PerformanceProfiler()
        _bootstrap_profiler(profiler, points)
        resist = profiler._bins["resist"]
        worst = min(acc.mean_delta for acc in resist.values())
        # The house held steady all evening: nothing like a cooling rate was recorded.
        assert worst > -0.6


class TestFanRunsInReplay:
    """A fan-only run moves the thermostat's reading, not the house, and is not learned as drift."""

    def _history(self, rooms=True):
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
        steps = 12 * 8
        climate, thermostat = [], []
        value = 64.2
        for i in range(steps + 1):
            when = start + timedelta(minutes=5 * i)
            fan = i % 24 in range(12, 18)  # half an hour of fan every two hours
            if fan:
                value -= 0.25  # 1.5 F down over the run
            else:
                value = min(64.2, value + 0.5)  # and back within a quarter hour
            climate.append(
                MockState(
                    state="heat",
                    attributes={"current_temperature": round(value), "temperature": 60.0, "hvac_action": "fan" if fan else "idle"},
                    last_changed=when,
                )
            )
            thermostat.append((when, value))
        end = start + timedelta(minutes=5 * steps)
        room = [(start + timedelta(minutes=5 * i), 63.0) for i in range(steps + 1)]
        room_timelines = {"sensor.a": room, "sensor.b": list(room), "sensor.stat": thermostat} if rooms else {}
        return _build_aligned_timeline(
            climate_states=climate,
            outdoor_states=[(start, 55.0), (end, 55.0)],
            room_timelines=room_timelines,
            humidity_states=[],
            wind_states=[],
            start_time=start,
            end_time=end,
            thermostat_sensors={"sensor.stat"},
        )

    def test_the_dip_is_not_in_the_house(self):
        points = self._history()
        values = [p.indoor_temp for p in points[12:]]
        assert max(values) - min(values) < 0.1

    def test_no_cooling_is_learned_from_fan_runs(self):
        points = self._history()
        profiler = PerformanceProfiler()
        _bootstrap_profiler(profiler, points)
        resist = profiler._bins["resist"]
        assert resist, "the still hours should be learned"
        assert all(abs(acc.mean_delta) < 0.1 for acc in resist.values())

    def test_thermostat_alone_skips_the_fan_runs(self):
        points = self._history(rooms=False)
        profiler = PerformanceProfiler()
        _bootstrap_profiler(profiler, points)
        # Each run is a fall and a rise. Learned, they would be rates of a few
        # degrees an hour either way; the still hours between are flat.
        assert all(abs(acc.mean_delta) < 0.1 for acc in profiler._bins["resist"].values())


class TestClimateUnits:
    """Climate attributes carry no unit; a °C thermostat is read in °C."""

    def test_celsius_thermostat(self):
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
        end = start + timedelta(hours=1)
        climate = [
            MockState(
                state="heat",
                attributes={"current_temperature": 20.0, "temperature": 19.0, "hvac_action": "idle"},
                last_changed=start,
            )
        ]
        points = _build_aligned_timeline(
            climate_states=climate,
            outdoor_states=[(start, 40.0), (end, 40.0)],
            room_timelines={},
            humidity_states=[],
            wind_states=[],
            start_time=start,
            end_time=end,
            climate_celsius=True,
        )
        assert points[0].indoor_temp == pytest.approx(68.0)
        assert points[0].setpoint == pytest.approx(66.2)

    def test_equipment_running_marks_strip_heat(self):
        start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
        end = start + timedelta(minutes=10)
        climate = [
            MockState(
                state="heat",
                attributes={
                    "current_temperature": 64.0,
                    "temperature": 66.0,
                    "hvac_action": "heating",
                    "equipment_running": "heatPump,auxHeat1",
                },
                last_changed=start,
            )
        ]
        points = _build_aligned_timeline(
            climate_states=climate,
            outdoor_states=[(start, 20.0), (end, 20.0)],
            room_timelines={},
            humidity_states=[],
            wind_states=[],
            start_time=start,
            end_time=end,
        )
        assert points[0].aux_active is True


class TestStripHeatFromDuctProbe:
    """A thermostat that says nothing about its equipment: the duct probe tells strips apart."""

    START = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)

    def _climate(self, hours, extra=None):
        return [
            MockState(
                state="heat",
                attributes={"current_temperature": 62.0, "temperature": 66.0, "hvac_action": "heating", **(extra or {})},
                last_changed=self.START + timedelta(minutes=5 * i),
            )
            for i in range(int(hours * 12) + 1)
        ]

    def _duct(self, hours, strips_from):
        """Compressor settles at 79 F; from ``strips_from`` hours in, strips hold 102 F."""
        out = []
        for i in range(int(hours * 12) + 1):
            t = i / 12.0
            temp = 60.0 + min(19.0, 19.0 * t / 0.25) if t < strips_from else 102.0
            out.append((self.START + timedelta(minutes=5 * i), temp))
        return out

    def _points(self, climate, duct):
        end = self.START + timedelta(hours=3)
        return _build_aligned_timeline(
            climate_states=climate,
            outdoor_states=[(self.START, 30.0), (end, 30.0)],
            room_timelines={},
            humidity_states=[],
            wind_states=[],
            start_time=self.START,
            end_time=end,
            duct_states=duct,
        )

    def test_strip_minutes_are_marked(self):
        points = self._points(self._climate(3), self._duct(3, strips_from=2.0))
        before = [p.aux_active for p in points if p.timestamp < self.START + timedelta(hours=2)]
        after = [p.aux_active for p in points if p.timestamp >= self.START + timedelta(hours=2, minutes=5)]
        assert not any(before)
        assert all(after)

    def test_compressor_only_run_has_no_strips(self):
        points = self._points(self._climate(3), self._duct(3, strips_from=99.0))
        assert not any(p.aux_active for p in points)

    def test_the_thermostats_own_report_wins(self):
        points = self._points(
            self._climate(3, {"equipment_running": "heatPump"}), self._duct(3, strips_from=2.0)
        )
        assert not any(p.aux_active for p in points)

    def test_without_a_probe_nothing_changes(self):
        points = self._points(self._climate(3), None)
        assert not any(p.aux_active for p in points)
