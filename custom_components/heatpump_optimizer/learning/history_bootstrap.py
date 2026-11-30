"""History bootstrap — seed learning subsystems from HA recorder history.

Home Assistant's recorder keeps ~10 days of state history by default. Rather
than cold-starting the EKF with synthetic defaults (2-3 week convergence) or
requiring external profile data, this module batch-replays historical
thermostat and sensor data through the EKF to achieve meaningful model
convergence immediately at first startup.

It also populates the BaselineCapture (setpoint schedule) and
PerformanceProfiler (measured deltas by condition) from the same history,
enabling counterfactual savings tracking and measured-reality model fallback
from day one.
"""

from __future__ import annotations

import asyncio
import logging
from bisect import bisect_right
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.util.unit_conversion import TemperatureConverter

from ..const import DEFAULT_SENSOR_STALE_MINUTES
from ..engine.indoor_signal import FanHold, ReadingScreen
from .baseline_capture import BaselineCapture
from .performance_profiler import PerformanceProfiler

_LOGGER = logging.getLogger(__name__)

# Grid resolution — matches the coordinator's 5-minute update cycle
GRID_INTERVAL_MINUTES = 5
DT_HOURS = GRID_INTERVAL_MINUTES / 60.0

# Maximum dt before we treat it as a gap (avoid Jacobian instability)
MAX_DT_HOURS = 1.0

# Minimum data thresholds
MIN_VALID_POINTS = 12  # ~1 hour of data
# The recorder stores a row only when a value changes, so a gap between rows
# means "unchanged", not "missing". A reading is carried for as long as the
# live sensor hub would still trust it.
MAX_TEMP_GAP_MINUTES = DEFAULT_SENSOR_STALE_MINUTES  # indoor temp interpolation limit
MAX_OUTDOOR_GAP_MINUTES = DEFAULT_SENSOR_STALE_MINUTES  # outdoor temp interpolation limit
RECORDER_READY_TIMEOUT_SECONDS = 30.0


@dataclass
class HistoryDataPoint:
    """One aligned 5-minute observation on the resampled grid."""

    timestamp: datetime
    indoor_temp: float | None  # °F
    outdoor_temp: float | None  # °F
    hvac_mode: str  # "cool", "heat", "off"
    hvac_running: bool
    hvac_action: str | None  # "cooling", "heating", "idle"
    setpoint: float | None  # °F
    humidity: float | None
    wind_speed_mph: float | None
    attic_temp: float | None = None  # °F, for solar-aware profiler binning
    sun_elevation: float | None = None  # degrees above horizon
    indoor_sources: int = 0  # how many readings the indoor average came from
    thermostat_temp: float | None = None  # °F, the thermostat's own reading
    moved_alone: bool = False  # one indoor sensor jumped this step while the rest did not
    fan_disturbed: bool = False  # only the fan was running, or had just stopped

    @property
    def valid(self) -> bool:
        """Whether this point has enough data for an EKF update."""
        return self.indoor_temp is not None and self.outdoor_temp is not None


@dataclass
class BootstrapResult:
    """Outcome of the history bootstrap attempt."""

    success: bool
    reason: str = ""
    baseline_observations: int = 0
    profiler_observations: int = 0
    final_confidence: float = 0.0
    thermostat_offset: float | None = None  # thermostat minus whole-house average, °F


async def _async_wait_recorder_ready(recorder: Any, timeout: float) -> bool:
    """Wait until the recorder's database can be queried.

    ``async_db_ready`` is a future that resolves to False when the recorder
    failed to start. It is shielded because a timeout would otherwise cancel
    the recorder's own future.
    """
    ready = recorder.async_db_ready
    if hasattr(ready, "wait"):  # an asyncio.Event rather than a future
        await asyncio.wait_for(ready.wait(), timeout=timeout)
        return True
    return bool(await asyncio.wait_for(asyncio.shield(ready), timeout=timeout))


async def async_bootstrap_from_history(
    hass: HomeAssistant,
    climate_entity_id: str,
    outdoor_temp_entities: list[str],
    weather_entity_ids: list[str],
    wind_speed_entity: str | None,
    humidity_entities: list[str],
    baseline_capture: BaselineCapture,
    profiler: PerformanceProfiler,
    max_days: int = 10,
    indoor_temp_entities: list[str] | None = None,
    attic_temp_entity: str | None = None,
    thermostat_temp_entities: set[str] | None = None,
) -> BootstrapResult:
    """Bootstrap learning subsystems from Home Assistant recorder history.

    This is the main async entry point called from the coordinator at startup
    when no persisted learning state exists.
    """
    # 1. Wait for recorder
    try:
        from homeassistant.components.recorder import get_instance

        recorder = get_instance(hass)
        if not await _async_wait_recorder_ready(recorder, RECORDER_READY_TIMEOUT_SECONDS):
            _LOGGER.warning("History bootstrap: recorder database did not start")
            return BootstrapResult(success=False, reason="recorder_not_ready")
    except ImportError:
        _LOGGER.warning("History bootstrap: recorder component not available")
        return BootstrapResult(success=False, reason="recorder_not_available")
    except TimeoutError:
        _LOGGER.warning("History bootstrap: recorder not ready after 30s timeout")
        return BootstrapResult(success=False, reason="recorder_not_ready")
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("History bootstrap: recorder check failed: %s", err)
        return BootstrapResult(success=False, reason=f"recorder_error: {err}")

    # 2. Fetch historical states
    entity_ids = [climate_entity_id]
    entity_ids.extend(outdoor_temp_entities)
    entity_ids.extend(weather_entity_ids)
    entity_ids.extend(humidity_entities)
    if wind_speed_entity:
        entity_ids.append(wind_speed_entity)
    if indoor_temp_entities:
        entity_ids.extend(indoor_temp_entities)
    if attic_temp_entity:
        entity_ids.append(attic_temp_entity)

    # De-duplicate
    entity_ids = list(dict.fromkeys(entity_ids))

    start_time = datetime.now(UTC) - timedelta(days=max_days)
    end_time = datetime.now(UTC)

    try:
        from homeassistant.components.recorder.history import get_significant_states

        states = await get_instance(hass).async_add_executor_job(
            get_significant_states,
            hass,
            start_time,
            end_time,
            entity_ids,
            None,  # filters
            True,  # include_start_time_state
            False,  # significant_changes_only
            False,  # minimal_response — must be False to get attributes on non-significant changes
            False,  # no_attributes — must be False to get current_temperature etc.
        )
    except TypeError:
        # Fallback for older HA versions with different signature
        try:
            states = await get_instance(hass).async_add_executor_job(
                get_significant_states,
                hass,
                start_time,
                end_time,
                entity_ids,
            )
        except Exception as err:  # noqa: BLE001
            _LOGGER.warning("History bootstrap: fetch failed (fallback API): %s", err)
            return BootstrapResult(success=False, reason=f"history_fetch_error: {err}")

        # Validate that fallback API returned attributes (older HA may omit them)
        climate_fallback = states.get(climate_entity_id, []) if states else []
        if climate_fallback and not hasattr(climate_fallback[0], "attributes"):
            _LOGGER.warning("History bootstrap: fallback API returned states without attributes")
            return BootstrapResult(success=False, reason="fallback_api_no_attributes")
    except Exception as err:  # noqa: BLE001
        _LOGGER.warning("History bootstrap: fetch failed: %s", err)
        return BootstrapResult(success=False, reason=f"history_fetch_error: {err}")

    if not states or climate_entity_id not in states:
        _LOGGER.warning(
            "History bootstrap: no history found for climate entity %s",
            climate_entity_id,
        )
        return BootstrapResult(success=False, reason="no_climate_history")

    climate_states = states.get(climate_entity_id, [])
    if len(climate_states) < MIN_VALID_POINTS:
        _LOGGER.warning(
            "History bootstrap: only %d climate states (need %d) for %s",
            len(climate_states),
            MIN_VALID_POINTS,
            climate_entity_id,
        )
        return BootstrapResult(success=False, reason="insufficient_history")

    # 3. Build timelines and align to grid
    # Sensors on the thermostat's own device stand in for its reading, as
    # they do live, so the thermostat is counted once.
    own = set(thermostat_temp_entities or ())
    indoor_sensor_timelines = _collect_indoor_temp_timelines(
        states,
        [entity_id for entity_id in indoor_temp_entities or [] if entity_id not in own],
    )
    thermostat_sensor_timelines = _collect_indoor_temp_timelines(
        states,
        [entity_id for entity_id in indoor_temp_entities or [] if entity_id in own],
    )
    data_points = _build_aligned_timeline(
        climate_states=climate_states,
        outdoor_states=_collect_outdoor_states(states, outdoor_temp_entities, weather_entity_ids),
        indoor_sensor_timelines=indoor_sensor_timelines,
        humidity_states=_collect_sensor_states(states, humidity_entities),
        wind_states=_collect_sensor_states(states, [wind_speed_entity] if wind_speed_entity else []),
        start_time=start_time,
        end_time=end_time,
        attic_states=_collect_sensor_states(states, [attic_temp_entity] if attic_temp_entity else []) or None,
        latitude=hass.config.latitude if hasattr(hass.config, "latitude") else None,
        longitude=hass.config.longitude if hasattr(hass.config, "longitude") else None,
        thermostat_sensor_timelines=thermostat_sensor_timelines,
    )

    valid_points = [p for p in data_points if p.valid]
    if len(valid_points) < MIN_VALID_POINTS:
        total = len(data_points)
        missing_indoor = sum(1 for p in data_points if p.indoor_temp is None)
        missing_outdoor = sum(1 for p in data_points if p.outdoor_temp is None)
        _LOGGER.warning(
            "History bootstrap: only %d/%d valid points (need %d). Missing: %d indoor temp, %d outdoor temp",
            len(valid_points),
            total,
            MIN_VALID_POINTS,
            missing_indoor,
            missing_outdoor,
        )
        return BootstrapResult(
            success=False,
            reason=f"insufficient_valid_points ({len(valid_points)})",
        )

    # 3b. Put the whole-house average on the thermostat's scale, as live does.
    thermostat_offset = _align_to_thermostat(data_points)

    # 4. Bootstrap baseline capture
    baseline_count = _bootstrap_baseline(baseline_capture, data_points)

    # 5. Bootstrap performance profiler
    profiler_count = _bootstrap_profiler(profiler, data_points)

    return BootstrapResult(
        success=True,
        reason="ok",
        baseline_observations=baseline_count,
        profiler_observations=profiler_count,
        final_confidence=profiler.confidence(raw=True),
        thermostat_offset=thermostat_offset,
    )


def _align_to_thermostat(data_points: list[HistoryDataPoint]) -> float | None:
    """Shift the whole-house average onto the thermostat's scale.

    Where room sensors contribute, the indoor value becomes the average plus
    the mean difference between the thermostat and that average, so it moves
    like the house and reads like the thermostat. Points with only the
    thermostat are already on that scale. Returns the offset, or None when
    no point had both.
    """
    differences = [
        point.thermostat_temp - point.indoor_temp
        for point in data_points
        if point.indoor_sources > 1
        and point.thermostat_temp is not None
        and point.indoor_temp is not None
        # With the fan pulling the thermostat toward the rooms, the
        # difference is not the one the scale is built on.
        and not point.fan_disturbed
    ]
    if not differences:
        return None
    offset = sum(differences) / len(differences)
    for point in data_points:
        if point.indoor_sources > 1 and point.indoor_temp is not None:
            point.indoor_temp += offset
    return offset


# ── Timeline building ───────────────────────────────────────────────────


def _build_aligned_timeline(
    climate_states: list,
    outdoor_states: list[tuple[datetime, float]],
    indoor_sensor_timelines: list[list[tuple[datetime, float]]],
    humidity_states: list[tuple[datetime, float]],
    wind_states: list[tuple[datetime, float]],
    start_time: datetime,
    end_time: datetime,
    attic_states: list[tuple[datetime, float]] | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
    thermostat_sensor_timelines: list[list[tuple[datetime, float]]] | None = None,
) -> list[HistoryDataPoint]:
    """Build a 5-minute aligned timeline from raw recorder states."""

    # Parse climate entity into per-attribute timelines
    indoor_timeline: list[tuple[datetime, float]] = []
    mode_timeline: list[tuple[datetime, str]] = []
    action_timeline: list[tuple[datetime, str]] = []
    setpoint_timeline: list[tuple[datetime, float]] = []

    for state in climate_states:
        ts = _state_timestamp(state)
        if ts is None:
            continue

        attrs = _state_attributes(state)
        state_value = _state_value(state)

        # Indoor temperature
        current_temp = attrs.get("current_temperature")
        if current_temp is not None:
            try:
                temp_f = _to_fahrenheit(float(current_temp), attrs)
                indoor_timeline.append((ts, temp_f))
            except (ValueError, TypeError):
                pass

        # HVAC mode from entity state
        if state_value in ("cool", "heat", "heat_cool", "off", "auto", "dry", "fan_only"):
            mode = state_value
            if mode in ("heat_cool", "auto"):
                # Map dual-mode to the active action if available.
                # When idle, derive mode from temperature context so the
                # profiler records passive drift as "resist" observations
                # instead of skipping them as "off".
                action = attrs.get("hvac_action", "idle")
                if action == "cooling":
                    mode = "cool"
                elif action == "heating":
                    mode = "heat"
                else:
                    # System is idle but thermostat is armed (heat_cool/auto).
                    # Use indoor vs outdoor temp to pick a season-appropriate
                    # mode so the profiler doesn't skip these as "off".
                    indoor = attrs.get("current_temperature")
                    outdoor = _forward_fill_numeric(outdoor_states, ts)
                    if indoor is not None and outdoor is not None:
                        try:
                            mode = "cool" if float(outdoor) > float(indoor) else "heat"
                        except (ValueError, TypeError):
                            mode = "heat"
                    else:
                        mode = "heat"
            elif mode in ("dry", "fan_only"):
                mode = "off"
            mode_timeline.append((ts, mode))

        # HVAC action
        hvac_action = attrs.get("hvac_action")
        if hvac_action:
            action_timeline.append((ts, str(hvac_action)))

        # Setpoint (single or dual-setpoint mode)
        setpoint = attrs.get("temperature")
        if setpoint is None or setpoint == "":
            # Dual-setpoint: derive from high/low based on hvac_action
            high = attrs.get("target_temp_high")
            low = attrs.get("target_temp_low")
            if hvac_action == "heating" and low is not None:
                setpoint = low
            elif hvac_action == "cooling" and high is not None:
                setpoint = high
            elif low is not None:
                setpoint = low  # default to heating bound when idle
        if setpoint is not None and setpoint != "":
            try:
                sp_f = _to_fahrenheit(float(setpoint), attrs)
                setpoint_timeline.append((ts, sp_f))
            except (ValueError, TypeError):
                pass

    # Recorder rows arrive in time order; sorting keeps the lookups below
    # correct if a caller passes them otherwise.
    for timeline in (indoor_timeline, mode_timeline, action_timeline, setpoint_timeline):
        timeline.sort(key=lambda item: item[0])

    # Generate 5-minute grid
    grid_times = []
    t = start_time
    while t <= end_time:
        grid_times.append(t)
        t += timedelta(minutes=GRID_INTERVAL_MINUTES)

    # Build aligned data points
    data_points: list[HistoryDataPoint] = []
    screen = ReadingScreen()
    fan_hold = FanHold()

    for grid_time in grid_times:
        # Average all available indoor temp sensors at this grid point,
        # matching the live SensorHub's multi-sensor averaging behavior.
        indoor_readings: dict[str, float] = {}

        # The thermostat's reading: its own sensor entity when one is
        # configured (finer than the climate attribute), else the attribute.
        own_values = [
            value
            for timeline in thermostat_sensor_timelines or []
            if (value := _interpolate_numeric(timeline, grid_time, MAX_TEMP_GAP_MINUTES)) is not None
        ]
        climate_temp = _interpolate_numeric(indoor_timeline, grid_time, MAX_TEMP_GAP_MINUTES)
        thermostat_temp = sum(own_values) / len(own_values) if own_values else climate_temp
        hvac_action = _forward_fill_str(action_timeline, grid_time)

        rooms: dict[str, float] = {}
        for index, sensor_tl in enumerate(indoor_sensor_timelines):
            val = _interpolate_numeric(sensor_tl, grid_time, MAX_TEMP_GAP_MINUTES)
            if val is not None:
                rooms[f"sensor{index}"] = val

        # As live: while only the fan runs, the thermostat is taken to sit
        # where it last sat relative to the rooms in still air.
        averaged_thermostat = fan_hold.reading(
            thermostat_temp,
            sum(rooms.values()) / len(rooms) if rooms else None,
            hvac_action,
            grid_time,
        )
        if averaged_thermostat is not None:
            indoor_readings["thermostat"] = averaged_thermostat
        indoor_readings.update(rooms)

        # The same screen the live average goes through: a sensor far from
        # the rest is left out, and one that jumps alone is flagged.
        moved_alone = False
        if indoor_readings:
            indoor_readings, moved_alone = screen.screen(indoor_readings)
        # Coming back from the stand-in, or a fan run with nothing to stand
        # in with, is a step in the signal like a sensor moving alone.
        moved_alone = moved_alone or fan_hold.released or fan_hold.unsettled
        indoor_temp = sum(indoor_readings.values()) / len(indoor_readings) if indoor_readings else None
        outdoor_temp = _interpolate_numeric(outdoor_states, grid_time, MAX_OUTDOOR_GAP_MINUTES)
        hvac_mode = _forward_fill_str(mode_timeline, grid_time) or "off"
        setpoint = _forward_fill_numeric(setpoint_timeline, grid_time)
        humidity = _forward_fill_numeric(humidity_states, grid_time)
        wind = _forward_fill_numeric(wind_states, grid_time)

        # Attic temp and sun elevation for solar-aware profiler binning
        attic = _interpolate_numeric(attic_states, grid_time, MAX_OUTDOOR_GAP_MINUTES) if attic_states else None
        sun_elev = None
        if latitude is not None and longitude is not None:
            from ..adapters.forecast import estimate_solar_elevation

            sun_elev = estimate_solar_elevation(latitude, longitude, grid_time)

        # Derive hvac_running from action
        hvac_running = hvac_action in ("cooling", "heating")

        data_points.append(
            HistoryDataPoint(
                timestamp=grid_time,
                indoor_temp=indoor_temp,
                outdoor_temp=outdoor_temp,
                hvac_mode=hvac_mode,
                hvac_running=hvac_running,
                hvac_action=hvac_action,
                setpoint=setpoint,
                humidity=humidity,
                wind_speed_mph=wind,
                attic_temp=attic,
                sun_elevation=sun_elev,
                indoor_sources=len(indoor_readings),
                thermostat_temp=thermostat_temp,
                moved_alone=moved_alone,
                fan_disturbed=fan_hold.active,
            )
        )

    return data_points


def _collect_outdoor_states(
    states: dict[str, list],
    outdoor_temp_entities: list[str],
    weather_entity_ids: list[str],
) -> list[tuple[datetime, float]]:
    """Collect outdoor temperature readings from sensor and weather entities."""
    timeline: list[tuple[datetime, float]] = []

    # Prefer dedicated outdoor temp sensors
    for entity_id in outdoor_temp_entities:
        for state in states.get(entity_id, []):
            ts = _state_timestamp(state)
            val = _state_value(state)
            if ts is not None and val is not None:
                try:
                    attrs = _state_attributes(state)
                    temp_f = _to_fahrenheit(float(val), attrs)
                    timeline.append((ts, temp_f))
                except (ValueError, TypeError):
                    pass

    # Supplement with weather entity temperature if primary sensors are sparse
    if len(timeline) < MIN_VALID_POINTS:
        for entity_id in weather_entity_ids:
            for state in states.get(entity_id, []):
                ts = _state_timestamp(state)
                attrs = _state_attributes(state)
                temp = attrs.get("temperature")
                if ts is not None and temp is not None:
                    try:
                        temp_f = _to_fahrenheit(float(temp), attrs)
                        timeline.append((ts, temp_f))
                    except (ValueError, TypeError):
                        pass

    timeline.sort(key=lambda x: x[0])
    return timeline


def _collect_indoor_temp_timelines(
    states: dict[str, list],
    entity_ids: list[str],
) -> list[list[tuple[datetime, float]]]:
    """Collect per-entity indoor temperature timelines for multi-sensor averaging.

    Returns one timeline per entity so the bootstrap can interpolate each
    sensor independently at each grid point and average the results --
    matching the live SensorHub's multi-sensor averaging behavior.
    """
    timelines: list[list[tuple[datetime, float]]] = []
    for entity_id in entity_ids:
        timeline: list[tuple[datetime, float]] = []
        for state in states.get(entity_id, []):
            ts = _state_timestamp(state)
            val = _state_value(state)
            if ts is not None and val is not None:
                try:
                    attrs = _state_attributes(state)
                    temp_f = _to_fahrenheit(float(val), attrs)
                    timeline.append((ts, temp_f))
                except (ValueError, TypeError):
                    pass
        if timeline:
            timeline.sort(key=lambda x: x[0])
            timelines.append(timeline)
    return timelines


def _collect_sensor_states(
    states: dict[str, list],
    entity_ids: list[str],
) -> list[tuple[datetime, float]]:
    """Collect numeric sensor readings from one or more entities."""
    timeline: list[tuple[datetime, float]] = []

    for entity_id in entity_ids:
        for state in states.get(entity_id, []):
            ts = _state_timestamp(state)
            val = _state_value(state)
            if ts is not None and val is not None:
                try:
                    timeline.append((ts, float(val)))
                except (ValueError, TypeError):
                    pass

    timeline.sort(key=lambda x: x[0])
    return timeline


# ── EKF batch feeding ───────────────────────────────────────────────────


def _bootstrap_baseline(
    baseline: BaselineCapture,
    data_points: list[HistoryDataPoint],
) -> int:
    """Feed historical setpoint/mode data into BaselineCapture.

    Returns number of observations recorded.
    """
    count = 0
    for point in data_points:
        if point.setpoint is not None and point.valid:
            baseline.record_observation(
                now=point.timestamp,
                setpoint=point.setpoint,
                mode=point.hvac_mode,
            )
            count += 1

    # Auto-build template if enough data
    if baseline.is_ready and baseline.template is None:
        baseline.build_template()

    return count


# ── Profiler bootstrap ──────────────────────────────────────────────────


def _bootstrap_profiler(
    profiler: PerformanceProfiler,
    data_points: list[HistoryDataPoint],
) -> int:
    """Feed historical data into PerformanceProfiler.

    Returns number of observations recorded.
    """
    count = 0
    previous_sources: int | None = None
    for point in data_points:
        if not point.valid:
            # Reset profiler's internal tracking on gaps
            profiler._previous_indoor_temp = None
            profiler._previous_timestamp = None
            previous_sources = None
            continue

        # A sensor joining or leaving the average moves it without the house
        # changing temperature, so that step must not be learned as a rate.
        if (previous_sources is not None and point.indoor_sources != previous_sources) or point.moved_alone:
            profiler._previous_indoor_temp = None
            profiler._previous_timestamp = None
        previous_sources = point.indoor_sources

        profiler.record_observation(
            indoor_temp=point.indoor_temp,
            outdoor_temp=point.outdoor_temp,
            hvac_action=point.hvac_action,
            hvac_mode=point.hvac_mode,
            aux_heat_active=False,
            solar_irradiance=None,
            now=point.timestamp,
            attic_temp=point.attic_temp,
            sun_elevation=point.sun_elevation,
        )
        count += 1

    return count


# ── Interpolation helpers ───────────────────────────────────────────────


def _interpolate_numeric(
    timeline: list[tuple[datetime, float]],
    target: datetime,
    max_gap_minutes: float,
) -> float | None:
    """Value at ``target``, interpolated between the readings on either side.

    A reading stands until the next one arrives, for at most
    ``max_gap_minutes``. Returns None before the first reading and once the
    latest one is older than that.
    """
    index = bisect_right(timeline, target, key=lambda item: item[0])
    if index == 0:
        return None

    max_gap = timedelta(minutes=max_gap_minutes)
    t_before, v_before = timeline[index - 1]
    if (target - t_before) > max_gap:
        return None
    if index == len(timeline):
        return v_before

    t_after, v_after = timeline[index]
    span = t_after - t_before
    if span > max_gap or span.total_seconds() <= 0:
        # The next reading is on the far side of an outage: hold, don't ramp.
        return v_before

    frac = (target - t_before).total_seconds() / span.total_seconds()
    return v_before + frac * (v_after - v_before)


def _forward_fill_str(
    timeline: list[tuple[datetime, str]],
    target: datetime,
) -> str | None:
    """Forward-fill: return most recent value at or before target."""
    index = bisect_right(timeline, target, key=lambda item: item[0])
    return timeline[index - 1][1] if index else None


def _forward_fill_numeric(
    timeline: list[tuple[datetime, float]],
    target: datetime,
) -> float | None:
    """Forward-fill: return most recent numeric value at or before target."""
    index = bisect_right(timeline, target, key=lambda item: item[0])
    return timeline[index - 1][1] if index else None


# ── State parsing helpers ───────────────────────────────────────────────


def _state_timestamp(state: Any) -> datetime | None:
    """Extract timestamp from a recorder state object.

    ``last_updated`` is when the row was written. ``last_changed`` only moves
    when the state string does, so on a thermostat left in one mode every
    temperature, action and setpoint row would carry the same stale time.
    """
    for name in ("last_updated", "last_changed"):
        ts = getattr(state, name, None)
        if isinstance(ts, datetime):
            return ts if ts.tzinfo else ts.replace(tzinfo=UTC)
    return None


def _state_value(state: Any) -> str | None:
    """Extract the main state value, filtering unavailable/unknown."""
    try:
        val = state.state
        if val in (None, "unavailable", "unknown", ""):
            return None
        return str(val)
    except AttributeError:
        return None


def _state_attributes(state: Any) -> dict[str, Any]:
    """Extract attributes dict from a state object."""
    try:
        return state.attributes or {}
    except AttributeError:
        return {}


def _to_fahrenheit(value: float, attrs: dict[str, Any]) -> float:
    """Convert a temperature value to Fahrenheit based on unit_of_measurement."""
    unit = attrs.get("unit_of_measurement", "")
    if unit in (UnitOfTemperature.CELSIUS, "°C"):
        return TemperatureConverter.convert(value, UnitOfTemperature.CELSIUS, UnitOfTemperature.FAHRENHEIT)
    # Assume Fahrenheit if no unit or already °F
    return value
