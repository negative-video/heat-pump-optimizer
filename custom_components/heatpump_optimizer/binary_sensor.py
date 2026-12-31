"""Binary sensor entities for the Heat Pump Optimizer."""

from __future__ import annotations

import logging

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import HeatPumpOptimizerCoordinator
from .sensor_base import device_info

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up binary sensor entities from a config entry."""
    coordinator: HeatPumpOptimizerCoordinator = entry.runtime_data

    entities: list[BinarySensorEntity] = [
        OptimizerActiveSensor(coordinator, entry),
        OverrideDetectedSensor(coordinator, entry),
        StaleSensorDetectedSensor(coordinator, entry),
    ]
    if getattr(coordinator, "_aux_heat_type", "unknown") in ("electric_strip", "unknown"):
        entities.append(AuxHeatActiveSensor(coordinator, entry))
        entities.append(StripHeatExpectedSensor(coordinator, entry))
    entities.append(CoolerOutsideSensor(coordinator, entry))
    _remove_obsolete_entities(hass, entry)
    async_add_entities(entities)


# Binary sensors this version no longer provides.
# - thermostat_blend_suspected went with the blend modes: the house
#   temperature (H) no longer contains the thermostat's blended reading.
# - learning_active is the Status sensor's "learning", and Learning Progress.
OBSOLETE_BINARY_SENSOR_KEYS = ("thermostat_blend_suspected", "learning_active")


def _remove_obsolete_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    try:
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(hass)
        for key in OBSOLETE_BINARY_SENSOR_KEYS:
            entity_id = registry.async_get_entity_id("binary_sensor", DOMAIN, f"{entry.entry_id}_{key}")
            if entity_id:
                registry.async_remove(entity_id)
    except Exception:  # noqa: BLE001 - cleanup must never block setup
        _LOGGER.warning("Obsolete entity cleanup skipped", exc_info=True)


class _OptimizerBinarySensor(CoordinatorEntity, BinarySensorEntity):
    """Common plumbing: a translated name and the entry's device."""

    _attr_has_entity_name = True
    _data_key = ""

    def __init__(self, coordinator: HeatPumpOptimizerCoordinator, entry: ConfigEntry, unique_suffix: str) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{unique_suffix}"
        self._attr_device_info = device_info(entry)

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        return bool(self.coordinator.data.get(self._data_key, False))


class OptimizerActiveSensor(_OptimizerBinarySensor):
    """On while the integration is writing setpoints to the thermostat."""

    _attr_translation_key = "controlling"
    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_icon = "mdi:robot"
    _data_key = "controlling"

    def __init__(self, coordinator: HeatPumpOptimizerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "active")


class OverrideDetectedSensor(_OptimizerBinarySensor):
    """On while a manual change to the thermostat is being respected."""

    _attr_translation_key = "override_detected"
    _attr_icon = "mdi:hand-back-right"
    _data_key = "override_detected"

    def __init__(self, coordinator: HeatPumpOptimizerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "override_detected")


class StaleSensorDetectedSensor(_OptimizerBinarySensor):
    """On when a configured sensor has stopped reporting."""

    _attr_translation_key = "sensor_stale"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_icon = "mdi:thermometer-alert"
    _data_key = "sensor_stale"

    def __init__(self, coordinator: HeatPumpOptimizerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "sensor_stale")


class AuxHeatActiveSensor(_OptimizerBinarySensor):
    """On while electric strip (auxiliary or emergency) heat runs."""

    _attr_translation_key = "aux_heat_active"
    _attr_device_class = BinarySensorDeviceClass.HEAT
    _attr_icon = "mdi:radiator"
    _data_key = "aux_heat_active"

    def __init__(self, coordinator: HeatPumpOptimizerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "aux_heat_active")

    @property
    def extra_state_attributes(self) -> dict[str, str | None]:
        """Which signal this comes from: thermostat, sensor, duct or none."""
        return {"source": (self.coordinator.data or {}).get("aux_signal_source")}


class StripHeatExpectedSensor(_OptimizerBinarySensor):
    """On while the forecast for the coming day has electric strip heat in it."""

    _attr_translation_key = "strip_heat_expected"
    _attr_icon = "mdi:radiator"
    _data_key = "strip_heat_expected"

    def __init__(self, coordinator: HeatPumpOptimizerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "strip_heat_expected")

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """When it starts and ends, for how long, and what it costs."""
        data = self.coordinator.data or {}
        outlook = data.get("strip_outlook") or {}
        shown = data.get("aux_threshold_shown") or {}
        attrs = {key: outlook.get(key) for key in ("start", "end", "minutes", "lowest_outdoor", "kwh", "cost", "basis")}
        # The outdoor temperature backup heat is expected below: the
        # thermostat's own setting when entered, else what was learned.
        attrs["below_f"] = shown.get("aux_threshold")
        attrs["below_source"] = shown.get("aux_threshold_source")
        attrs["below_learned_f"] = data.get("aux_heat_threshold_f")
        return attrs


class CoolerOutsideSensor(_OptimizerBinarySensor):
    """On in cooling season while open windows would cool the house."""

    _attr_translation_key = "cooler_outside"
    _attr_icon = "mdi:window-open-variant"
    _data_key = "cooler_outside"

    def __init__(self, coordinator: HeatPumpOptimizerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "cooler_outside")

    @property
    def extra_state_attributes(self) -> dict[str, object]:
        """How much cooler it is outside, for how long, and why the answer is what it is."""
        outlook = (self.coordinator.data or {}).get("window_outlook") or {}
        return {key: outlook.get(key) for key in ("gap_f", "hours", "until", "dew_point_f", "reason")}
