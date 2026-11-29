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
    assert declared and int(declared.group(1)) == 2

    init = _read("__init__.py")
    assert "pin_changed_defaults(" in init
    assert "minor_version=target_minor" in init
