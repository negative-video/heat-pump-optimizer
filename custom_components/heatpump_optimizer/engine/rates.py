"""Electricity prices by the hour.

Three sources, in the order they are trusted for a given hour:

1. **A price entity's own forecast.** Dynamic tariffs (Nord Pool, Tibber,
   Octopus Agile, EPEX, Amber) publish the coming hours as attributes of the
   price sensor. ``price_forecast`` reads the common shapes.
2. **A time-of-use plan.** A base rate and up to a few windows, each with its
   own rate, hours and days (``RatePlan``).
3. **One price for every hour:** the entity's current reading, else the flat
   rate.

Pure Python, no Home Assistant imports: the planner, the twin and the rate
plan comparison all read prices through here.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta, tzinfo
from typing import Any

DAYS_ALL = "all"
DAYS_WEEKDAYS = "weekdays"
DAYS_WEEKENDS = "weekends"
DAY_CHOICES = (DAYS_ALL, DAYS_WEEKDAYS, DAYS_WEEKENDS)

# A forecast series in another unit than the entity's state is rescaled when
# the two differ by one of these factors (cents and currency, MWh and kWh).
_UNIT_FACTORS = (1.0, 100.0, 0.01, 1000.0, 0.001, 10.0, 0.1)
_UNIT_TOLERANCE = 0.03

# Prices that differ by less than this share of their mean are one price.
VARY_MIN_SPREAD = 0.10

_TIME_KEYS = ("start", "start_time", "starts_at", "startsAt", "datetime", "time", "from", "valid_from", "hour")
_VALUE_KEYS = (
    "value",
    "price",
    "rate",
    "value_inc_vat",
    "price_per_kwh",
    "per_kwh",
    "total",
    "perKwh",
    "price_ct_per_kwh",
)
_LIST_KEYS = (
    "raw_today",
    "raw_tomorrow",
    "forecast",
    "forecasts",
    "prices",
    "rates",
    "data",
    "prices_today",
    "prices_tomorrow",
    "today",
    "tomorrow",
)


def parse_time(value: Any) -> int | None:
    """Minutes after local midnight for ``"HH:MM"``, ``"HH:MM:SS"`` or a ``time``."""
    if isinstance(value, time):
        return value.hour * 60 + value.minute
    if not isinstance(value, str) or not value.strip():
        return None
    parts = value.strip().split(":")
    try:
        hour = int(parts[0])
        minute = int(parts[1]) if len(parts) > 1 else 0
    except ValueError:
        return None
    if not (0 <= hour <= 24 and 0 <= minute < 60):
        return None
    return min(hour * 60 + minute, 24 * 60)


def _clock(minutes: int) -> str:
    return f"{(minutes // 60) % 24:02d}:{minutes % 60:02d}"


@dataclass(frozen=True)
class RateWindow:
    """One priced window of a time-of-use plan."""

    rate: float
    start_min: int  # local minute of day the window opens
    end_min: int  # and closes (exclusive); before start_min, it runs past midnight
    days: str = DAYS_ALL
    name: str = ""

    def covers(self, local: datetime) -> bool:
        """Whether the window is open at a local time."""
        minute = local.hour * 60 + local.minute
        weekday = local.weekday()
        if self.start_min == self.end_min:
            return False
        if self.start_min < self.end_min:
            inside = self.start_min <= minute < self.end_min
        else:
            inside = minute >= self.start_min or minute < self.end_min
            # After midnight the window belongs to the day it opened on.
            if inside and minute < self.end_min:
                weekday = (weekday - 1) % 7
        if not inside:
            return False
        if self.days == DAYS_WEEKDAYS:
            return weekday < 5
        if self.days == DAYS_WEEKENDS:
            return weekday >= 5
        return True

    def to_dict(self) -> dict[str, Any]:
        return {
            "rate": self.rate,
            "start": _clock(self.start_min),
            "end": _clock(self.end_min),
            "days": self.days,
            "name": self.name,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RateWindow | None:
        try:
            rate = float(data["rate"])
        except (KeyError, TypeError, ValueError):
            return None
        start = parse_time(data.get("start"))
        end = parse_time(data.get("end"))
        if start is None or end is None or rate < 0:
            return None
        days = data.get("days") or DAYS_ALL
        if days not in DAY_CHOICES:
            days = DAYS_ALL
        return cls(rate=rate, start_min=start, end_min=end % (24 * 60), days=days, name=str(data.get("name") or ""))


@dataclass(frozen=True)
class RatePlan:
    """A base price per kWh, the windows priced differently, and a fixed charge."""

    base: float
    windows: tuple[RateWindow, ...] = field(default_factory=tuple)
    fixed_monthly: float = 0.0
    name: str = ""

    def rate_at(self, local: datetime) -> float:
        """The price at a local time: the first window that covers it, else the base."""
        for window in self.windows:
            if window.covers(local):
                return window.rate
        return self.base

    @property
    def varies(self) -> bool:
        """Whether any window is priced apart from the base."""
        return any(abs(w.rate - self.base) > 1e-9 and w.start_min != w.end_min for w in self.windows)

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "base": self.base,
            "fixed_monthly": self.fixed_monthly,
            "windows": [w.to_dict() for w in self.windows],
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any] | None) -> RatePlan | None:
        if not isinstance(data, Mapping):
            return None
        try:
            base = float(data.get("base"))
        except (TypeError, ValueError):
            return None
        if base < 0:
            return None
        windows = []
        for row in data.get("windows") or ():
            if isinstance(row, Mapping):
                window = RateWindow.from_dict(row)
                if window is not None:
                    windows.append(window)
        try:
            fixed = float(data.get("fixed_monthly") or 0.0)
        except (TypeError, ValueError):
            fixed = 0.0
        return cls(base=base, windows=tuple(windows), fixed_monthly=max(0.0, fixed), name=str(data.get("name") or ""))


def plan_from_fields(
    base: float | None,
    *,
    peak_rate: Any = None,
    peak_start: Any = None,
    peak_end: Any = None,
    peak_days: Any = None,
    offpeak_rate: Any = None,
    offpeak_start: Any = None,
    offpeak_end: Any = None,
    fixed_monthly: Any = None,
    name: str = "",
) -> RatePlan | None:
    """A plan from the flat form the options and the services use.

    ``base`` is the price outside every window. A window whose rate or hours
    are missing is left out; with no base there is no plan.
    """

    def number(value: Any) -> float | None:
        try:
            out = float(value)
        except (TypeError, ValueError):
            return None
        return out if out >= 0 else None

    base_rate = number(base)
    if base_rate is None or base_rate <= 0:
        return None
    windows = []
    for rate, start, end, days, label in (
        (peak_rate, peak_start, peak_end, peak_days, "peak"),
        (offpeak_rate, offpeak_start, offpeak_end, DAYS_ALL, "off-peak"),
    ):
        value = number(rate)
        start_min = parse_time(start)
        end_min = parse_time(end)
        if value is None or value <= 0 or start_min is None or end_min is None or start_min == end_min:
            continue
        windows.append(
            RateWindow(
                rate=value,
                start_min=start_min % (24 * 60),
                end_min=end_min % (24 * 60),
                days=days if days in DAY_CHOICES else DAYS_ALL,
                name=label,
            )
        )
    return RatePlan(base=base_rate, windows=tuple(windows), fixed_monthly=number(fixed_monthly) or 0.0, name=name)


# ── A price entity's forecast ───────────────────────────────────────


def _as_datetime(value: Any, tz: tzinfo) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=tz)
    if isinstance(value, (int, float)) and value > 1e9:
        return datetime.fromtimestamp(float(value), UTC)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=tz)
    return None


def _as_price(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    return out if out == out and abs(out) < 1e6 else None


def _rows(items: Iterable[Any], tz: tzinfo) -> list[tuple[datetime, float]]:
    out = []
    for item in items:
        if not isinstance(item, Mapping):
            continue
        when = next((_as_datetime(item[k], tz) for k in _TIME_KEYS if item.get(k) is not None), None)
        value = next((_as_price(item[k]) for k in _VALUE_KEYS if item.get(k) is not None), None)
        if when is not None and value is not None:
            out.append((when, value))
    return out


def _plain_day(values: list[Any], day_start: datetime) -> list[tuple[datetime, float]]:
    """A day given as bare numbers: 24 hourly, 48 half-hourly or 96 quarter-hourly."""
    if len(values) not in (24, 48, 96):
        return []
    step = timedelta(minutes=24 * 60 // len(values))
    out = []
    for i, raw in enumerate(values):
        value = _as_price(raw)
        if value is not None:
            out.append((day_start + i * step, value))
    return out


def price_forecast(
    attributes: Mapping[str, Any] | None,
    tz: tzinfo,
    now: datetime | None = None,
    state: float | None = None,
) -> dict[int, float]:
    """Hourly prices a price entity publishes, keyed by ``epoch // 3600``.

    Reads lists of ``{start, value}`` rows under the usual attribute names,
    and bare ``today`` / ``tomorrow`` lists. Finer steps are averaged into
    hours. When the entity's own ``state`` is given and the series sits in
    another unit (cents against currency, MWh against kWh), the series is
    rescaled to match it; a series that agrees with the state by no known
    factor is refused, since it is probably not this entity's price at all.
    """
    if not isinstance(attributes, Mapping):
        return {}
    now = now or datetime.now(UTC)
    local_midnight = now.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    points: list[tuple[datetime, float]] = []
    for key in _LIST_KEYS:
        items = attributes.get(key)
        if not isinstance(items, (list, tuple)) or not items:
            continue
        if all(isinstance(i, Mapping) for i in items):
            points.extend(_rows(items, tz))
        elif key in ("today", "tomorrow", "prices_today", "prices_tomorrow"):
            start = local_midnight + (timedelta(days=1) if "tomorrow" in key else timedelta())
            points.extend(_plain_day(list(items), start))
    if not points:
        return {}
    sums: dict[int, list[float]] = {}
    for when, value in points:
        sums.setdefault(int(when.timestamp()) // 3600, []).append(value)
    by_hour = {h: sum(v) / len(v) for h, v in sums.items()}

    this_hour = int(now.timestamp()) // 3600
    current = by_hour.get(this_hour)
    if state is not None and current is not None and abs(current) > 1e-9 and abs(state) > 1e-9:
        ratio = state / current
        factor = next((f for f in _UNIT_FACTORS if abs(ratio - f) <= _UNIT_TOLERANCE * f), None)
        if factor is None:
            return {}
        if factor != 1.0:
            by_hour = {h: v * factor for h, v in by_hour.items()}
    return {h: v for h, v in by_hour.items() if h >= this_hour}


# ── One price per hour ──────────────────────────────────────────────


def hourly_rates(
    hours: Iterable[datetime],
    tz: tzinfo,
    *,
    plan: RatePlan | None = None,
    current: float | None = None,
    forecast: Mapping[int, float] | None = None,
    now: datetime | None = None,
) -> dict[int, float]:
    """The price of each hour, keyed by ``epoch // 3600``.

    ``forecast`` is the price entity's own series, ``current`` its present
    reading (or None), ``plan`` the time-of-use plan or the flat rate as a
    plan with no windows. Hours with no price at all are left out.
    """
    now = now or datetime.now(UTC)
    this_hour = int(now.timestamp()) // 3600
    tou = plan is not None and plan.varies
    out: dict[int, float] = {}
    for hour in hours:
        key = int(hour.timestamp()) // 3600
        if forecast and key in forecast:
            out[key] = forecast[key]
        elif current is not None and (key == this_hour or not tou):
            out[key] = current
        elif plan is not None:
            out[key] = plan.rate_at(hour.astimezone(tz))
    return out


def rates_vary(values: Iterable[float | None]) -> bool:
    """Whether a set of hourly prices differs enough to plan around."""
    known = [v for v in values if v is not None]
    if len(known) < 2:
        return False
    mean = sum(known) / len(known)
    if mean <= 0:
        return max(known) - min(known) > 1e-6
    return (max(known) - min(known)) / mean >= VARY_MIN_SPREAD
