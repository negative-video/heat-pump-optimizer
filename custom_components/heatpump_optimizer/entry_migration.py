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
