"""What the same hours of energy would have cost on another rate plan.

The whole-home meter is kept hour by hour (learning/power_store.py), up to
two years of it. Pricing those hours under two plans answers "should I switch
plans?" with the household's own usage and no model at all: the only
assumption is that the usage stays where it was.

Without a whole-home meter the same arithmetic runs on the heat pump's own
hourly energy from the twin's days, and the result says it covers heating and
cooling only.

Pure: no Home Assistant imports.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, tzinfo
from typing import Any

from ..engine.rates import RatePlan

HOUR = 3600
# A day counts when this many of its hours are on record.
MIN_DAY_HOURS = 20
# Fewer days than this is not a comparison.
MIN_DAYS = 14
# A year, near enough to say "a year" and to carry every season.
FULL_YEAR_DAYS = 330
MONTH_DAYS = 365.25 / 12

SCOPE_HOME = "home"
SCOPE_HVAC = "hvac"


def _r(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def hvac_hours(store: Any, fit: Any, rated_watts: float = 3500.0, strip_watts: float | None = None) -> dict[int, float]:
    """The heat pump's own energy for each recorded hour, in kWh.

    ``store`` is a ``PowerHourStore`` and ``fit`` the ``PowerFit`` (or None:
    the rated watts are used). The review's strip hours stand in where it
    changed them.
    """
    out: dict[int, float] = {}
    hours = getattr(store, "hours", None) or {}
    review = getattr(store, "review", None) or {}
    strip_w = strip_watts
    if fit is not None:
        strip_w = fit.strip_watts() or strip_w
    for ts, row in hours.items():
        heat_h, cool_h, strip_h, out_sum, out_n = row[0], row[1], row[2], row[3], row[4]
        if heat_h <= 0 and cool_h <= 0:
            out[ts] = 0.0
            continue
        outdoor = out_sum / out_n if out_n else None
        heat_w = (fit.watts("heat", outdoor) if fit is not None else None) or rated_watts
        cool_w = (fit.watts("cool", outdoor) if fit is not None else None) or rated_watts
        strips = review.get(ts, strip_h)
        kwh = (min(1.0, heat_h) * heat_w + min(1.0, cool_h) * cool_w) / 1000.0
        if strip_w:
            kwh += min(1.0, strips) * strip_w / 1000.0
        out[ts] = kwh
    return out


def _window_name(plan: RatePlan, local: datetime) -> str:
    for window in plan.windows:
        if window.covers(local):
            return window.name or "window"
    return "base"


def _price(
    plan: RatePlan, hours: list[tuple[int, datetime, float]], days: int, hvac: Mapping[int, float] | None
) -> dict:
    energy_cost = 0.0
    hvac_cost = 0.0
    kwh_by_window: dict[str, float] = {}
    hvac_by_window: dict[str, float] = {}
    for ts, local, kwh in hours:
        rate = plan.rate_at(local)
        energy_cost += kwh * rate
        name = _window_name(plan, local)
        kwh_by_window[name] = kwh_by_window.get(name, 0.0) + kwh
        if hvac is not None:
            part = min(kwh, max(0.0, hvac.get(ts, 0.0)))
            hvac_cost += part * rate
            hvac_by_window[name] = hvac_by_window.get(name, 0.0) + part
    total_kwh = sum(kwh for _, _, kwh in hours)
    fixed = plan.fixed_monthly * days / MONTH_DAYS
    total = energy_cost + fixed
    rates = {"base": plan.base, **{(w.name or "window"): w.rate for w in plan.windows}}
    windows = [
        {
            "name": name,
            "rate": rates.get(name),
            "kwh": _r(kwh_by_window[name], 1),
            "share": _r(kwh_by_window[name] / total_kwh, 3) if total_kwh > 0 else None,
            "hvac_kwh": _r(hvac_by_window.get(name), 1) if hvac is not None else None,
        }
        for name in sorted(kwh_by_window, key=lambda n: -kwh_by_window[n])
    ]
    return {
        "name": plan.name,
        "plan": plan.to_dict(),
        "energy_cost": _r(energy_cost),
        "fixed_cost": _r(fixed),
        "total": _r(total),
        "per_month": _r(total / days * MONTH_DAYS) if days else None,
        "avg_rate": _r(energy_cost / total_kwh, 4) if total_kwh > 0 else None,
        "hvac_cost": _r(hvac_cost) if hvac is not None else None,
        "windows": windows,
    }


def compare(
    hourly_kwh: Mapping[int, float],
    tz: tzinfo,
    current: RatePlan,
    other: RatePlan,
    *,
    hvac: Mapping[int, float] | None = None,
    scope: str = SCOPE_HOME,
    days: int = 365,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Price the last ``days`` of hourly energy under two plans.

    ``hourly_kwh`` maps an hour's start (epoch seconds) to its kWh. Only
    days with at least ``MIN_DAY_HOURS`` hours count, so a day the meter has
    half published does not lean on its cheap or its dear hours. ``hvac``,
    when given with whole-home energy, is the heat pump's part of each hour.

    Returns None with fewer than ``MIN_DAYS`` usable days.
    """
    now = now or datetime.now(UTC)
    cutoff = now.timestamp() - max(1, days) * 24 * HOUR
    by_day: dict[str, list[tuple[int, datetime, float]]] = {}
    for ts, kwh in hourly_kwh.items():
        if ts < cutoff or ts > now.timestamp() or kwh is None or kwh < 0:
            continue
        local = datetime.fromtimestamp(ts, UTC).astimezone(tz)
        by_day.setdefault(local.date().isoformat(), []).append((ts, local, float(kwh)))
    kept = {day: rows for day, rows in by_day.items() if len(rows) >= MIN_DAY_HOURS}
    if len(kept) < MIN_DAYS:
        return None
    hours = [row for day in sorted(kept) for row in kept[day]]
    n_days = len(kept)
    a = _price(current, hours, n_days, hvac if scope == SCOPE_HOME else None)
    b = _price(other, hours, n_days, hvac if scope == SCOPE_HOME else None)
    full_year = n_days >= FULL_YEAR_DAYS
    difference = b["total"] - a["total"]
    for row in (a, b):
        row["per_year"] = _r(row["total"] / n_days * 365.25) if full_year else None
    return {
        "scope": scope,
        "days": n_days,
        "from": min(kept),
        "to": max(kept),
        "kwh": _r(sum(kwh for _, _, kwh in hours), 1),
        "full_year": full_year,
        "current": a,
        "other": b,
        # Negative: the other plan would have cost less.
        "difference": _r(difference),
        "difference_per_month": _r(difference / n_days * MONTH_DAYS),
        "difference_per_year": _r(difference / n_days * 365.25) if full_year else None,
        "difference_pct": _r(difference / a["total"], 3) if a["total"] else None,
    }
