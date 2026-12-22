"""The changes that would save most, ranked.

The twin already knows what a degree costs and what each setback depth
saves, and ``TwinLedger.what_ifs`` adds a later warm-up, no early start and
a lower strip lockout. This module puts them on one scale (a month of the
recent weather) and orders them, so the owner sees what to change first and
what it costs in comfort.

Nothing here is new modeling: every figure is one the twin produced, and a
saving smaller than what the twin can tell over the days it ran (``floor``)
is set aside as too small to tell.

Pure: no Home Assistant imports.
"""

from __future__ import annotations

import math
from typing import Any

MONTH_DAYS = 30
TRUSTED_GRADES = ("good", "fair")
# The twin's one-degree figure counts only when the meter's own trend
# roughly agrees (the panel's ``degreeAgrees``).
DEGREE_K_RANGE = (0.5, 2.0)
# A change has to move the energy by at least this share to count, however
# good the twin.
MIN_SHARE = 0.01
# A setback is "another depth" when it is at least this many degrees away.
SETBACK_MIN_CHANGE = 1.0
# At most this many suggestions are worth showing.
MAX_ITEMS = 4


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value == value else None


def _r(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def floor(twin: dict, days: int | None) -> float:
    """The smallest share of the energy a change over ``days`` days must move to be a result.

    The twin's average miss can sit near zero by luck while single days are
    off by a sixth. Over n days that daily error leaves the average uncertain
    by about error / sqrt(n), so a change below it can flip sign with the
    days it is run on. On a real house, changes of 1 to 3% did.
    """
    gain = _num(twin.get("gain"))
    error = _num(twin.get("daily_error"))
    spread = error / math.sqrt(days) if error is not None and days and days > 0 else 0.0
    return max(MIN_SHARE, abs(gain - 1.0) if gain is not None else 0.0, spread)


def _interp(rows: list[dict], key: str, depth: float) -> float | None:
    """A setback row value at a depth between the simulated ones."""
    points = sorted((r["depth"], _num(r.get(key))) for r in rows if _num(r.get(key)) is not None)
    if not points:
        return None
    if depth <= points[0][0]:
        return points[0][1]
    for (d0, v0), (d1, v1) in zip(points, points[1:], strict=False):
        if d0 <= depth <= d1:
            return v0 if d1 == d0 else v0 + (v1 - v0) * (depth - d0) / (d1 - d0)
    return points[-1][1]


def _item(
    key: str,
    saved_kwh_day: float | None,
    saved_cost_day: float | None,
    base_kwh_day: float | None,
    miss: float,
    days: int,
    **extra: Any,
) -> dict | None:
    if saved_kwh_day is None:
        return None
    share = saved_kwh_day / base_kwh_day if base_kwh_day and base_kwh_day > 0 else None
    return {
        "key": key,
        "saved_kwh": _r(saved_kwh_day * MONTH_DAYS, 1),
        "saved_cost": _r(saved_cost_day * MONTH_DAYS, 2) if saved_cost_day is not None else None,
        "share": _r(share, 3),
        # Smaller than the twin can tell: not a result.
        "real": share is not None and abs(share) >= miss,
        "days": days,
        **extra,
    }


def _what_if_items(twin: dict) -> list[dict]:
    whatifs = twin.get("whatifs")
    if not whatifs:
        return []
    base = _num(whatifs.get("base_kwh"))
    days = int(whatifs.get("days") or 0)
    miss = floor(twin, days)
    out = []
    for row in whatifs.get("rows") or []:
        extra = {k: row[k] for k in ("minutes", "from_f", "to_f") if k in row}
        item = _item(
            row.get("key", ""),
            _num(row.get("saved_kwh")),
            _num(row.get("saved_cost")),
            base,
            miss,
            days,
            aux_h=_num(row.get("aux_h")),
            short_h=_num(row.get("short_h")),
            **extra,
        )
        if item is None:
            continue
        # A change that works through backup heat waits until the twin's own
        # backup heat has been checked against the real thing.
        if item["key"] == "strips_lower" and twin.get("aux_check"):
            item["real"] = False
            item["unchecked"] = True
        out.append(item)
    return out


def _setback_item(twin: dict) -> dict | None:
    """Another setback depth than the schedule's own, when one clearly saves more."""
    setback = twin.get("setback")
    if not setback:
        return None
    miss = floor(twin, int(setback.get("days") or 0))
    rows = [r for r in setback.get("rows") or [] if _num(r.get("saved_kwh")) is not None and "depth" in r]
    hold = _num(setback.get("hold_kwh"))
    step = _num(setback.get("step_f")) or 1.0
    own_f = _num(setback.get("own_depth_f"))
    if len(rows) < 2 or not hold or own_f is None:
        return None
    own = own_f / step
    solid = [r for r in rows if r["depth"] > 0 and abs(r["saved_kwh"]) / hold >= miss]
    candidates = solid + [r for r in rows if r["depth"] == 0]
    best = max(candidates, key=lambda r: r["saved_kwh"])
    if abs(best["depth"] - own) < SETBACK_MIN_CHANGE:
        return None
    at_own = _interp(rows, "saved_kwh", own)
    if at_own is None:
        return None
    gain = best["saved_kwh"] - at_own
    cost_own = _interp(rows, "saved_cost", own)
    cost_best = _num(best.get("saved_cost"))
    aux_own = _interp(rows, "aux_h", own)
    late_own = _interp(rows, "late_h", own)
    return _item(
        "setback_deeper" if best["depth"] > own else "setback_shallower",
        gain,
        None if cost_own is None or cost_best is None else cost_best - cost_own,
        hold - at_own,
        miss,
        int(setback.get("days") or 0),
        depth=best["depth"],
        own_depth=_r(own, 1),
        comfort_f=_num(setback.get("comfort_f")),
        aux_h=None if aux_own is None or _num(best.get("aux_h")) is None else _r(best["aux_h"] - aux_own, 2),
        short_h=None if late_own is None or _num(best.get("late_h")) is None else _r(best["late_h"] - late_own, 2),
    )


def _degree_item(twin: dict) -> dict | None:
    """One degree less comfort, over a month of the recent weather."""
    degree = twin.get("degree")
    if not degree:
        return None
    k = _num(degree.get("k"))
    if k is not None and not DEGREE_K_RANGE[0] <= k <= DEGREE_K_RANGE[1]:
        return None
    down = degree.get("down") or {}
    month_kwh = _num(down.get("month_kwh"))
    if month_kwh is None or down.get("month_source") != "twin":
        return None
    share = _num(down.get("month_share"))
    month_cost = _num(down.get("month_cost"))
    days = int(down.get("month_days") or 0)
    return {
        "key": "degree",
        "saved_kwh": _r(month_kwh, 1),
        "saved_cost": _r(month_cost, 2),
        "share": _r(share, 3),
        "real": share is not None and abs(share) >= floor(twin, days),
        "days": days,
        "season": degree.get("season"),
    }


def build(twin: dict | None) -> dict | None:
    """Ranked suggestions from a twin payload, or None when there is nothing to rank.

    ``items`` are the changes that save, largest first, at most
    ``MAX_ITEMS``. ``small`` are savings too small to tell from the twin's
    own error, and ``costs`` the changes that would use more: both belong in
    the drawer, not on the card.
    """
    if not twin or twin.get("grade") not in TRUSTED_GRADES:
        return None
    if _num(twin.get("gain")) is None:
        return None
    found = [_degree_item(twin), _setback_item(twin), *_what_if_items(twin)]
    found = [item for item in found if item is not None]
    if not found:
        return None
    in_money = all(item.get("saved_cost") is not None for item in found)
    unit = "saved_cost" if in_money else "saved_kwh"

    def amount(item: dict) -> float:
        return item[unit] or 0.0

    saves = sorted((i for i in found if amount(i) > 0 and i["real"]), key=amount, reverse=True)
    small = sorted((i for i in found if amount(i) > 0 and not i["real"]), key=amount, reverse=True)
    costs = sorted((i for i in found if amount(i) <= 0), key=amount)
    return {
        "unit": "cost" if in_money else "kwh",
        "miss": _r(max(floor(twin, item["days"]) for item in found), 3),
        "season": (twin.get("degree") or {}).get("season"),
        "items": saves[:MAX_ITEMS],
        "small": small,
        "costs": costs,
    }
