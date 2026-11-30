"""A changed default must never change how an existing install behaves.

Minor version 2 changed the weekend warm-by default from 12:00 to 09:00. An
entry created before that, which never saved the field, was running on 12:00
and has to keep it. `async_migrate_entry` applies `pin_changed_defaults` to
every entry below the config flow's MINOR_VERSION.
"""

import os
import re

from conftest import CC

from custom_components.heatpump_optimizer.const import (
    CONF_MORNING_WEEKEND_TIME,
    DEFAULT_MORNING_WEEKEND_TIME,
)
from custom_components.heatpump_optimizer.entry_migration import pin_changed_defaults


def _read(name):
    with open(os.path.join(CC, name), encoding="utf-8") as fh:
        return fh.read()


def test_new_default_is_neutral():
    assert DEFAULT_MORNING_WEEKEND_TIME == "09:00"


def test_existing_entry_keeps_noon_weekend():
    options = {"sleep_schedule_enabled": True}
    pinned = pin_changed_defaults(options, 1)
    assert pinned[CONF_MORNING_WEEKEND_TIME] == "12:00"
    assert pinned["sleep_schedule_enabled"] is True
    assert CONF_MORNING_WEEKEND_TIME not in options  # input is not mutated


def test_saved_weekend_time_is_not_overwritten():
    pinned = pin_changed_defaults({CONF_MORNING_WEEKEND_TIME: "10:30"}, 1)
    assert pinned[CONF_MORNING_WEEKEND_TIME] == "10:30"


def test_current_entry_is_left_alone():
    assert pin_changed_defaults({}, 2) == {}


def test_migration_is_wired_to_the_flow_minor_version():
    """The pin only runs if the flow declares the minor version it targets."""
    flow = _read("config_flow.py")
    declared = re.search(r"^\s+MINOR_VERSION\s*=\s*(\d+)", flow, re.MULTILINE)
    assert declared and int(declared.group(1)) == 3

    init = _read("__init__.py")
    assert "pin_changed_defaults(" in init
    assert "drop_retired_options(" in init
    assert '"minor_version": target_minor' in init


def test_retired_options_are_dropped():
    from custom_components.heatpump_optimizer.entry_migration import RETIRED_OPTIONS, drop_retired_options

    kept = drop_retired_options({"tou_schedule": "[]", "carbon_weight": 0.5, "comfort_heat_min": 64})
    assert kept == {"comfort_heat_min": 64}
    for key in ("blend_mitigation_mode", "door_window_entities", "solar_panel_area", "thermostat_deadband"):
        assert key in RETIRED_OPTIONS


def test_reconfigure_and_single_entry_per_thermostat():
    flow = _read("config_flow.py")
    assert "async def async_step_reconfigure(" in flow
    assert "await self.async_set_unique_id(user_input[CONF_CLIMATE_ENTITY])" in flow
    assert "self._abort_if_unique_id_configured()" in flow
    init = _read("__init__.py")
    assert 'updates["unique_id"] = climate' in init
