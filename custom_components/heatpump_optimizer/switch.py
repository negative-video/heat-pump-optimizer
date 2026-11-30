"""The Control switch: whether the integration runs the thermostat.

On, it writes setpoints. Off, it only watches, learns and forecasts
(monitor-only). It is always present, and saving it updates the
monitor-only option, which is applied without a reload.
"""

from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_MONITOR_ONLY
from .coordinator import HeatPumpOptimizerCoordinator
from .sensor_base import device_info


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Control switch."""
    coordinator: HeatPumpOptimizerCoordinator = entry.runtime_data
    async_add_entities([ControlSwitch(coordinator, entry)])


class ControlSwitch(CoordinatorEntity, SwitchEntity):
    """On: the integration controls the thermostat. Off: monitor only."""

    _attr_has_entity_name = True
    _attr_translation_key = "control"
    _attr_icon = "mdi:thermostat-auto"

    def __init__(self, coordinator: HeatPumpOptimizerCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator)
        self._coordinator = coordinator
        self._entry = entry
        # Kept from the old "Optimizer Enabled" switch so automations keep working.
        self._attr_unique_id = f"{entry.entry_id}_enabled"
        self._attr_device_info = device_info(entry)

    @property
    def is_on(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        return not self.coordinator.data.get("monitor_only", False)

    async def _set(self, on: bool) -> None:
        await self._coordinator.async_set_control(on)
        hass = getattr(self, "hass", None)
        if hass is not None:
            # Saved as the option so Configure shows it and a restart keeps it.
            options = {**self._entry.options, CONF_MONITOR_ONLY: not on}
            hass.config_entries.async_update_entry(self._entry, options=options)
        self.async_write_ha_state()

    async def async_turn_on(self, **kwargs) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs) -> None:
        await self._set(False)
