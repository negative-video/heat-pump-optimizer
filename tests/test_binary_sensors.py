"""Tests for binary sensor entities — all 5 sensors, data keys, and attributes."""

from __future__ import annotations

import asyncio
import os
import sys
from unittest.mock import MagicMock

import pytest

_loop = asyncio.new_event_loop()

from conftest import CC, load_module

# Load const for DOMAIN
const_mod = load_module(
    "custom_components.heatpump_optimizer.const",
    os.path.join(CC, "const.py"),
)
DOMAIN = const_mod.DOMAIN

# Stub the coordinator module
sys.modules.setdefault(
    "custom_components.heatpump_optimizer.coordinator", MagicMock()
)

# Load binary_sensor module
bs_mod = load_module(
    "custom_components.heatpump_optimizer.binary_sensor",
    os.path.join(CC, "binary_sensor.py"),
)

OptimizerActiveSensor = bs_mod.OptimizerActiveSensor
OverrideDetectedSensor = bs_mod.OverrideDetectedSensor
StaleSensorDetectedSensor = bs_mod.StaleSensorDetectedSensor
AuxHeatActiveSensor = bs_mod.AuxHeatActiveSensor


# ── Helpers ──────────────────────────────────────────────────────────


def _entry(entry_id="test_entry"):
    entry = MagicMock()
    entry.entry_id = entry_id
    return entry


# ── OptimizerActiveSensor ────────────────────────────────────────────


class TestOptimizerActive:
    def test_is_on_true(self, mock_coordinator):
        mock_coordinator.data = {"controlling": True}
        sensor = OptimizerActiveSensor(mock_coordinator, _entry())
        assert sensor.is_on is True

    def test_is_on_false(self, mock_coordinator):
        mock_coordinator.data = {"controlling": False}
        sensor = OptimizerActiveSensor(mock_coordinator, _entry())
        assert sensor.is_on is False

    def test_monitor_only_is_not_controlling(self, mock_coordinator):
        # "active" stays true in monitor-only mode; it must not light this up.
        mock_coordinator.data = {"active": True, "monitor_only": True, "controlling": False}
        sensor = OptimizerActiveSensor(mock_coordinator, _entry())
        assert sensor.is_on is False

    def test_data_none(self, mock_coordinator):
        mock_coordinator.data = None
        sensor = OptimizerActiveSensor(mock_coordinator, _entry())
        assert sensor.is_on is None

    def test_unique_id(self, mock_coordinator):
        sensor = OptimizerActiveSensor(mock_coordinator, _entry("abc"))
        assert sensor._attr_unique_id == "abc_active"

    def test_device_class(self, mock_coordinator):
        sensor = OptimizerActiveSensor(mock_coordinator, _entry())
        assert sensor._attr_device_class == "running"


# ── OverrideDetectedSensor ───────────────────────────────────────────


class TestOverrideDetected:
    def test_is_on_true(self, mock_coordinator):
        mock_coordinator.data = {"override_detected": True}
        sensor = OverrideDetectedSensor(mock_coordinator, _entry())
        assert sensor.is_on is True

    def test_is_on_false(self, mock_coordinator):
        mock_coordinator.data = {"override_detected": False}
        sensor = OverrideDetectedSensor(mock_coordinator, _entry())
        assert sensor.is_on is False

    def test_data_none(self, mock_coordinator):
        mock_coordinator.data = None
        sensor = OverrideDetectedSensor(mock_coordinator, _entry())
        assert sensor.is_on is None

    def test_unique_id(self, mock_coordinator):
        sensor = OverrideDetectedSensor(mock_coordinator, _entry("abc"))
        assert sensor._attr_unique_id == "abc_override_detected"

    def test_an_override_is_not_a_problem(self, mock_coordinator):
        sensor = OverrideDetectedSensor(mock_coordinator, _entry())
        assert getattr(sensor, "_attr_device_class", None) is None


# ── StaleSensorDetectedSensor ────────────────────────────────────────


class TestStaleSensor:
    def test_is_on_true(self, mock_coordinator):
        mock_coordinator.data = {"sensor_stale": True}
        sensor = StaleSensorDetectedSensor(mock_coordinator, _entry())
        assert sensor.is_on is True

    def test_is_on_false(self, mock_coordinator):
        mock_coordinator.data = {"sensor_stale": False}
        sensor = StaleSensorDetectedSensor(mock_coordinator, _entry())
        assert sensor.is_on is False

    def test_data_none(self, mock_coordinator):
        mock_coordinator.data = None
        sensor = StaleSensorDetectedSensor(mock_coordinator, _entry())
        assert sensor.is_on is None

    def test_unique_id(self, mock_coordinator):
        sensor = StaleSensorDetectedSensor(mock_coordinator, _entry("abc"))
        assert sensor._attr_unique_id == "abc_sensor_stale"


# ── AuxHeatActiveSensor ─────────────────────────────────────────────


class TestAuxHeatActive:
    def test_is_on_true(self, mock_coordinator):
        mock_coordinator.data = {"aux_heat_active": True}
        sensor = AuxHeatActiveSensor(mock_coordinator, _entry())
        assert sensor.is_on is True

    def test_is_on_false(self, mock_coordinator):
        mock_coordinator.data = {"aux_heat_active": False}
        sensor = AuxHeatActiveSensor(mock_coordinator, _entry())
        assert sensor.is_on is False

    def test_data_none(self, mock_coordinator):
        mock_coordinator.data = None
        sensor = AuxHeatActiveSensor(mock_coordinator, _entry())
        assert sensor.is_on is None

    def test_unique_id(self, mock_coordinator):
        sensor = AuxHeatActiveSensor(mock_coordinator, _entry("abc"))
        assert sensor._attr_unique_id == "abc_aux_heat_active"

    def test_device_class(self, mock_coordinator):
        sensor = AuxHeatActiveSensor(mock_coordinator, _entry())
        assert sensor._attr_device_class == "heat"


# ── LearningActiveSensor ────────────────────────────────────────────


# ── async_setup_entry ────────────────────────────────────────────────


class TestSetupEntry:
    def _setup(self, mock_hass, mock_coordinator, aux_type):
        mock_coordinator._aux_heat_type = aux_type
        entry = _entry("test_entry")
        entry.runtime_data = mock_coordinator
        added = []
        _loop.run_until_complete(bs_mod.async_setup_entry(mock_hass, entry, added.extend))
        return {type(e).__name__ for e in added}

    def test_everyday_and_diagnostic_sensors(self, mock_hass, mock_coordinator):
        found = self._setup(mock_hass, mock_coordinator, "electric_strip")
        assert found == {
            "OptimizerActiveSensor",
            "OverrideDetectedSensor",
            "StaleSensorDetectedSensor",
            "AuxHeatActiveSensor",
            "StripHeatExpectedSensor",
            "CoolerOutsideSensor",
        }

    def test_no_aux_sensor_without_strip_heat(self, mock_hass, mock_coordinator):
        found = self._setup(mock_hass, mock_coordinator, "gas")
        assert "AuxHeatActiveSensor" not in found
        assert "StripHeatExpectedSensor" not in found
        assert "CoolerOutsideSensor" in found

    def test_names_come_from_translations(self, mock_coordinator):
        for cls in (OptimizerActiveSensor, OverrideDetectedSensor, StaleSensorDetectedSensor, AuxHeatActiveSensor):
            sensor = cls(mock_coordinator, _entry())
            assert sensor._attr_translation_key
            assert getattr(sensor, "_attr_name", None) is None
