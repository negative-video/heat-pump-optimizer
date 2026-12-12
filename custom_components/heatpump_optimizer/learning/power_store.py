"""Hourly runtime and whole-home meter readings, kept for the power fit.

Two things arrive on different clocks. Runtime is recorded here every cycle,
as it happens. The meter is read from Home Assistant's long-term statistics
whenever it has something new: a utility may publish a day at breakfast the
next morning, two days late, or live, and may revise hours it has already
published. So nothing is scheduled around the meter. It is re-read over its
trailing days each time, and a day is used once its readings have stopped
changing.

Runtime from before the integration was watching can be merged in: days
replayed from the recorder, or a thermostat's own history export. The meter
is then read back as far as those hours go, once.

Once a day's meter readings are in, the fit's review checks its strip heat
against them (learning/power_fit.py). What it changes is kept here beside
the signal's own word, never over it.

Pure: no Home Assistant imports.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

from .power_fit import HourRow

HOUR = 3600
# Two winters: the coldest outdoor bands only see a few dozen hours a year.
KEEP_DAYS = 800
# An hour's runtime counts when the cycles covered nearly all of it.
MIN_COVERED_MIN = 50.0
# Meter days this recent are re-read each time, and need one unchanged
# re-read before they are used. Older days are taken as final.
REREAD_DAYS = 7
# Changes smaller than this are rounding, not a revision.
METER_EPSILON = 0.001
# With no strip-heat signal, an hour might hide strips when the compressor
# heated for at least this much of it and it was no warmer than this outside.
STRIP_POSSIBLE_HEAT_H = 0.5
STRIP_POSSIBLE_OUTDOOR_F = 45.0
# A merged day needs this much of it on record.
MERGE_MIN_COVERED_MIN = 1200.0


def hour_start(ts: float) -> int:
    return int(ts // HOUR) * HOUR


class PowerHourStore:
    """Per-hour runtime, outdoor temperature, side loads and meter energy."""

    def __init__(self, tz: tzinfo | str) -> None:
        self.tz: tzinfo = ZoneInfo(tz) if isinstance(tz, str) else tz
        # hour start -> [heat_h, cool_h, strip_h, outdoor_sum, outdoor_n, covered_min, {side: hours}, blind_h, trusted_h]
        # blind_h: heating hours during which nothing could say whether strips were on.
        # trusted_h: heating hours whose strip time is the thermostat's own count.
        self.hours: dict[int, list] = {}
        # hour start -> kWh
        self.meter: dict[int, float] = {}
        # hour start -> strip hours, where the meter's review changed or supplied them
        self.review: dict[int, float] = {}
        # Earliest hour still waiting for its first meter read (after a merge).
        self._meter_from: int | None = None
        # local date -> re-reads in a row that left the day unchanged
        self._settled: dict[str, int] = {}
        # True when rows() would differ from the last time mark_fitted() was called.
        self.dirty = False
        # Local date the current equipment went in (a checkpoint). Earlier
        # hours stay on record but another machine drew that power, so the
        # fit does not read them.
        self.era_start: str | None = None

    def set_era(self, start: str | None) -> None:
        if start != self.era_start:
            self.era_start = start
            self.dirty = True

    # -- runtime -------------------------------------------------------

    def record_cycle(
        self,
        now: datetime,
        minutes: float,
        hvac_action: str | None,
        strip_active: bool,
        outdoor: float | None,
        side_active: list[str] | None = None,
        strip_known: bool = True,
        strip_trusted: bool = False,
    ) -> None:
        """Add one control cycle to the hour it ends in.

        ``strip_known`` is False when no signal could say whether strip heat
        was on (no thermostat report, sensor or working duct probe).
        ``strip_trusted`` is True when the thermostat itself reported it.
        """
        key = hour_start(now.timestamp())
        row = self.hours.get(key)
        if row is None:
            row = self.hours[key] = [0.0, 0.0, 0.0, 0.0, 0, 0.0, {}, 0.0, 0.0]
            self._prune(key)
        h = minutes / 60.0
        if hvac_action == "heating":
            row[0] += h
            if strip_active:
                row[2] += h
            elif not strip_known:
                row[7] += h
            if strip_known and strip_trusted:
                row[8] += h
        elif hvac_action == "cooling":
            row[1] += h
        if outdoor is not None:
            row[3] += outdoor
            row[4] += 1
        row[5] += minutes
        for name in side_active or ():
            row[6][name] = row[6].get(name, 0.0) + h
        self.dirty = True

    def _prune(self, newest: int) -> None:
        cutoff = newest - KEEP_DAYS * 24 * HOUR
        for store in (self.hours, self.meter, self.review):
            for key in [k for k in store if k < cutoff]:
                del store[key]
        if len(self._settled) > KEEP_DAYS + REREAD_DAYS:
            for day in sorted(self._settled)[: len(self._settled) - KEEP_DAYS]:
                del self._settled[day]

    # -- history -------------------------------------------------------

    def merge_days(self, days: Iterable[Any], *, trusted: bool = False, strip_known: bool = True) -> int:
        """Add whole past days (twin ``DayInputs``) for hours not on record. Returns hours added.

        Hours the live cycle recorded always win. ``trusted`` says the days'
        strip minutes are the thermostat's own count (a history export), so
        the meter's review will not second-guess them. ``strip_known`` is
        False when nothing was watching for strips on those days.
        """
        added: list[int] = []
        for day in days:
            try:
                start = datetime.fromisoformat(day.start_utc)
                if float(day.covered_min) < MERGE_MIN_COVERED_MIN:
                    continue
                count = min(int(day.hours), len(day.heat_min), len(day.cool_min), len(day.aux_min))
            except (AttributeError, TypeError, ValueError):
                continue
            for h in range(count):
                key = hour_start((start + timedelta(hours=h)).timestamp())
                if key in self.hours:
                    continue
                strip_h = max(0.0, min(1.0, float(day.aux_min[h] or 0.0) / 60.0))
                # Heating time includes strips running alone, as the live cycle counts it.
                heat_h = max(strip_h, min(1.0, float(day.heat_min[h] or 0.0) / 60.0))
                cool_h = max(0.0, min(1.0, float(day.cool_min[h] or 0.0) / 60.0))
                outdoor = day.outdoor[h] if h < len(day.outdoor) else None
                self.hours[key] = [
                    heat_h,
                    cool_h,
                    strip_h,
                    float(outdoor) if outdoor is not None else 0.0,
                    1 if outdoor is not None else 0,
                    60.0,
                    {},
                    0.0 if strip_known or strip_h > 0 else heat_h,
                    heat_h if trusted else 0.0,
                ]
                added.append(key)
        if added:
            first = min(added)
            if first not in self.meter:
                self._meter_from = first if self._meter_from is None else min(self._meter_from, first)
            self._prune(max(self.hours))
            self.dirty = True
        return len(added)

    # -- meter ---------------------------------------------------------

    def _day(self, ts: int) -> str:
        return datetime.fromtimestamp(ts, UTC).astimezone(self.tz).date().isoformat()

    def meter_read_from(self, now: datetime) -> int:
        """Where the next meter read should start: the trailing days, or the first runtime hour."""
        recent = hour_start(now.timestamp()) - REREAD_DAYS * 24 * HOUR
        if self._meter_from is not None:
            return min(self._meter_from, recent)
        if self.meter or not self.hours:
            return recent
        return min(min(self.hours), recent)

    def update_meter(self, readings: dict[int, float], read_from: int) -> bool:
        """Fold in a meter read covering ``read_from`` onward. True if anything changed.

        ``readings`` maps hour start to kWh. An hour missing from a read that
        covers it has been withdrawn and is dropped.
        """
        changed_days: set[str] = set()
        seen_days: set[str] = set()
        for ts, kwh in readings.items():
            ts = hour_start(ts)
            if ts < read_from or kwh is None:
                continue
            day = self._day(ts)
            seen_days.add(day)
            old = self.meter.get(ts)
            if old is None or abs(old - kwh) > METER_EPSILON:
                self.meter[ts] = float(kwh)
                changed_days.add(day)
        covered = {hour_start(ts) for ts in readings}
        for ts in [k for k in self.meter if k >= read_from and k not in covered]:
            changed_days.add(self._day(ts))
            del self.meter[ts]
        for day in seen_days | changed_days:
            before = self._settled.get(day, 0)
            self._settled[day] = 0 if day in changed_days else before + 1
            if before == 0 and day not in changed_days:
                self.dirty = True  # the day has just become usable
        if changed_days:
            self.dirty = True
        if readings and self._meter_from is not None and read_from <= self._meter_from:
            self._meter_from = None  # the merged hours have had their read
        return bool(changed_days)

    def _meter_usable(self, ts: int, newest: int) -> bool:
        if ts < newest - REREAD_DAYS * 24 * HOUR:
            return True
        return self._settled.get(self._day(ts), 0) >= 1

    # -- rows for the fit ----------------------------------------------

    def set_review(self, labels: dict[int, float]) -> bool:
        """Keep the meter review's strip hours. True if they differ from the last."""
        fresh = {int(ts): round(float(h), 3) for ts, h in labels.items() if ts in self.hours}
        if fresh == self.review:
            return False
        self.review = fresh
        return True

    def rows(self) -> list[HourRow]:
        """Hours that have both complete runtime and a settled meter reading.

        Strip hours are as the signals reported them; the review's labels
        are applied by the fit (``with_strip_labels``). An hour that might
        hide strip heat nobody could see comes back with ``aux_h`` None: the
        fit leaves it out until the review has judged it from the meter.
        """
        if not self.meter:
            return []
        newest = max(self.meter)
        out: list[HourRow] = []
        for ts in sorted(self.hours):
            heat_h, cool_h, strip_h, out_sum, out_n, covered, side, blind_h, trusted_h = self.hours[ts]
            if covered < MIN_COVERED_MIN:
                continue
            kwh = self.meter.get(ts)
            if kwh is None or not self._meter_usable(ts, newest):
                continue
            local = datetime.fromtimestamp(ts, UTC).astimezone(self.tz)
            if self.era_start is not None and local.date().isoformat() < self.era_start:
                continue
            outdoor = out_sum / out_n if out_n else None
            blind = (
                blind_h > 0
                and heat_h >= STRIP_POSSIBLE_HEAT_H
                and (outdoor is None or outdoor <= STRIP_POSSIBLE_OUTDOOR_F)
            )
            out.append(
                HourRow(
                    ts=ts,
                    day=local.date().isoformat(),
                    hod=local.hour,
                    kwh=kwh,
                    heat_h=min(1.0, heat_h),
                    cool_h=min(1.0, cool_h),
                    aux_h=None if blind else min(1.0, strip_h),
                    outdoor=outdoor,
                    side={k: min(1.0, v) for k, v in side.items()},
                    aux_trusted=heat_h > 0 and trusted_h >= heat_h - 0.01,
                )
            )
        return out

    def mark_fitted(self) -> None:
        self.dirty = False

    def meter_lag_hours(self, now: datetime) -> float | None:
        """How far behind the meter's newest hour is, for display."""
        if not self.meter:
            return None
        return (now.timestamp() - (max(self.meter) + HOUR)) / HOUR

    # -- persistence ---------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "hours": [
                [
                    ts,
                    round(r[0], 4),
                    round(r[1], 4),
                    round(r[2], 4),
                    round(r[3], 2),
                    r[4],
                    round(r[5], 1),
                    r[6],
                    round(r[7], 4),
                    round(r[8], 4),
                ]
                for ts, r in sorted(self.hours.items())
            ],
            "meter": [[ts, round(kwh, 4)] for ts, kwh in sorted(self.meter.items())],
            "settled": self._settled,
            "review": [[ts, h] for ts, h in sorted(self.review.items())],
            "meter_from": self._meter_from,
            "era_start": self.era_start,
        }

    @classmethod
    def from_dict(cls, data: dict | None, tz: tzinfo | str) -> PowerHourStore:
        store = cls(tz)
        data = data or {}
        for item in data.get("hours", []):
            try:
                ts, heat_h, cool_h, strip_h, out_sum, out_n, covered, side = item[:8]
                blind_h = item[8] if len(item) > 8 else 0.0
                trusted_h = item[9] if len(item) > 9 else 0.0
                store.hours[int(ts)] = [
                    float(heat_h),
                    float(cool_h),
                    float(strip_h),
                    float(out_sum),
                    int(out_n),
                    float(covered),
                    {str(k): float(v) for k, v in (side or {}).items()},
                    float(blind_h),
                    float(trusted_h),
                ]
            except (TypeError, ValueError):
                continue
        for item in data.get("meter", []):
            try:
                store.meter[int(item[0])] = float(item[1])
            except (TypeError, ValueError, IndexError):
                continue
        settled = data.get("settled") or {}
        if isinstance(settled, dict):
            store._settled = {str(k): int(v) for k, v in settled.items() if isinstance(v, int)}
        for item in data.get("review", []):
            try:
                store.review[int(item[0])] = float(item[1])
            except (TypeError, ValueError, IndexError):
                continue
        meter_from = data.get("meter_from")
        store._meter_from = int(meter_from) if isinstance(meter_from, (int, float)) else None
        store.era_start = data.get("era_start") or None
        store.dirty = bool(store.hours and store.meter)
        return store
