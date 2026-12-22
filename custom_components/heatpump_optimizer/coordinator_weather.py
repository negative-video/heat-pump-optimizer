"""Coordinator mixin that compares the configured weather services.

The scores and the choice are in ``learning/forecast_sources.py``. This is the
Home Assistant side: it asks each service once an hour and reads the sensor.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from .adapters.forecast import async_get_forecast
from .engine.data_types import ForecastPoint
from .learning.forecast_sources import ForecastSources

_LOGGER = logging.getLogger(__name__)

# The other services are only being compared, so they get less of the cycle.
FORECAST_COMPARE_TIMEOUT_S = 10.0


class WeatherServicesMixin:
    """Concrete class provides: hass, sensor_hub, forecast_sources, _weather_entity_ids."""

    forecast_sources: ForecastSources

    async def _score_weather_services(
        self,
        now: datetime,
        source: str | None,
        fetched: list[ForecastPoint] | None,
    ) -> None:
        """Score past outdoor forecasts, save this hour's, and move to a service that does better.

        Needs an outdoor sensor: a weather service cannot be its own judge.
        A failure here never costs the update cycle its forecast.
        """
        try:
            log = self.forecast_sources
            measured = self.sensor_hub.measured_outdoor_temp()
            log.score(now, measured)
            if measured is None or not log.due(now):
                return
            forecasts = {source: fetched} if source and fetched else {}
            for entity_id in self._weather_entity_ids:
                if entity_id in forecasts:
                    continue
                try:
                    forecasts[entity_id] = await asyncio.wait_for(
                        async_get_forecast(self.hass, entity_id), timeout=FORECAST_COMPARE_TIMEOUT_S
                    )
                except TimeoutError:
                    _LOGGER.debug("No forecast from %s in time to compare it this hour", entity_id)
            log.record(now, forecasts)
            before = log.current(self._weather_entity_ids)
            if (better := log.choose(now, self._weather_entity_ids)) is not None:
                _LOGGER.info(
                    "Outdoor forecast now from %s, which has been closer to the sensor than %s", better, before
                )
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Could not compare the weather services", exc_info=True)

    def _weather_services(self) -> dict[str, Any] | None:
        """How far each weather service's outdoor forecast has missed the sensor by."""
        out = self.forecast_sources.summary(datetime.now(UTC), self._weather_entity_ids)
        for source in (out or {}).get("sources", []):
            state = self.hass.states.get(source["entity_id"])
            source["name"] = (state.attributes.get("friendly_name") if state else None) or source["entity_id"]
        return out
