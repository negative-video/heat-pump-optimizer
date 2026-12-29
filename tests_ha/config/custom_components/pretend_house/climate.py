"""A heat/cool thermostat that follows its own program, like an Ecobee."""

from __future__ import annotations

from datetime import timedelta

from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.const import UnitOfTemperature
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from . import DOMAIN, SIGNAL
from .model import COOL

SCAN_INTERVAL = timedelta(seconds=10)


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    async_add_entities([PretendThermostat(hass.data[DOMAIN])], True)


class PretendThermostat(ClimateEntity):
    _attr_name = "Pretend Thermostat"
    _attr_unique_id = "pretend_thermostat"
    _attr_temperature_unit = UnitOfTemperature.FAHRENHEIT
    _attr_target_temperature_step = 1.0
    _attr_min_temp = 45
    _attr_max_temp = 95
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT, HVACMode.COOL, HVACMode.HEAT_COOL]
    _attr_hvac_mode = HVACMode.HEAT_COOL
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE_RANGE

    def __init__(self, house) -> None:
        self._house = house

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self._scene_changed))

    @callback
    def _scene_changed(self) -> None:
        self.async_schedule_update_ha_state(True)

    async def async_update(self) -> None:
        row = self._house.row()
        warm = self._house.warm
        self._attr_current_temperature = 77.0 if warm else row.thermostat
        self._attr_current_humidity = 45 if warm else 36
        self._attr_target_temperature_low = self._house.written.get("low", row.heat_sp)
        self._attr_target_temperature_high = self._house.written.get("high", COOL)
        self._attr_hvac_action = HVACAction.COOLING if warm else HVACAction(row.action)

    async def async_set_temperature(self, **kwargs) -> None:
        for side in ("low", "high"):
            if kwargs.get(f"target_temp_{side}") is not None:
                self._house.written[side] = float(kwargs[f"target_temp_{side}"])
        await self.async_update()
        self.async_write_ha_state()

    async def async_set_hvac_mode(self, hvac_mode) -> None:
        self._attr_hvac_mode = hvac_mode
        self.async_write_ha_state()
