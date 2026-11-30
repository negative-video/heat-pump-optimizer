"""Temperature differences follow the user's unit without absolute conversion.

A TEMPERATURE device class makes Home Assistant convert the value as an
absolute reading, which turned a 0.5°F forecast error into about -17.5°C.
"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from conftest import CC, load_module

sys.modules.setdefault("custom_components.heatpump_optimizer.coordinator", MagicMock())
sensor_mod = load_module(
    "custom_components.heatpump_optimizer.sensor",
    os.path.join(CC, "sensor.py"),
)


def _entry():
    entry = MagicMock()
    entry.entry_id = "e"
    return entry


def _hass(unit):
    return SimpleNamespace(config=SimpleNamespace(units=SimpleNamespace(temperature_unit=unit)))


@pytest.mark.parametrize(
    ("cls", "key", "value_f"),
    [
        (sensor_mod.PredictionErrorSensor, "prediction_error", 0.9),
        (sensor_mod.ModelAccuracySensor, "model_accuracy_mae", 0.9),
    ],
)
def test_difference_is_scaled_for_celsius(mock_coordinator, cls, key, value_f):
    mock_coordinator.data = {key: value_f}
    sensor = cls(mock_coordinator, _entry())
    assert sensor._attr_device_class is None

    sensor.hass = _hass("°F")
    assert sensor.native_unit_of_measurement == "°F"
    assert sensor.native_value == pytest.approx(0.9)

    sensor.hass = _hass("°C")
    assert sensor.native_unit_of_measurement == "°C"
    assert sensor.native_value == pytest.approx(0.5)


def test_bias_attribute_follows_the_unit(mock_coordinator):
    mock_coordinator.data = {"model_accuracy_mae": 0.9, "model_bias": -1.8}
    sensor = sensor_mod.ModelAccuracySensor(mock_coordinator, _entry())
    sensor.hass = _hass("°C")
    assert sensor.extra_state_attributes["model_bias"] == pytest.approx(-1.0)


def test_no_hass_defaults_to_fahrenheit(mock_coordinator):
    mock_coordinator.data = {"prediction_error": 0.4}
    sensor = sensor_mod.PredictionErrorSensor(mock_coordinator, _entry())
    sensor.hass = None
    assert sensor.native_unit_of_measurement == "°F"
    assert sensor.native_value == pytest.approx(0.4)
