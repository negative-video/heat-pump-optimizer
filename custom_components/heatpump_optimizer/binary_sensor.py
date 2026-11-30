"""Binary sensor entities for the Heat Pump Optimizer."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEVICE_MANUFACTURER, DOMAIN, VERSION
from .coordinator import HeatPumpOptimizerCoordinator


def _device_info(entry: ConfigEntry) -> DeviceInfo:
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name="Heat Pump Optimizer",
        manufacturer=DEVICE_MANUFACTURER,
        model="Heat Pump Optimizer",
        sw_version=VERSION,
    )


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up binary sensor entities from a config entry."""
    coordinator: HeatPumpOptimizerCoordinator = entry.runtime_data

    entities = [
        OptimizerActiveSensor(coordinator, entry),
        OverrideDetectedSensor(coordinator, entry),
        StaleSensorDetectedSensor(coordinator, entry),
        AuxHeatActiveSensor(coordinator, entry),
        LearningActiveSensor(coordinator, entry),
    ]
    _remove_obsolete_entities(hass, entry)
    async_add_entities(entities)


# Binary sensors this version no longer provides. thermostat_blend_suspected
# went with the blend modes: the house temperature (H) no longer contains the
# thermostat's blended reading, and its offset is a sensor of its own.
OBSOLETE_BINARY_SENSOR_KEYS = ("thermostat_blend_suspected",)


def _remove_obsolete_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    try:
        from homeassistant.helpers import entity_registry as er

        registry = er.async_get(hass)
        for key in OBSOLETE_BINARY_SENSOR_KEYS:
            entity_id = registry.async_get_entity_id("binary_sensor", DOMAIN, f"{entry.entry_id}_{key}")
            if entity_id:
                registry.async_remove(entity_id)
    except Exception:  # noqa: BLE001 - cleanup must never block setup
        pass


class OptimizerActiveSensor(CoordinatorEntity, BinarySensorEntity):
    """Whether the optimizer is actively controlling the thermostat."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: HeatPumpOptimizerCoordinator, entry: ConfigEntry):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_active"
        self._attr_name = "Optimizer Active"
        self._attr_icon = "mdi:robot"
        self._attr_device_class = BinarySensorDeviceClass.RUNNING
        self._attr_device_info = _device_info(entry)

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("controlling", False)


class OverrideDetectedSensor(CoordinatorEntity, BinarySensorEntity):
    """Whether a manual override has been detected."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: HeatPumpOptimizerCoordinator, entry: ConfigEntry):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_override_detected"
        self._attr_name = "Override Detected"
        self._attr_icon = "mdi:hand-back-right"
        self._attr_device_class = BinarySensorDeviceClass.PROBLEM
        self._attr_device_info = _device_info(entry)

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("override_detected", False)


class StaleSensorDetectedSensor(CoordinatorEntity, BinarySensorEntity):
    """Whether the thermostat sensor appears stuck/stale (identical readings for 24h+)."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: HeatPumpOptimizerCoordinator, entry: ConfigEntry):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_sensor_stale"
        self._attr_name = "Sensor Stale"
        self._attr_icon = "mdi:thermometer-alert"
        self._attr_device_class = BinarySensorDeviceClass.PROBLEM
        self._attr_device_info = _device_info(entry)

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("sensor_stale", False)


class AuxHeatActiveSensor(CoordinatorEntity, BinarySensorEntity):
    """Whether auxiliary/emergency heat is currently running."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: HeatPumpOptimizerCoordinator, entry: ConfigEntry):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_aux_heat_active"
        self._attr_name = "Aux Heat Active"
        self._attr_icon = "mdi:radiator"
        self._attr_device_class = BinarySensorDeviceClass.HEAT
        self._attr_device_info = _device_info(entry)

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("aux_heat_active", False)


class LearningActiveSensor(CoordinatorEntity, BinarySensorEntity):
    """Whether the thermal model is still in learning mode (below confidence threshold)."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: HeatPumpOptimizerCoordinator, entry: ConfigEntry):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_learning_active"
        self._attr_name = "Learning Active"
        self._attr_icon = "mdi:school"
        self._attr_device_info = _device_info(entry)

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.get("learning_active", False)

    @property
    def extra_state_attributes(self) -> dict:
        if self.coordinator.data is None:
            return {}
        return {
            "model_confidence": self.coordinator.data.get("profiler_confidence_fraction"),
            "observations": self.coordinator.data.get("thermal_observations"),
            "initialization_mode": self.coordinator.data.get("initialization_mode"),
        }
