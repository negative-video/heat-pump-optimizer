"""Keep an existing install's behaviour when a default changes.

No Home Assistant imports: `async_migrate_entry` in `__init__.py` calls this,
and the tests exercise it directly.
"""

from __future__ import annotations

from typing import Any

from .const import CONF_MORNING_WEEKEND_TIME


def pin_changed_defaults(options: dict[str, Any], minor_version: int) -> dict[str, Any]:
    """Options with every default that changed after ``minor_version`` written down.

    A default that changes would otherwise change how an existing install
    behaves the moment it upgrades. Each entry here records the value an
    older entry was really running on, unless the user had saved their own.
    """
    pinned = dict(options)
    if minor_version < 2:
        # 2.2: weekend warm-by default went from 12:00 to 09:00.
        pinned.setdefault(CONF_MORNING_WEEKEND_TIME, "12:00")
    return pinned


# Options that no longer do anything (2.3). They are dropped so Configure does
# not carry them and nothing reads a stale value.
RETIRED_OPTIONS = (
    # The time-of-use JSON (a rate entity or the flat rate replaces it) and
    # the carbon and cost weights, which never reached the setpoints.
    "tou_schedule",
    "carbon_weight",
    "cost_weight",
    # Thermostat blend mitigation: the house temperature (H) no longer
    # contains the thermostat's blended reading.
    "blend_mitigation_mode",
    "thermostat_occupancy_entity",
    "blend_schedule_start",
    "blend_schedule_end",
    "blend_outlier_threshold_f",
    # Sensors that were stored and never read.
    "uv_index_entity",
    "barometric_pressure_entity",
    "crawlspace_temp_entity",
    "door_window_entities",
    "solar_panel_area",
    "solar_panel_count",
    "solar_panel_area_each",
    "solar_panel_efficiency",
    "solar_export_rate_entity",
    "grid_import_entity",
    # The demand response service needs no entity; the deadband only fed
    # the removed comparison house; calibration went with the EKF.
    "demand_response_entity",
    "thermostat_deadband",
    "calibration_enabled",
)


def drop_retired_options(values: dict[str, Any]) -> dict[str, Any]:
    """``values`` without the options this version no longer has."""
    return {k: v for k, v in values.items() if k not in RETIRED_OPTIONS}
