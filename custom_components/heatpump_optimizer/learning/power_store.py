"""Hourly runtime and whole-home meter readings, kept for the power fit.

Two things arrive on different clocks. Runtime is recorded here every cycle,
as it happens. The meter is read from Home Assistant's long-term statistics
whenever it has something new: a utility may publish a day at breakfast the
next morning, two days late, or live, and may revise hours it has already
published. So nothing is scheduled around the meter. It is re-read over its
trailing days each time, and a day is used once its readings have stopped
changing.

Pure: no Home Assistant imports.
"""

from __future__ import annotations

from datetime import UTC, datetime, tzinfo
from zoneinfo import ZoneInfo

from .power_fit import HourRow

HOUR = 3600
KEEP_DAYS = 400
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


def hour_start(ts: float) -> int:
    return int(ts // HOUR) * HOUR


class PowerHourStore:
    """Per-hour runtime, outdoor temperature, side loads and meter energy."""

    def __init__(self, tz: tzinfo | str) -> None:
        self.tz: tzinfo = ZoneInfo(tz) if isinstance(tz, str) else tz
        # hour start -> [heat_h, cool_h, strip_h, outdoor_sum, outdoor_n, covered_min, {side: hours}, blind_h]
        # blind_h: heating hours during which nothing could say whether strips were on.
        self.hours: dict[int, list] = {}
        # hour start -> kWh
        self.meter: dict[int, float] = {}
        # local date -> re-reads in a row that left the day unchanged
        self._settled: dict[str, int] = {}
        # True when rows() would differ from the last time mark_fitted() was called.
        self.dirty = False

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
    ) -> None:
        """Add one control cycle to the hour it ends in.

        ``strip_known`` is False when no signal could say whether strip heat
        was on (no thermostat report, sensor or working duct probe).
        """
        key = hour_start(now.timestamp())
        row = self.hours.get(key)
        if row is None:
            row = self.hours[key] = [0.0, 0.0, 0.0, 0.0, 0, 0.0, {}, 0.0]
            self._prune(key)
        h = minutes / 60.0
        if hvac_action == "heating":
            row[0] += h
            if strip_active:
                row[2] += h
            elif not strip_known:
                row[7] += h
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
        for store in (self.hours, self.meter):
            for key in [k for k in store if k < cutoff]:
                del store[key]
        if len(self._settled) > KEEP_DAYS + REREAD_DAYS:
            for day in sorted(self._settled)[: len(self._settled) - KEEP_DAYS]:
                del self._settled[day]

    # -- meter ---------------------------------------------------------

    def _day(self, ts: int) -> str:
        return datetime.fromtimestamp(ts, UTC).astimezone(self.tz).date().isoformat()

    def meter_read_from(self, now: datetime) -> int:
        """Where the next meter read should start: the trailing days, or the first runtime hour."""
        recent = hour_start(now.timestamp()) - REREAD_DAYS * 24 * HOUR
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
        return bool(changed_days)

    def _meter_usable(self, ts: int, newest: int) -> bool:
        if ts < newest - REREAD_DAYS * 24 * HOUR:
            return True
        return self._settled.get(self._day(ts), 0) >= 1

    # -- rows for the fit ----------------------------------------------

    def rows(self) -> list[HourRow]:
        """Hours that have both complete runtime and a settled meter reading.

        An hour that might hide strip heat nobody could see comes back with
        ``aux_h`` None: the fit leaves it out, and ``infer_strip_hours`` can
        estimate it from the meter afterwards.
        """
        if not self.meter:
            return []
        newest = max(self.meter)
        out: list[HourRow] = []
        for ts in sorted(self.hours):
            heat_h, cool_h, strip_h, out_sum, out_n, covered, side, blind_h = self.hours[ts]
            if covered < MIN_COVERED_MIN:
                continue
            kwh = self.meter.get(ts)
            if kwh is None or not self._meter_usable(ts, newest):
                continue
            local = datetime.fromtimestamp(ts, UTC).astimezone(self.tz)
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
                ]
                for ts, r in sorted(self.hours.items())
            ],
            "meter": [[ts, round(kwh, 4)] for ts, kwh in sorted(self.meter.items())],
            "settled": self._settled,
        }

    @classmethod
    def from_dict(cls, data: dict | None, tz: tzinfo | str) -> PowerHourStore:
        store = cls(tz)
        data = data or {}
        for item in data.get("hours", []):
            try:
                ts, heat_h, cool_h, strip_h, out_sum, out_n, covered, side = item[:8]
                blind_h = item[8] if len(item) > 8 else 0.0
                store.hours[int(ts)] = [
                    float(heat_h),
                    float(cool_h),
                    float(strip_h),
                    float(out_sum),
                    int(out_n),
                    float(covered),
                    {str(k): float(v) for k, v in (side or {}).items()},
                    float(blind_h),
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
        store.dirty = bool(store.hours and store.meter)
        return store
