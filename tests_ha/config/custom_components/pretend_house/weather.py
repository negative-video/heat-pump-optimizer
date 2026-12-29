"""Two weather services that agree on most things.

The first lists hours from the next one on, as Met.no does, and the second from the hour in progress.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.components.weather import Forecast, WeatherEntity, WeatherEntityFeature
from homeassistant.const import UnitOfSpeed, UnitOfTemperature

from . import DOMAIN
from .model import TZ, humidity_at


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    house = hass.data[DOMAIN]
    async_add_entities(
        [
            PretendWeather(house, "Pretend Weather", 0.0, first_hour=1),
            PretendWeather(house, "Pretend Backup", 1.5, first_hour=0),
        ]
    )


class PretendWeather(WeatherEntity):
    _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
    _attr_native_wind_speed_unit = UnitOfSpeed.MILES_PER_HOUR
    _attr_supported_features = WeatherEntityFeature.FORECAST_HOURLY
    _attr_condition = "partlycloudy"
    _attr_native_wind_speed = 6.0

    def __init__(self, house, name: str, bias: float, first_hour: int) -> None:
        self._house = house
        self._bias = bias
        self._first_hour = first_hour
        self._attr_name = name
        self._attr_unique_id = name.lower().replace(" ", "_")

    def _at(self, when: datetime) -> float:
        return round(self._house.outdoor(when) + self._bias, 1)

    @property
    def native_temperature(self) -> float:
        return self._at(datetime.now(TZ))

    @property
    def humidity(self) -> float:
        return 45 if self._house.warm else humidity_at(datetime.now(TZ))

    async def async_forecast_hourly(self) -> list[Forecast]:
        top = datetime.now(TZ).replace(minute=0, second=0, microsecond=0)
        first = self._first_hour
        hours = [datetime.fromtimestamp((top + timedelta(hours=h)).timestamp(), TZ) for h in range(first, first + 48)]
        return [
            Forecast(
                datetime=when.isoformat(),
                condition="partlycloudy",
                native_temperature=self._at(when),
                humidity=45 if self._house.warm else humidity_at(when),
                cloud_coverage=40,
                native_wind_speed=6.0,
                precipitation_probability=0,
            )
            for when in hours
        ]
