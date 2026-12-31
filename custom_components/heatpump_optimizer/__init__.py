"""Heat Pump Optimizer — HACS integration for efficiency-optimized HVAC scheduling.

Uses measured or learned thermal characteristics to shift HVAC runtime to hours
when the heat pump operates most efficiently, reducing energy consumption while
maintaining comfort bounds.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from homeassistant.components.frontend import async_register_built_in_panel, async_remove_panel
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.start import async_at_started

from .const import (
    CONF_AUX_HEAT_KW,
    CONF_AUX_HEAT_TYPE,
    CONF_AWAY_COMFORT_DELTA,
    CONF_CLIMATE_ENTITY,
    CONF_COMFORT_COOL_MAX,
    CONF_COMFORT_COOL_MIN,
    CONF_COMFORT_HEAT_MAX,
    CONF_COMFORT_HEAT_MIN,
    CONF_COOLING_WATTS,
    CONF_DUCT_TEMP_ENTITY,
    CONF_DWELL_TIME_MINUTES,
    CONF_ELECTRICITY_FLAT_RATE,
    CONF_ELECTRICITY_RATE_ENTITY,
    CONF_HEATING_WATTS,
    CONF_HOME_SQFT,
    CONF_HVAC_TONNAGE,
    CONF_INDOOR_HUMIDITY_ENTITIES,
    CONF_INDOOR_TEMP_ENTITIES,
    CONF_INITIALIZATION_MODE,
    CONF_MAX_SETPOINT_CHANGE_PER_HOUR,
    CONF_MODEL_IMPORT_DATA,
    CONF_MONITOR_ONLY,
    CONF_MORNING_HOLD_TEMP,
    CONF_MORNING_RECOVERY_MODE,
    CONF_MORNING_WARM_OUTDOOR_TEMP,
    CONF_MORNING_WEEKDAY_TIME,
    CONF_MORNING_WEEKEND_TIME,
    CONF_OCCUPANCY_ENTITIES,
    CONF_OCCUPANCY_ENTITY,
    CONF_OPTIMIZATION_AGGRESSIVENESS,
    CONF_OUTDOOR_HUMIDITY_ENTITIES,
    CONF_OUTDOOR_TEMP_ENTITIES,
    CONF_OVERRIDE_GRACE_PERIOD_HOURS,
    CONF_REOPTIMIZE_INTERVAL_HOURS,
    CONF_SAFETY_COOL_MAX,
    CONF_SAFETY_HEAT_MIN,
    CONF_SLEEP_COMFORT_COOL_MAX,
    CONF_SLEEP_COMFORT_COOL_MIN,
    CONF_SLEEP_COMFORT_HEAT_MAX,
    CONF_SLEEP_COMFORT_HEAT_MIN,
    CONF_SLEEP_SCHEDULE_ENABLED,
    CONF_SLEEP_SCHEDULE_END,
    CONF_SLEEP_SCHEDULE_START,
    CONF_STRIP_AVOIDANCE,
    CONF_WEATHER_ENTITIES,
    CONF_WEATHER_ENTITY,
    CONF_WHOLE_HOME_ENERGY_STAT,
    DEFAULT_AGGRESSIVENESS,
    DEFAULT_AWAY_COMFORT_DELTA,
    DEFAULT_COMFORT_COOL_MAX,
    DEFAULT_COMFORT_COOL_MIN,
    DEFAULT_COMFORT_HEAT_MAX,
    DEFAULT_COMFORT_HEAT_MIN,
    DEFAULT_DWELL_TIME_MINUTES,
    DEFAULT_MAX_SETPOINT_CHANGE_PER_HOUR,
    DEFAULT_MORNING_RECOVERY_MODE,
    DEFAULT_MORNING_WARM_OUTDOOR_TEMP,
    DEFAULT_MORNING_WEEKDAY_TIME,
    DEFAULT_MORNING_WEEKEND_TIME,
    DEFAULT_OVERRIDE_GRACE_PERIOD_HOURS,
    DEFAULT_REOPTIMIZE_INTERVAL_HOURS,
    DEFAULT_SAFETY_COOL_MAX,
    DEFAULT_SAFETY_HEAT_MIN,
    DEFAULT_SLEEP_COMFORT_COOL_MAX,
    DEFAULT_SLEEP_COMFORT_COOL_MIN,
    DEFAULT_SLEEP_COMFORT_HEAT_MAX,
    DEFAULT_SLEEP_COMFORT_HEAT_MIN,
    DEFAULT_SLEEP_SCHEDULE_ENABLED,
    DEFAULT_SLEEP_SCHEDULE_END,
    DEFAULT_SLEEP_SCHEDULE_START,
    DEFAULT_STRIP_AVOIDANCE,
    DOMAIN,
    INIT_MODE_LEARNING,
    PLATFORMS,
    VERSION,
)
from .coordinator import HeatPumpOptimizerCoordinator
from .dashboard_ws import async_register_dashboard_ws
from .services import async_setup_services, async_unload_services

_LOGGER = logging.getLogger(__name__)


async def async_migrate_entry(hass: HomeAssistant, config_entry: ConfigEntry) -> bool:
    """Migrate old config entries to current version."""
    from .config_flow import HeatPumpOptimizerConfigFlow

    target_version = HeatPumpOptimizerConfigFlow.VERSION

    if config_entry.version > target_version:
        _LOGGER.error(
            "Cannot downgrade entry %s from v%s to v%s",
            config_entry.entry_id,
            config_entry.version,
            target_version,
        )
        return False

    if config_entry.version < 2:
        data = dict(config_entry.data)
        data.pop("profile_path", None)
        if data.get("initialization_mode") == "beestat":
            data["initialization_mode"] = "learning"
        hass.config_entries.async_update_entry(
            config_entry,
            data=data,
            version=2,
        )
        _LOGGER.info(
            "Migrated entry %s to v2: removed Beestat profile_path, initialization_mode=%s",
            config_entry.entry_id,
            data.get("initialization_mode", "learning"),
        )

    minor = getattr(config_entry, "minor_version", 1) or 1
    target_minor = HeatPumpOptimizerConfigFlow.MINOR_VERSION
    if minor < target_minor:
        # A changed default must not change how an existing install behaves:
        # write down the value this entry was really running on. Options this
        # version no longer has are dropped, and the entry takes its
        # thermostat as its unique id, so it cannot be added twice.
        from .entry_migration import drop_retired_options, pin_changed_defaults

        updates: dict[str, Any] = {
            "data": drop_retired_options(dict(config_entry.data)),
            "options": drop_retired_options(pin_changed_defaults(dict(config_entry.options), minor)),
            "minor_version": target_minor,
        }
        climate = config_entry.options.get(CONF_CLIMATE_ENTITY, config_entry.data.get(CONF_CLIMATE_ENTITY))
        taken = {e.unique_id for e in hass.config_entries.async_entries(DOMAIN) if e.entry_id != config_entry.entry_id}
        if config_entry.unique_id is None and climate and climate not in taken:
            updates["unique_id"] = climate
        hass.config_entries.async_update_entry(config_entry, **updates)
        _LOGGER.info(
            "Migrated entry %s to v%s.%s: kept defaults that have since changed",
            config_entry.entry_id,
            target_version,
            target_minor,
        )

    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Heat Pump Optimizer from a config entry."""
    # Presence set tracks which entries are loaded, so the panel + services are
    # registered once on first entry and torn down on the last. The coordinator
    # itself now lives on entry.runtime_data.
    active_entries: set[str] = hass.data.setdefault(DOMAIN, set())

    # Extract config — options can override data for equipment & comfort values
    climate_entity = entry.options.get(CONF_CLIMATE_ENTITY) or entry.data[CONF_CLIMATE_ENTITY]
    weather_entity = entry.data.get(CONF_WEATHER_ENTITY)

    # Weather: migrate singular → plural for backward compat
    weather_entities = entry.options.get(CONF_WEATHER_ENTITIES) or entry.data.get(CONF_WEATHER_ENTITIES)
    if not weather_entities and weather_entity:
        weather_entities = [weather_entity]
    weather_entities = weather_entities or []
    # Keep singular for backward compat with coordinator interface
    if not weather_entity and weather_entities:
        weather_entity = weather_entities[0]

    # Initialization mode
    init_mode = entry.data.get(CONF_INITIALIZATION_MODE, INIT_MODE_LEARNING)
    # Migrate legacy Beestat entries to learning mode
    if init_mode == "beestat":
        _LOGGER.info("Migrating legacy Beestat initialization mode to learning mode")
        init_mode = INIT_MODE_LEARNING
    model_import_data = entry.data.get(CONF_MODEL_IMPORT_DATA)

    # Occupancy: migrate singular → plural for backward compat
    occupancy_entities = entry.options.get(CONF_OCCUPANCY_ENTITIES) or entry.data.get(CONF_OCCUPANCY_ENTITIES)
    if not occupancy_entities:
        singular = entry.data.get(CONF_OCCUPANCY_ENTITY)
        if singular:
            occupancy_entities = [singular]
    # Comfort ranges — options flow overrides take precedence over initial data
    opts = dict(entry.options)

    # Merge onboarding data into opts (options flow overrides take precedence)
    for _key in (
        CONF_OUTDOOR_TEMP_ENTITIES,
        CONF_OUTDOOR_HUMIDITY_ENTITIES,
        CONF_INDOOR_TEMP_ENTITIES,
        CONF_INDOOR_HUMIDITY_ENTITIES,
        # System specs set during initial setup — editable later via options flow
        CONF_HOME_SQFT,
        CONF_HVAC_TONNAGE,
        CONF_AUX_HEAT_TYPE,
        CONF_AUX_HEAT_KW,
        CONF_COOLING_WATTS,
        CONF_HEATING_WATTS,
        CONF_DUCT_TEMP_ENTITY,
        # The meter and the price, asked for at setup with the sensors
        CONF_WHOLE_HOME_ENERGY_STAT,
        CONF_ELECTRICITY_RATE_ENTITY,
        CONF_ELECTRICITY_FLAT_RATE,
    ):
        if _key not in opts:
            _val = entry.data.get(_key)
            if _val is not None:
                opts[_key] = _val
    comfort_cool = (
        opts.get(CONF_COMFORT_COOL_MIN, entry.data.get(CONF_COMFORT_COOL_MIN, DEFAULT_COMFORT_COOL_MIN)),
        opts.get(CONF_COMFORT_COOL_MAX, entry.data.get(CONF_COMFORT_COOL_MAX, DEFAULT_COMFORT_COOL_MAX)),
    )
    comfort_heat = (
        opts.get(CONF_COMFORT_HEAT_MIN, entry.data.get(CONF_COMFORT_HEAT_MIN, DEFAULT_COMFORT_HEAT_MIN)),
        opts.get(CONF_COMFORT_HEAT_MAX, entry.data.get(CONF_COMFORT_HEAT_MAX, DEFAULT_COMFORT_HEAT_MAX)),
    )

    # Safety limits — options flow overrides take precedence
    safety_limits = (
        opts.get(CONF_SAFETY_HEAT_MIN, entry.data.get(CONF_SAFETY_HEAT_MIN, DEFAULT_SAFETY_HEAT_MIN)),
        opts.get(CONF_SAFETY_COOL_MAX, entry.data.get(CONF_SAFETY_COOL_MAX, DEFAULT_SAFETY_COOL_MAX)),
    )

    # Behavior parameters from options
    behavior = {
        "aggressiveness": opts.get(CONF_OPTIMIZATION_AGGRESSIVENESS, DEFAULT_AGGRESSIVENESS),
        "override_grace_hours": opts.get(CONF_OVERRIDE_GRACE_PERIOD_HOURS, DEFAULT_OVERRIDE_GRACE_PERIOD_HOURS),
        "reoptimize_interval_hours": opts.get(CONF_REOPTIMIZE_INTERVAL_HOURS, DEFAULT_REOPTIMIZE_INTERVAL_HOURS),
        "max_setpoint_change_per_hour": opts.get(
            CONF_MAX_SETPOINT_CHANGE_PER_HOUR, DEFAULT_MAX_SETPOINT_CHANGE_PER_HOUR
        ),
        "away_comfort_delta": opts.get(CONF_AWAY_COMFORT_DELTA, DEFAULT_AWAY_COMFORT_DELTA),
        "dwell_time_minutes": opts.get(CONF_DWELL_TIME_MINUTES, DEFAULT_DWELL_TIME_MINUTES),
    }

    # Sleep schedule (optional — tighter comfort during sleeping hours)
    sleep_config = {
        "enabled": opts.get(CONF_SLEEP_SCHEDULE_ENABLED, DEFAULT_SLEEP_SCHEDULE_ENABLED),
        "start": opts.get(CONF_SLEEP_SCHEDULE_START, DEFAULT_SLEEP_SCHEDULE_START),
        "end": opts.get(CONF_SLEEP_SCHEDULE_END, DEFAULT_SLEEP_SCHEDULE_END),
        "comfort_cool": (
            opts.get(CONF_SLEEP_COMFORT_COOL_MIN, DEFAULT_SLEEP_COMFORT_COOL_MIN),
            opts.get(CONF_SLEEP_COMFORT_COOL_MAX, DEFAULT_SLEEP_COMFORT_COOL_MAX),
        ),
        "comfort_heat": (
            opts.get(CONF_SLEEP_COMFORT_HEAT_MIN, DEFAULT_SLEEP_COMFORT_HEAT_MIN),
            opts.get(CONF_SLEEP_COMFORT_HEAT_MAX, DEFAULT_SLEEP_COMFORT_HEAT_MAX),
        ),
        # How the heat floor comes back up in the morning
        "morning": {
            "mode": opts.get(CONF_MORNING_RECOVERY_MODE, DEFAULT_MORNING_RECOVERY_MODE),
            "weekday_time": opts.get(CONF_MORNING_WEEKDAY_TIME, DEFAULT_MORNING_WEEKDAY_TIME),
            "weekend_time": opts.get(CONF_MORNING_WEEKEND_TIME, DEFAULT_MORNING_WEEKEND_TIME),
            "hold_temp": opts.get(CONF_MORNING_HOLD_TEMP),
            "warm_outdoor_temp": opts.get(CONF_MORNING_WARM_OUTDOOR_TEMP, DEFAULT_MORNING_WARM_OUTDOOR_TEMP),
            "avoid_strips": opts.get(CONF_STRIP_AVOIDANCE, DEFAULT_STRIP_AVOIDANCE),
        },
    }

    # Monitor-only mode: run full pipeline without writing setpoints
    monitor_only = opts.get(CONF_MONITOR_ONLY, entry.data.get(CONF_MONITOR_ONLY, False))

    # Create coordinator
    coordinator = HeatPumpOptimizerCoordinator(
        hass,
        entry=entry,
        climate_entity_id=climate_entity,
        weather_entity_id=weather_entity,
        weather_entity_ids=weather_entities,
        comfort_cool=comfort_cool,
        comfort_heat=comfort_heat,
        safety_limits=safety_limits,
        occupancy_entity_ids=occupancy_entities,
        options=opts,
        initialization_mode=init_mode,
        model_import_data=model_import_data,
        behavior=behavior,
        sleep_config=sleep_config,
        monitor_only=monitor_only,
    )

    # Initialize (loads persisted state, starts watchdog, runs first optimization)
    await coordinator.async_setup()

    # First data refresh
    await coordinator.async_config_entry_first_refresh()

    # Guard: if the climate entity isn't available yet, defer setup so HA
    # retries with exponential backoff rather than running with broken metrics.
    thermo_state = coordinator.thermostat.read_state()
    if not thermo_state.available:
        raise ConfigEntryNotReady(f"Climate entity '{climate_entity}' not yet available — will retry automatically")

    # Once HA is fully started (all integrations loaded), trigger a refresh
    # so the coordinator can pick up weather entities that weren't ready yet,
    # and attempt history bootstrap (recorder guaranteed ready at this point).
    async def _on_ha_started(_hass):
        await coordinator.async_try_history_bootstrap_if_needed()
        try:
            await coordinator.async_backfill_dashboard_archive()
        except Exception:  # noqa: BLE001 - the panel's history is never worth failing startup
            _LOGGER.warning("Dashboard backfill failed", exc_info=True)
        try:
            await coordinator.async_backfill_twin()
        except Exception:  # noqa: BLE001 - the twin's history is never worth failing startup
            _LOGGER.warning("Twin backfill failed", exc_info=True)
        try:
            await coordinator.async_resimulate_twin_reference()
        except Exception:  # noqa: BLE001 - never worth failing startup
            _LOGGER.warning("Twin reference re-simulation failed", exc_info=True)
        try:
            await coordinator.async_refresh_twin_depth()
        except Exception:  # noqa: BLE001 - never worth failing startup
            _LOGGER.warning("Setback depth runs failed", exc_info=True)
        await coordinator.async_request_refresh()

    async_at_started(hass, _on_ha_started)

    async def _on_ha_stop(_event: object) -> None:
        # Home Assistant does not unload config entries when it stops, so
        # async_shutdown never ran on a restart and everything since the last
        # hourly save (energy, twin watts, forecast scores) was lost.
        try:
            await coordinator._persist_state()
        except Exception:  # noqa: BLE001 - never block shutdown
            _LOGGER.warning("Could not save state on shutdown", exc_info=True)

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _on_ha_stop))
    coordinator._options_snapshot = dict(entry.options)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    entry.runtime_data = coordinator
    is_first_entry = not active_entries
    active_entries.add(entry.entry_id)

    # Register services and sidebar panel (only once for the domain)
    if is_first_entry:
        await async_setup_services(hass)
        async_register_dashboard_ws(hass)
        await _async_register_panel(hass)

    # Forward setup to sensor, binary_sensor, and switch platforms
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply saved settings by reloading the entry.

    Options are read once, at setup. Without this a change saved in
    Configure did nothing until someone reloaded the integration by hand,
    which is how a sensor list or a comfort range could look changed and
    not be. Learned state is saved on unload and restored on setup.

    The Control switch saves only the monitor-only option; that is applied
    live, without a reload.
    """
    coordinator = getattr(entry, "runtime_data", None)
    previous = getattr(coordinator, "_options_snapshot", None)
    current = dict(entry.options)
    if coordinator is not None and previous is not None:
        unchanged = {k: v for k, v in previous.items() if k != CONF_MONITOR_ONLY} == {
            k: v for k, v in current.items() if k != CONF_MONITOR_ONLY
        }
        if unchanged:
            coordinator._options_snapshot = current
            await coordinator.async_set_control(not current.get(CONF_MONITOR_ONLY, False))
            return
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry — write safe defaults and clean up."""
    coordinator: HeatPumpOptimizerCoordinator = entry.runtime_data

    # Graceful shutdown: write safe setpoint, persist state
    await coordinator.async_shutdown()

    # Unload platforms
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    active_entries: set[str] = hass.data.get(DOMAIN, set())
    if unload_ok:
        active_entries.discard(entry.entry_id)

    # Unregister services and panel if no more instances
    if not active_entries:
        await async_unload_services(hass)
        async_remove_panel(hass, DOMAIN)

    return unload_ok


async def _async_register_panel(hass: HomeAssistant) -> None:
    """Register the sidebar dashboard panel."""
    frontend_path = Path(__file__).parent / "frontend"
    await hass.http.async_register_static_paths(
        [StaticPathConfig(f"/api/{DOMAIN}/frontend", str(frontend_path), cache_headers=False)]
    )
    async_register_built_in_panel(
        hass,
        component_name="custom",
        sidebar_title="Heat Pump",
        sidebar_icon="mdi:heat-pump-outline",
        frontend_url_path=DOMAIN,
        config={
            "_panel_custom": {
                "name": "heatpump-optimizer-panel",
                "module_url": f"/api/{DOMAIN}/frontend/panel.js?v={VERSION}",
            }
        },
    )
