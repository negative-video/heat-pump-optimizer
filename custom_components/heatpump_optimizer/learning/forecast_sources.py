"""Which weather service forecasts the outdoor temperature best at this house.

Every configured service's forecast is saved once an hour and scored against
the outdoor sensor when each target time arrives. The first service in the
owner's list is used until another has been clearly better on the same hours
for several days. Plain Python: the coordinator fetches and reads the sensor.
"""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any

LEADS_HOURS = (3, 6, 12, 24)
KEEP_DAYS = 30
JUDGE_DAYS = 14
MIN_DAYS = 5  # hours of one day share their weather, so days are what count
MIN_SAMPLES = 240  # half of what five full days give
SWITCH_RATIO = 0.90  # the other must miss by at least a tenth less...
SWITCH_MARGIN_F = 0.3  # ...and by this much, so near-equal services do not trade places
MATCH_MIN = 12
MAX_GAP = timedelta(hours=3)  # forecast points further apart say nothing about the hour between

_MAX_ROWS = KEEP_DAYS * 24 * len(LEADS_HOURS)


def _minute(when: datetime) -> int:
    return int(when.timestamp() // 60)


def _number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def temp_at(points: list[Any], when: datetime) -> float | None:
    """The forecast's outdoor temperature at ``when``, between its two nearest points."""
    before = after = None
    for p in points:
        if p.time <= when and (before is None or p.time > before.time):
            before = p
        if p.time >= when and (after is None or p.time < after.time):
            after = p
    if before is None or after is None or after.time - before.time > MAX_GAP:
        return None
    span = (after.time - before.time).total_seconds()
    share = (when - before.time).total_seconds() / span if span else 0.0
    value = before.outdoor_temp + share * (after.outdoor_temp - before.outdoor_temp)
    return round(float(value), 1) if _number(value) else None


class ForecastSources:
    """Saves, scores and ranks the weather services' outdoor forecasts."""

    def __init__(self) -> None:
        self._pending: list[list[Any]] = []  # [target minute, lead h, {entity: forecast F}]
        self._rows: list[list[Any]] = []  # [target minute, lead h, measured F, {entity: forecast F}]
        self._last_hour: str | None = None
        self.leader: str | None = None  # the service in use, once one has earned it

    # ── Saving and scoring ───────────────────────────────────────────

    def due(self, now: datetime) -> bool:
        """Whether this clock hour's forecasts are still to be saved."""
        return now.astimezone(UTC).strftime("%Y-%m-%dT%H") != self._last_hour

    def record(self, now: datetime, forecasts: dict[str, list[Any]]) -> None:
        """Save what each service says now about each lead time."""
        self._last_hour = now.astimezone(UTC).strftime("%Y-%m-%dT%H")
        for lead in LEADS_HOURS:
            target = now + timedelta(hours=lead)
            said = {entity: t for entity, points in forecasts.items() if (t := temp_at(points, target)) is not None}
            if said:
                self._pending.append([_minute(target), lead, said])

    def score(self, now: datetime, measured: float | None) -> None:
        """Settle the forecasts whose time has come against the outdoor sensor."""
        minute = _minute(now)
        waiting = []
        for target, lead, said in self._pending:
            if minute < target:
                waiting.append([target, lead, said])
            elif measured is not None and minute - target <= MATCH_MIN:
                self._rows.append([target, lead, round(float(measured), 1), said])
        self._pending = waiting
        oldest = minute - KEEP_DAYS * 1440
        self._rows = [r for r in self._rows if r[0] >= oldest][-_MAX_ROWS:]

    # ── Ranking ──────────────────────────────────────────────────────

    def _judged(self, now: datetime, entities: list[str]) -> list[list[Any]]:
        """Recent rows every one of ``entities`` had a forecast for."""
        oldest = _minute(now) - JUDGE_DAYS * 1440
        return [r for r in self._rows if r[0] >= oldest and all(e in r[3] for e in entities)]

    @staticmethod
    def _miss(rows: list[list[Any]], entity: str) -> float:
        return sum(abs(r[3][entity] - r[2]) for r in rows) / len(rows)

    @staticmethod
    def _days(rows: list[list[Any]]) -> int:
        return len({r[0] // 1440 for r in rows})

    def current(self, configured: list[str]) -> str | None:
        """The service in use: the one that earned it, else the owner's first."""
        if self.leader in configured:
            return self.leader
        return configured[0] if configured else None

    def order(self, configured: list[str]) -> list[str]:
        """``configured`` with the service in use first; the rest stay fallbacks in the owner's order."""
        first = self.current(configured)
        return [first, *(e for e in configured if e != first)] if first is not None else []

    def choose(self, now: datetime, configured: list[str]) -> str | None:
        """Hand over to a service that has clearly done better. Returns it, or None for no change."""
        used = self.current(configured)
        best: tuple[float, str] | None = None
        for other in configured:
            if other == used or used is None:
                continue
            rows = self._judged(now, [used, other])
            if len(rows) < MIN_SAMPLES or self._days(rows) < MIN_DAYS:
                continue
            mine, theirs = self._miss(rows, used), self._miss(rows, other)
            if theirs <= mine * SWITCH_RATIO and mine - theirs >= SWITCH_MARGIN_F:
                share = theirs / mine
                if best is None or share < best[0]:
                    best = (share, other)
        if best is None:
            return None
        self.leader = best[1]
        return self.leader

    def summary(self, now: datetime, configured: list[str]) -> dict[str, Any] | None:
        """How far each service has missed by, on the same hours, for the panel."""
        oldest = _minute(now) - JUDGE_DAYS * 1440
        heard = [e for e in configured if any(r[0] >= oldest and e in r[3] for r in self._rows)]
        rows = self._judged(now, heard) if heard else []
        if not rows:
            return None
        sources = []
        for entity in heard:
            leads = []
            for lead in LEADS_HOURS:
                at_lead = [r for r in rows if r[1] == lead]
                if at_lead:
                    leads.append({"lead": lead, "mae": round(self._miss(at_lead, entity), 2)})
            sources.append(
                {
                    "entity_id": entity,
                    "mae": round(self._miss(rows, entity), 2),
                    "bias": round(sum(r[3][entity] - r[2] for r in rows) / len(rows), 2),
                    "leads": leads,
                }
            )
        return {
            "using": self.current(configured),
            "days": self._days(rows),
            "days_needed": MIN_DAYS,
            "samples": len(rows),
            "sources": sources,
        }

    # ── Persistence ──────────────────────────────────────────────────

    def to_dict(self) -> dict[str, Any]:
        return {"pending": self._pending, "rows": self._rows, "last_hour": self._last_hour, "leader": self.leader}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ForecastSources:
        log = cls()
        if not isinstance(data, dict):
            return log

        def said(value: Any) -> bool:
            return isinstance(value, dict) and bool(value) and all(_number(v) for v in value.values())

        def stamped(row: Any, length: int) -> bool:
            return isinstance(row, list) and len(row) == length and _number(row[0]) and row[1] in LEADS_HOURS

        log._pending = [p for p in data.get("pending") or [] if stamped(p, 3) and said(p[2])]
        log._rows = [r for r in data.get("rows") or [] if stamped(r, 4) and _number(r[2]) and said(r[3])][-_MAX_ROWS:]
        last = data.get("last_hour")
        log._last_hour = last if isinstance(last, str) else None
        leader = data.get("leader")
        log.leader = leader if isinstance(leader, str) else None
        return log
