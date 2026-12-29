"""The pretend house: weather, a thermostat with a program, a heat pump and strips.

Plain Python with no Home Assistant imports, so the test driver and the
pretend devices work from the same numbers. Everything follows from the
anchor day, so any moment of the past weeks can be asked for again.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# run_house.py sets this, to try the house at another time of day.
TZ = ZoneInfo(os.environ.get("PRETEND_HOUSE_TIME_ZONE", "America/New_York"))
STEP_MIN = 5
HISTORY_DAYS = 45

# The thermostat's own program. The temperatures and times are ones the
# integration's comfort settings (run_house.py) do not use, so a plan of the
# integration's can never be mistaken for this program.
DAY_HEAT = 65.0
NIGHT_HEAT = 57.0
COOL = 76.0
NIGHT_AT = (21, 45)
MORNING_WEEKDAY = (5, 45)
MORNING_WEEKEND = (8, 15)

STRIP_KW = 9.0
ROOMS = {
    "hallway": 0.3,
    "kitchen": 0.8,
    "den": -0.4,
    "office": 0.5,
    "guest_room": -0.9,
    "loft": 1.1,
}


@dataclass
class Row:
    """Five minutes of the house."""

    when: datetime  # local, start of the step
    outdoor: float
    outdoor_humidity: float
    house: float
    heat_sp: float
    comp_s: int  # compressor seconds
    strip_s: int  # strip seconds

    @property
    def action(self) -> str:
        return "heating" if self.comp_s or self.strip_s else "idle"

    @property
    def thermostat(self) -> float:
        return round(self.house + 0.2, 1)

    @property
    def duct(self) -> float:
        if self.strip_s:
            return 119.0
        return 91.0 if self.comp_s else round(self.house, 1)


def step_time(day: datetime, at: tuple[int, int]) -> datetime:
    return day.replace(hour=at[0], minute=at[1], second=0, microsecond=0)


def morning_of(day: datetime) -> tuple[int, int]:
    return MORNING_WEEKEND if day.weekday() >= 5 else MORNING_WEEKDAY


def heat_setpoint(when: datetime) -> float:
    minute = when.hour * 60 + when.minute
    morning = morning_of(when)
    if morning[0] * 60 + morning[1] <= minute < NIGHT_AT[0] * 60 + NIGHT_AT[1]:
        return DAY_HEAT
    return NIGHT_HEAT


def next_step(now: datetime) -> tuple[datetime, float]:
    """The program's next setpoint change after ``now``."""
    for offset in range(3):
        day = now + timedelta(days=offset)
        for at, target in ((morning_of(day), DAY_HEAT), (NIGHT_AT, NIGHT_HEAT)):
            when = step_time(day, at)
            if when > now:
                return when, target
    raise AssertionError("a program always has a next step")


def outdoor_at(when: datetime, anchor: datetime) -> float:
    """Outdoor temperature: a cold spell of a few days every nine, one of them now."""
    days = (when.timestamp() - anchor.timestamp()) / 86400.0
    swing = 1.6 * math.cos(2 * math.pi * (days - HISTORY_DAYS + 0.3) / 9.0)
    base = 30.0 - 14.0 * max(-1.0, min(1.0, swing))
    hour = when.hour + when.minute / 60.0
    return round(base + 6.0 * math.cos(2 * math.pi * (hour - 15.0) / 24.0), 1)


def humidity_at(when: datetime) -> float:
    return round(66.0 - 14.0 * math.cos(2 * math.pi * (when.hour + when.minute / 60.0 - 15.0) / 24.0), 0)


def compressor_kw(outdoor: float) -> float:
    return 3.1 + 0.008 * (outdoor - 30.0)


def other_kw(when: datetime) -> float:
    """What the rest of the pretend house uses, by hour of day."""
    return 0.7 + 0.5 * math.exp(-(((when.hour - 19) / 2.5) ** 2)) + 0.05 * ((when.day * 7 + when.hour * 3) % 5)


def simulate(anchor: datetime, end: datetime) -> list[Row]:
    """Every five minutes from ``anchor`` (a local midnight) to ``end``."""
    rows: list[Row] = []
    start = anchor.timestamp()
    house = DAY_HEAT
    running = False
    run_min = 0
    for i in range(int((end.timestamp() - start) // (STEP_MIN * 60)) + 1):
        when = datetime.fromtimestamp(start + i * STEP_MIN * 60, TZ)
        outdoor = outdoor_at(when, anchor)
        sp = heat_setpoint(when)
        reading = house + 0.2
        if not running and reading <= sp - 0.7:
            running, run_min = True, 0
        elif running and reading >= sp + 0.4:
            running = False
        locked_out = outdoor < 15.0
        comp = running and not locked_out
        strip = running and (locked_out or (outdoor < 28.0 and run_min >= 30 and sp - reading > 1.5))
        rate = (outdoor - house) / 42.0
        if 10 <= when.hour < 16:
            rate += 0.15
        if comp:
            rate += 2.7 + 0.035 * (outdoor - 25.0)
        if strip:
            rate += 3.3
        rows.append(Row(when, outdoor, humidity_at(when), round(house, 3), sp, 300 * comp, 300 * strip))
        house += rate * STEP_MIN / 60.0
        run_min = run_min + STEP_MIN if running else 0
    return rows


def hourly_meter(rows: list[Row]) -> list[tuple[datetime, float]]:
    """``(hour start, kWh)`` for the whole pretend house, complete hours only."""
    hours: dict[float, list[Row]] = {}
    for row in rows:
        key = row.when.timestamp() // 3600 * 3600
        hours.setdefault(key, []).append(row)
    out = []
    for key in sorted(hours):
        hour = hours[key]
        if len(hour) < 60 // STEP_MIN:
            continue
        kwh = other_kw(hour[0].when)
        kwh += sum(r.comp_s / 3600.0 * compressor_kw(r.outdoor) + r.strip_s / 3600.0 * STRIP_KW for r in hour)
        out.append((hour[0].when, round(kwh, 3)))
    return out
