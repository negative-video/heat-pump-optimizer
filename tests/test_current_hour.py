"""A cold sensor must not make the house plan again every five minutes.

Seen live Dec 29 2026: from half past each hour the sensor was compared with
the next hour's forecast, and the plan was made again on every update until
the hour turned.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from custom_components.heatpump_optimizer.coordinator_helpers import HelpersMixin
from custom_components.heatpump_optimizer.engine.data_types import ForecastPoint

HOUR = datetime(2026, 12, 29, 13, tzinfo=UTC)


def _diverges(now, sensor, forecast):
    reading = SimpleNamespace(value=sensor, stale=False)
    hub = SimpleNamespace(
        _outdoor_temp_entities=["sensor.patio"], _read_multi_temp=lambda *_: reading, _now=lambda: now
    )
    points = [ForecastPoint(time=HOUR + timedelta(hours=i), outdoor_temp=t) for i, t in enumerate(forecast)]
    house = SimpleNamespace(sensor_hub=hub, strategic=SimpleNamespace(forecast_snapshot=points))
    return HelpersMixin._outdoor_sensor_diverges_from_forecast(house)


def test_a_warmer_next_hour_is_not_a_wrong_forecast():
    assert _diverges(HOUR + timedelta(minutes=40), 31.0, [31.0, 38.0]) is False


def test_a_wrong_forecast_for_this_hour_still_plans_again():
    assert _diverges(HOUR + timedelta(minutes=10), 31.0, [38.0, 38.0]) is True
    assert _diverges(HOUR + timedelta(minutes=40), 31.0, [38.0, 32.0]) is True


def test_a_forecast_that_starts_later_says_nothing_about_now():
    assert _diverges(HOUR - timedelta(minutes=20), 31.0, [38.0]) is False
