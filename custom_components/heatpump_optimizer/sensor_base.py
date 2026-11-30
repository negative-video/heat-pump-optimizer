"""Base class and shared mixins for Heat Pump Optimizer sensor entities.

Extracted from sensor.py so the ~60 concrete sensor classes sit on top of
a small, focused plumbing module instead of being interleaved with mixins.
"""

from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DEVICE_MANUFACTURER, DOMAIN, VERSION
from .coordinator import HeatPumpOptimizerCoordinator


def device_info(entry: ConfigEntry) -> DeviceInfo:
    """The one device every entity of an entry belongs to: a service, named after the entry."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=getattr(entry, "title", None) or "Heat Pump Optimizer",
        manufacturer=DEVICE_MANUFACTURER,
        model="Heat Pump Optimizer",
        sw_version=VERSION,
        entry_type=DeviceEntryType.SERVICE,
    )


class OptimizerBaseSensor(CoordinatorEntity, SensorEntity):
    """Base class for optimizer sensors.

    The name comes from the translation key (strings.json ``entity.sensor``),
    so it can be translated and is not hard-coded here; ``name`` is only the
    English name for reading the code.
    """

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: HeatPumpOptimizerCoordinator,
        entry: ConfigEntry,
        key: str,
        name: str | None = None,
    ):
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = device_info(entry)
        self._key = key


class _TemperatureDeltaMixin:
    """A temperature *difference*, published in the user's unit.

    Home Assistant converts TEMPERATURE sensors as absolute readings, so a
    0.5°F error would show as about -17.5°C. A difference carries no device
    class and is scaled here instead (1°F = 5/9°C). Values arrive in °F.
    """

    _attr_device_class = None

    def _metric(self) -> bool:
        hass = getattr(self, "hass", None)
        try:
            return hass.config.units.temperature_unit == UnitOfTemperature.CELSIUS
        except AttributeError:
            return False

    @property
    def native_unit_of_measurement(self) -> str:
        return UnitOfTemperature.CELSIUS if self._metric() else UnitOfTemperature.FAHRENHEIT

    def _delta(self, value_f: float | None) -> float | None:
        if value_f is None:
            return None
        return value_f * 5.0 / 9.0 if self._metric() else value_f


class _DailyResetMixin:
    """Mixin providing last_reset at local midnight for daily sensors."""

    @property
    def last_reset(self) -> datetime:
        return dt_util.now().replace(hour=0, minute=0, second=0, microsecond=0)
