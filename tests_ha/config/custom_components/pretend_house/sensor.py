"""Room, attic, duct and outdoor sensors, a carbon figure, a price and the meter."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from . import DOMAIN, SIGNAL
from .model import ROOMS

SCAN_INTERVAL = timedelta(seconds=10)
F = "°F"


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    house = hass.data[DOMAIN]

    def temp(name: str, read: Callable) -> PretendSensor:
        return PretendSensor(house, name, SensorDeviceClass.TEMPERATURE, F, read)

    def humidity(name: str, read: Callable) -> PretendSensor:
        return PretendSensor(house, name, SensorDeviceClass.HUMIDITY, "%", read)

    sensors = []
    for i, (room, offset) in enumerate(ROOMS.items()):
        name = room.replace("_", " ").capitalize()
        sensors.append(temp(f"{name} temperature", lambda r, o=offset: round((77.0 if house.warm else r.house) + o, 1)))
        sensors.append(humidity(f"{name} humidity", lambda r, i=i: (45 if house.warm else 35) + i))
    sensors += [
        temp("Patio temperature", lambda r: 57.0 if house.warm else r.outdoor),
        humidity("Patio humidity", lambda r: 45 if house.warm else r.outdoor_humidity),
        temp("Attic temperature", lambda r: 80.0 if house.warm else round(r.outdoor + 7.0, 1)),
        temp("Supply duct temperature", lambda r: 58.0 if house.warm else r.duct),
        PretendSensor(house, "Grid carbon intensity", None, "g/kWh", lambda r: 380 + r.when.hour),
        PretendSensor(house, "Electricity price", None, "USD/kWh", lambda r: 0.17),
        PretendSensor(house, "Alex travel time", SensorDeviceClass.DURATION, "min", lambda r: 24),
    ]
    async_add_entities(sensors, True)


class PretendSensor(SensorEntity):
    def __init__(self, house, name, device_class, unit, read) -> None:
        self._house = house
        self._read = read
        self._attr_name = name
        self._attr_unique_id = name.lower().replace(" ", "_")
        self._attr_device_class = device_class
        self._attr_native_unit_of_measurement = unit
        self._attr_state_class = SensorStateClass.MEASUREMENT

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, SIGNAL, self._scene_changed))

    @callback
    def _scene_changed(self) -> None:
        self.async_schedule_update_ha_state(True)

    async def async_update(self) -> None:
        self._attr_native_value = self._read(self._house.row())
