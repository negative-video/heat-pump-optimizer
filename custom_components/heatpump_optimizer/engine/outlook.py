"""Two things worth telling the owner ahead of time.

* **Backup heat is coming.** The forecast run (the plan, or the thermostat's
  own schedule when the integration is not in control) already simulates
  strip heat. ``strip_outlook`` reads when it starts, for how long, and what
  it costs, so a notification can go out the evening before.
* **It is cooler outside.** In cooling season, when the outdoor air is
  cooler than the house and dry enough, open windows do the compressor's
  work for nothing. ``window_outlook`` says when and for how long, and
  ``cooler_outside_share`` says how much cooling already ran in such hours.

Pure: no Home Assistant imports.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any

# Less strip time than this in the forecast is noise, not a warning.
STRIP_MIN_MINUTES = 15.0
STRIP_HORIZON_HOURS = 24

# Windows: the house must be this close to (or past) its cooling setpoint
# for cooling to be in play at all.
WINDOW_NEAR_SETPOINT_F = 3.0
# Outdoors this much cooler than the house turns the advice on; it stays on
# until the gap closes to the lower figure.
WINDOW_ON_GAP_F = 3.0
WINDOW_OFF_GAP_F = 1.5
# Air with a dew point above this brings in more moisture than it is worth.
WINDOW_MAX_DEW_POINT_F = 62.0
# The cool spell has to last this long to be worth opening up for.
WINDOW_MIN_HOURS = 2
# Looking back: a cooling hour counts as "cooler outside" at this gap, and
# the share is reported once this many cooling hours are on record.
COOLER_GAP_F = 2.0
COOLER_MIN_COOLING_HOURS = 10.0
COOLER_DAYS = 30


def dew_point_f(temp_f: float | None, humidity: float | None) -> float | None:
    """Dew point from temperature (F) and relative humidity (0-100), Magnus form."""
    if temp_f is None or humidity is None or not 1.0 <= humidity <= 100.0:
        return None
    temp_c = (temp_f - 32.0) / 1.8
    gamma = math.log(humidity / 100.0) + 17.62 * temp_c / (243.12 + temp_c)
    return 243.12 * gamma / (17.62 - gamma) * 1.8 + 32.0


# ── Backup heat ahead ───────────────────────────────────────────────


def strip_outlook(
    simulation: Iterable[Any],
    now: datetime,
    *,
    aux_kw: float | None = None,
    rate: float | None = None,
    horizon_hours: int = STRIP_HORIZON_HOURS,
) -> dict[str, Any] | None:
    """When the forecast run brings in strip heat over the next day, or None.

    ``simulation`` is the forecast's ``SimulationPoint`` list. Returns the
    first and last strip times, the minutes, the lowest outdoor temperature
    while strips run, and energy and cost when the strip size and a price
    are known. Under ``STRIP_MIN_MINUTES`` is not reported.
    """
    points = [p for p in simulation if now <= p.time <= now + timedelta(hours=horizon_hours)]
    if len(points) < 2:
        return None
    step_min = (points[1].time - points[0].time).total_seconds() / 60.0
    if step_min <= 0:
        return None
    on = [p for p in points if p.aux_running]
    minutes = len(on) * step_min
    if minutes < STRIP_MIN_MINUTES:
        return None
    kwh = None if not aux_kw else minutes / 60.0 * aux_kw
    return {
        "start": on[0].time.isoformat(),
        "end": (on[-1].time + timedelta(minutes=step_min)).isoformat(),
        "minutes": round(minutes),
        "lowest_outdoor": round(min(p.outdoor_temp for p in on), 1),
        "kwh": None if kwh is None else round(kwh, 2),
        "cost": None if kwh is None or rate is None else round(kwh * rate, 2),
    }


# ── Cooler outside ──────────────────────────────────────────────────


def window_outlook(
    *,
    indoor: float | None,
    outdoor: float | None,
    cool_setpoint: float | None,
    cooling_mode: bool,
    humidity: float | None = None,
    forecast: Iterable[Any] = (),
    now: datetime | None = None,
    was_on: bool = False,
) -> dict[str, Any]:
    """Whether open windows would cool the house now, and for how long.

    ``forecast`` is the coming hours as ``ForecastPoint``s. ``was_on`` is the
    last answer, for hysteresis: the advice comes on at ``WINDOW_ON_GAP_F``
    cooler outside and stays until ``WINDOW_OFF_GAP_F``.

    Always returns a dict with ``on`` and ``reason``; the rest is filled in
    as far as the readings allow.
    """
    out: dict[str, Any] = {"on": False, "reason": "not_cooling", "gap_f": None, "hours": 0, "until": None}
    if indoor is None or outdoor is None:
        out["reason"] = "no_reading"
        return out
    gap = indoor - outdoor
    out["gap_f"] = round(gap, 1)
    dew = dew_point_f(outdoor, humidity)
    out["dew_point_f"] = None if dew is None else round(dew, 1)
    if not cooling_mode or cool_setpoint is None or indoor < cool_setpoint - WINDOW_NEAR_SETPOINT_F:
        return out
    if gap < (WINDOW_OFF_GAP_F if was_on else WINDOW_ON_GAP_F):
        out["reason"] = "not_cooler"
        return out
    if dew is not None and dew > WINDOW_MAX_DEW_POINT_F:
        out["reason"] = "humid"
        return out
    hours = 0
    until = None
    wet = False
    points = sorted((p for p in forecast if now is None or p.time >= now - timedelta(minutes=59)), key=lambda p: p.time)
    for i, pt in enumerate(points):
        if i == 0 and getattr(pt, "precipitation", False):
            wet = True
            break
        if i == 0:
            continue  # the hour in progress is the reading, not the forecast
        if indoor - pt.outdoor_temp < WINDOW_OFF_GAP_F or getattr(pt, "precipitation", False):
            break
        hours += 1
        until = (pt.time + timedelta(hours=1)).isoformat()
    if wet:
        out["reason"] = "rain"
        return out
    out["hours"] = hours
    out["until"] = until
    if points and hours < WINDOW_MIN_HOURS - 1:
        out["reason"] = "brief"
        return out
    out["on"] = True
    out["reason"] = "cooler_outside"
    return out


def cooler_outside_share(hours: Iterable[list], days: int = COOLER_DAYS) -> dict[str, Any] | None:
    """How much of the recent cooling ran while it was cooler outside than in.

    ``hours`` are the dashboard archive's hourly rows:
    ``[key, indoor, outdoor, heat_min, cool_min, aux_min, setpoint, controlled]``.
    None until ``COOLER_MIN_COOLING_HOURS`` of cooling are on record in the
    last ``days`` days.
    """
    rows = [h for h in hours if isinstance(h, list) and len(h) >= 5]
    if not rows:
        return None
    try:
        newest = datetime.strptime(rows[-1][0], "%Y-%m-%dT%H")
    except (TypeError, ValueError):
        return None
    cutoff = (newest - timedelta(days=days)).strftime("%Y-%m-%dT%H")
    total = 0.0
    cooler = 0.0
    for row in rows:
        if row[0] < cutoff or not row[4] or row[1] is None or row[2] is None:
            continue
        total += row[4]
        if row[1] - row[2] >= COOLER_GAP_F:
            cooler += row[4]
    if total / 60.0 < COOLER_MIN_COOLING_HOURS:
        return None
    return {
        "cooling_h": round(total / 60.0, 1),
        "cooler_h": round(cooler / 60.0, 1),
        "share": round(cooler / total, 3),
        "days": days,
        "gap_f": COOLER_GAP_F,
    }
