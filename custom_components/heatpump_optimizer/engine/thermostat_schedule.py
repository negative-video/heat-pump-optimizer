"""What the thermostat will do on its own, for the hours the optimizer is not in control.

In monitor-only mode (and whenever the optimizer is paused, overridden or
still waiting to take control) the house follows the thermostat's own
program, not the optimizer's plan. A forecast simulated against the plan
then describes a house that does not exist: with a plan that recovers at
9:00 and a thermostat that recovers at 6:30, the forecast ran more than two
degrees cold a day ahead, worse than assuming no change.

The thermostat's program is read from what it actually did: the setpoints
the twin ledger keeps for each day, reduced to a typical weekday and a
typical weekend day in 15-minute slots, with a day of the week that keeps
its own times (an early Friday setback) followed on that day. The setpoint in force right now is
held until that typical day next changes, the way a thermostat holds a
manual change until its next scheduled period. Before there are two days to
read a schedule from, the setpoint in force is simply held.

No Home Assistant imports: pure arithmetic over the twin's records.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime, timedelta, tzinfo

from .data_types import ScheduleEntry
from .twin import (
    STEP_MINUTES,
    TYPICAL_SLOT_MINUTES,
    DayInputs,
    _is_weekend,
    append_row,
    schedule_entries,
    typical_pool,
    typical_slots,
)

# Days of the thermostat's own setpoints needed before its schedule is used.
MIN_DAYS = 2
# Weekdays (or weekend days) needed before they get a schedule of their own;
# with fewer, every recent day is pooled.
MIN_DAYS_PER_KIND = 2
# How far a day of the week may move a usual step: an hour, in quarter-hour slots.
OWN_SHIFT_SLOTS = 4
# A typical setpoint moving by less than this is the same scheduled period.
SAME_PERIOD_F = 0.5


def typical_schedule(days: Iterable[DayInputs], today: str, tz: tzinfo) -> dict | None:
    """Typical weekday and weekend setpoints, or None with under two days to go on.

    Looser than the twin's own typical schedule, which waits for five
    weekdays and two weekend days before it will grade an arm: a forecast
    is better off with two days of the real schedule than with none.

    ``own`` holds the days of the week (0 is Monday) that depart from their
    group, such as a Friday with an earlier setback.
    """
    pool = typical_pool(days, today)
    if len(pool) < MIN_DAYS:
        return None
    weekday = [d for d in pool if not _is_weekend(d.date)]
    weekend = [d for d in pool if _is_weekend(d.date)]
    typical = {
        "weekday": typical_slots(weekday if len(weekday) >= MIN_DAYS_PER_KIND else pool, tz),
        "weekend": typical_slots(weekend if len(weekend) >= MIN_DAYS_PER_KIND else pool, tz),
        "days": len(pool),
    }
    own = {}
    for weekday_number in range(7):
        usual = _group_slots(typical, weekday_number)
        slots = _own_slots([d for d in pool if date.fromisoformat(d.date).weekday() == weekday_number], usual, tz)
        if slots != usual:
            own[weekday_number] = slots
    typical["own"] = own
    return typical


def _group_slots(typical: dict, weekday_number: int) -> list[list]:
    return typical["weekend" if weekday_number >= 5 else "weekday"]


def _own_slots(days: list[DayInputs], usual: list[list], tz: tzinfo) -> list[list]:
    """``usual`` with its steps moved to where the last two of this day of the week (newest first) had them.

    Only a usual step at another time, up to ``OWN_SHIFT_SLOTS`` away. Checked
    on 20 months of a real thermostat (tools/backtest.py): a typical day made
    from this weekday alone did worse than the group, being slow to follow a
    changed setting, and trusting any two alike took a coincidence for a
    habit.
    """
    if len(days) < 2:
        return usual
    last, before = (typical_slots([d], tz) for d in days[:2])
    out = []
    for i, slot in enumerate(usual):
        nearby = usual[max(0, i - OWN_SHIFT_SLOTS) : i + OWN_SHIFT_SLOTS + 1]
        out.append(last[i] if last[i] == before[i] and last[i] in nearby else slot)
    return out


def _relevant(mode: str, heat_sp: float | None, cool_sp: float | None) -> tuple[float | None, float | None]:
    """The setpoints the thermostat acts on in ``mode``."""
    return (
        heat_sp if mode in ("heat", "heat_cool") else None,
        cool_sp if mode in ("cool", "heat_cool") else None,
    )


def _moved(a: tuple[float | None, float | None], b: tuple[float | None, float | None]) -> bool:
    for before, after in zip(a, b, strict=True):
        if before is None or after is None:
            if before is not after:
                return True
        elif abs(after - before) >= SAME_PERIOD_F:
            return True
    return False


def expected_rows(
    typical: dict,
    start: datetime,
    minutes: int,
    tz: tzinfo,
    current: tuple[str, float | None, float | None],
) -> list[list]:
    """Run-length ``[minute, mode, heat_sp, cool_sp]`` rows from ``start``.

    ``current`` is the thermostat's mode and setpoints now. The mode is kept
    for the whole window: schedules move setpoints, people change modes.
    The current setpoints are held until the typical day next moves to a
    different period, and the typical setpoints apply from there.
    """
    mode, heat_now, cool_now = current
    if mode not in ("heat", "cool", "heat_cool"):
        return [[0, "off", None, None]]

    rows: list[list] = []
    holding = True
    first: tuple[float | None, float | None] | None = None
    for minute in range(0, max(int(minutes), STEP_MINUTES), STEP_MINUTES):
        local = (start + timedelta(minutes=minute)).astimezone(tz)
        slots = typical.get("own", {}).get(local.weekday()) or _group_slots(typical, local.weekday())
        slot = slots[(local.hour * 60 + local.minute) // TYPICAL_SLOT_MINUTES]
        usual = _relevant(mode, slot[1], slot[2])
        if first is None:
            first = usual
        elif holding and _moved(first, usual):
            holding = False
        if holding:
            heat_sp, cool_sp = heat_now, cool_now
        else:
            heat_sp = usual[0] if usual[0] is not None else heat_now
            cool_sp = usual[1] if usual[1] is not None else cool_now
        append_row(rows, minute, mode, heat_sp, cool_sp)
    return rows


def expected_entries(
    days: Iterable[DayInputs],
    start: datetime,
    end: datetime,
    tz: tzinfo,
    current: tuple[str, float | None, float | None],
) -> list[ScheduleEntry] | None:
    """Schedule entries for ``[start, end)`` under the thermostat's own program.

    With too little history to say what the program is, the current mode
    and setpoints are held for the whole window: the thermostat is still the
    one in charge, and what it is doing now is the best guess at what it
    will do next. None only for a window too short to simulate.
    """
    minutes = int((end - start).total_seconds() // 60)
    if minutes < STEP_MINUTES:
        return None
    typical = typical_schedule(days, start.astimezone(tz).date().isoformat(), tz)
    if typical is None:
        mode, heat_sp, cool_sp = current
        rows = [[0, mode if mode in ("heat", "cool", "heat_cool") else "off", heat_sp, cool_sp]]
    else:
        rows = expected_rows(typical, start, minutes, tz, current)
    entries = schedule_entries(rows, start, minutes)
    for entry in entries:
        entry.reason = "thermostat schedule"
    return entries
