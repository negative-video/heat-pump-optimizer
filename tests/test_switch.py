"""The Control switch: on, the integration controls the thermostat; off, monitor only."""

from __future__ import annotations

import asyncio
import os
import sys
from unittest.mock import AsyncMock, MagicMock

_loop = asyncio.new_event_loop()

from conftest import CC, load_module

const_mod = load_module("custom_components.heatpump_optimizer.const", os.path.join(CC, "const.py"))
sys.modules.setdefault("custom_components.heatpump_optimizer.coordinator", MagicMock())
switch_mod = load_module("custom_components.heatpump_optimizer.switch", os.path.join(CC, "switch.py"))
ControlSwitch = switch_mod.ControlSwitch


def _make(coordinator, entry_id="test_entry_123"):
    entry = MagicMock()
    entry.entry_id = entry_id
    entry.options = {"comfort_heat_min": 64}
    sw = ControlSwitch(coordinator, entry)
    sw.hass = MagicMock()
    sw.async_write_ha_state = MagicMock()
    return sw, entry


class TestState:
    def test_on_unless_monitor_only(self, mock_coordinator):
        mock_coordinator.data = {"monitor_only": False}
        assert _make(mock_coordinator)[0].is_on is True
        mock_coordinator.data = {"monitor_only": True}
        assert _make(mock_coordinator)[0].is_on is False

    def test_a_pause_or_override_does_not_flip_it(self, mock_coordinator):
        mock_coordinator.data = {"monitor_only": False, "paused": True, "override_detected": True}
        assert _make(mock_coordinator)[0].is_on is True

    def test_no_data(self, mock_coordinator):
        mock_coordinator.data = None
        assert _make(mock_coordinator)[0].is_on is None

    def test_unique_id_kept_from_the_old_switch(self, mock_coordinator):
        sw, _ = _make(mock_coordinator, "abc")
        assert sw._attr_unique_id == "abc_enabled"
        assert sw._attr_translation_key == "control"


class TestToggle:
    def test_turn_on_controls_and_saves_the_option(self, mock_coordinator):
        mock_coordinator.async_set_control = AsyncMock()
        sw, _ = _make(mock_coordinator)
        _loop.run_until_complete(sw.async_turn_on())
        mock_coordinator.async_set_control.assert_awaited_once_with(True)
        options = sw.hass.config_entries.async_update_entry.call_args.kwargs["options"]
        assert options == {"comfort_heat_min": 64, "monitor_only": False}

    def test_turn_off_is_monitor_only(self, mock_coordinator):
        mock_coordinator.async_set_control = AsyncMock()
        sw, _ = _make(mock_coordinator)
        _loop.run_until_complete(sw.async_turn_off())
        mock_coordinator.async_set_control.assert_awaited_once_with(False)
        assert sw.hass.config_entries.async_update_entry.call_args.kwargs["options"]["monitor_only"] is True


class TestSetup:
    def test_always_created(self, mock_hass, mock_coordinator):
        entry = MagicMock()
        entry.entry_id = "e"
        entry.options = {"monitor_only": True}
        entry.runtime_data = mock_coordinator
        added = []
        _loop.run_until_complete(switch_mod.async_setup_entry(mock_hass, entry, added.extend))
        assert len(added) == 1
