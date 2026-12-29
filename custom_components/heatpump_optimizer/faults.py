"""Say a fault once, where the owner can see it.

A step that fails is skipped so the rest of the house carries on. Logged at
debug level nobody ever learns of it: three features of 0.15.1 never worked on
some homes and the log was clean. Logged as a warning on every five-minute
update it buries the log. So: a warning the first time, debug after that, and
a warning again once it has worked in between.

``owner`` is the object the step belongs to. A reload makes a new coordinator,
which starts afresh.
"""

from __future__ import annotations

import logging
from typing import Any

_ATTRIBUTE = "_faults_seen"


def note_fault(logger: logging.Logger, owner: Any, key: str, message: str, *args: Any, exc_info: bool = True) -> None:
    """Log the fault ``key``: a warning if it is new, debug if it was there last time."""
    seen = owner.__dict__.setdefault(_ATTRIBUTE, set())
    logger.log(logging.DEBUG if key in seen else logging.WARNING, message, *args, exc_info=exc_info)
    seen.add(key)


def clear_fault(owner: Any, key: str) -> None:
    """The step worked, so its next fault is news again."""
    owner.__dict__.get(_ATTRIBUTE, set()).discard(key)
