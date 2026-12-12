"""Checkpoints: the house or its equipment changed on a known date.

New windows, attic insulation or a new heat pump change how the house drifts,
how fast it heats and cools, or what the equipment draws. Everything learned
before that date describes a house that no longer exists. A checkpoint records
the date and what changed, so the learners start again from that day, and keeps
what was known of the old house, so the two can be compared.

This module is the record and the arithmetic. It knows nothing of Home
Assistant; the coordinator (coordinator_checkpoint.py) applies a checkpoint to
the learners.

Two kinds of change:

``envelope``   windows, insulation, air sealing. Drift and the heating and
               cooling response change; what the equipment draws does not.
``equipment``  a new heat pump or air handler. The response and the draw both
               change, and so does when backup heat comes on.
``both``       the two at once.

A checkpoint may have a work window: days the job took, during which the house
was neither the old one nor the new one. Those days are in neither era.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

KIND_ENVELOPE = "envelope"
KIND_EQUIPMENT = "equipment"
KIND_BOTH = "both"
KINDS = (KIND_ENVELOPE, KIND_EQUIPMENT, KIND_BOTH)

MAX_WORK_DAYS = 30
MAX_LABEL = 60
MAX_NOTE = 300
# Two changes closer than this cannot be told apart: the first never gets
# enough days of its own to be measured.
MIN_GAP_DAYS = 30

# The meter cross-check needs this many days on each side, at weather both saw.
CROSS_MIN_DAYS = 7
CROSS_MIN_DEGREE_DAYS = 1.0
# A change in kWh per degree-day smaller than this is within day-to-day scatter.
CROSS_NOISE = 0.10

# Where the response lines are read, when both eras were seen there.
DRIFT_COLD_F = 35.0
DRIFT_HOT_F = 90.0
# A before/after difference smaller than this share of the value is not shown as a change.
FACT_NOISE = 0.08


class CheckpointError(ValueError):
    """A checkpoint that cannot be recorded. ``code`` names why, for the caller's message."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass
class Checkpoint:
    """One dated change to the house."""

    id: str
    date: str  # local day the change began
    kind: str
    label: str
    work_days: int = 0
    note: str = ""
    created: str = ""
    # What was known of the house the day before: see ``house_facts`` in the coordinator.
    before: dict[str, Any] = field(default_factory=dict)
    # The learners as they were, so the checkpoint can be taken back.
    restore: dict[str, Any] = field(default_factory=dict)
    # False while the work window is still open: the thermal model starts
    # again once more on the day it closes.
    window_closed: bool = True

    @property
    def era_start(self) -> str:
        """First day of the house as changed: the day after the work window."""
        return (date.fromisoformat(self.date) + timedelta(days=self.work_days)).isoformat()

    @property
    def resets_equipment(self) -> bool:
        return self.kind in (KIND_EQUIPMENT, KIND_BOTH)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "date": self.date,
            "kind": self.kind,
            "label": self.label,
            "work_days": self.work_days,
            "note": self.note,
            "created": self.created,
            "before": self.before,
            "restore": self.restore,
            "window_closed": self.window_closed,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Checkpoint:
        return cls(
            id=str(data["id"]),
            date=date.fromisoformat(str(data["date"])).isoformat(),
            kind=data["kind"] if data.get("kind") in KINDS else KIND_BOTH,
            label=str(data.get("label") or ""),
            work_days=max(0, min(MAX_WORK_DAYS, int(data.get("work_days") or 0))),
            note=str(data.get("note") or ""),
            created=str(data.get("created") or ""),
            before=data.get("before") if isinstance(data.get("before"), dict) else {},
            restore=data.get("restore") if isinstance(data.get("restore"), dict) else {},
            window_closed=bool(data.get("window_closed", True)),
        )

    def summary(self) -> dict[str, Any]:
        """The checkpoint without its stored learners, for the panel and the service response."""
        return {
            "id": self.id,
            "date": self.date,
            "era_start": self.era_start,
            "kind": self.kind,
            "label": self.label,
            "work_days": self.work_days,
            "note": self.note,
        }


class CheckpointLog:
    """The checkpoints of one house, oldest first."""

    def __init__(self) -> None:
        self.items: list[Checkpoint] = []

    @property
    def latest(self) -> Checkpoint | None:
        return self.items[-1] if self.items else None

    @property
    def era_start(self) -> str | None:
        """First day of the current era, None when the house never changed."""
        return self.latest.era_start if self.items else None

    def era_of(self, day: str) -> int:
        """Which era a day belongs to: 0 before the first checkpoint, -1 inside a work window."""
        era = 0
        for n, cp in enumerate(self.items, start=1):
            if day >= cp.era_start:
                era = n
            elif day >= cp.date:
                return -1
        return era

    def check(self, day: str, kind: str, work_days: int, today: str) -> None:
        """Raise ``CheckpointError`` when this checkpoint cannot be recorded."""
        if kind not in KINDS:
            raise CheckpointError("kind", f"kind must be one of {', '.join(KINDS)}")
        try:
            when = date.fromisoformat(day)
        except ValueError as err:
            raise CheckpointError("date", "date must be a calendar day, YYYY-MM-DD") from err
        if when > date.fromisoformat(today):
            raise CheckpointError("future", "a checkpoint cannot be dated in the future")
        if not 0 <= work_days <= MAX_WORK_DAYS:
            raise CheckpointError("work_days", f"work_days must be between 0 and {MAX_WORK_DAYS}")
        last = self.latest
        if last is not None and when <= date.fromisoformat(last.era_start):
            raise CheckpointError(
                "order", f"a checkpoint must come after the last one, which took effect {last.era_start}"
            )

    def add(
        self,
        day: str,
        kind: str,
        label: str,
        *,
        today: str,
        work_days: int = 0,
        note: str = "",
        created: str = "",
        before: dict[str, Any] | None = None,
        restore: dict[str, Any] | None = None,
    ) -> Checkpoint:
        self.check(day, kind, work_days, today)
        day = date.fromisoformat(day).isoformat()  # "20261203" is a date too; store one spelling
        label = (label or "").strip()[:MAX_LABEL] or DEFAULT_LABELS[kind]
        taken = {cp.id for cp in self.items}
        cid = day
        n = 2
        while cid in taken:
            cid = f"{day}-{n}"
            n += 1
        cp = Checkpoint(
            id=cid,
            date=day,
            kind=kind,
            label=label,
            work_days=work_days,
            note=(note or "").strip()[:MAX_NOTE],
            created=created,
            before=before or {},
            restore=restore or {},
        )
        # Only the latest checkpoint can be taken back, so only it keeps the stored learners.
        for old in self.items:
            old.restore = {}
        self.items.append(cp)
        return cp

    def remove_latest(self) -> Checkpoint | None:
        return self.items.pop() if self.items else None

    def close_to_previous(self, day: str) -> bool:
        """Whether ``day`` is too soon after the last checkpoint to measure that one by itself."""
        last = self.latest
        if last is None:
            return False
        return (date.fromisoformat(day) - date.fromisoformat(last.era_start)).days < MIN_GAP_DAYS

    def to_dict(self) -> dict[str, Any]:
        return {"items": [cp.to_dict() for cp in self.items]}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> CheckpointLog:
        log = cls()
        for raw in (data or {}).get("items") or []:
            try:
                log.items.append(Checkpoint.from_dict(raw))
            except (KeyError, TypeError, ValueError):
                continue
        log.items.sort(key=lambda cp: cp.date)
        return log


DEFAULT_LABELS = {
    KIND_ENVELOPE: "Changes to the house",
    KIND_EQUIPMENT: "New equipment",
    KIND_BOTH: "Changes to the house and equipment",
}


# -- the meter's view: kWh per degree-day, before against after -----------------


def _slope(points: list[tuple[float, float]]) -> float | None:
    """kWh per degree-day through the origin."""
    sxx = sum(x * x for x, _ in points)
    return sum(x * y for x, y in points) / sxx if sxx > 0 else None


def degree_day_change(days: list[dict[str, Any]], checkpoint: str, era_start: str) -> dict[str, Any]:
    """HVAC kWh per degree-day before the checkpoint against after it.

    ``days`` are ``{"date", "kwh", "hdd", "cdd"}``. Heating and cooling are
    judged apart. Each side keeps only days as mild or as harsh as the other
    side saw, so a cold snap after the work is not set against a mild autumn
    before it. This reads the meter and nothing else: it does not know the
    setpoints changed, which is why it is the cross-check and not the figure.
    """
    out: dict[str, Any] = {}
    for mode, key in (("heat", "hdd"), ("cool", "cdd")):
        before = [(d[key], d["kwh"]) for d in days if d["date"] < checkpoint and d[key] >= CROSS_MIN_DEGREE_DAYS]
        after = [(d[key], d["kwh"]) for d in days if d["date"] >= era_start and d[key] >= CROSS_MIN_DEGREE_DAYS]
        if not after:
            continue
        if before:
            lo = max(min(x for x, _ in before), min(x for x, _ in after))
            hi = min(max(x for x, _ in before), max(x for x, _ in after))
            before = [p for p in before if lo <= p[0] <= hi]
            after = [p for p in after if lo <= p[0] <= hi]
        row: dict[str, Any] = {"days_before": len(before), "days_after": len(after)}
        b = _slope(before) if len(before) >= CROSS_MIN_DAYS else None
        a = _slope(after) if len(after) >= CROSS_MIN_DAYS else None
        if b and a is not None:
            pct = (b - a) / b
            row.update(
                before=round(b, 3),
                after=round(a, 3),
                pct=round(pct, 3),
                settled=abs(pct) > CROSS_NOISE,
            )
        out[mode] = row
    return out


# -- the house's facts, before against now --------------------------------------


def _line_at(chart: dict[str, Any] | None, mode: str, temp: float, other: dict[str, Any] | None) -> float | None:
    """A response line read at ``temp``, only where both eras observed that mode there."""
    m = (chart or {}).get(mode) or {}
    o = (other or {}).get(mode) or {}
    line = m.get("trendline")
    if not line or not m.get("temp_range") or not o.get("temp_range"):
        return None
    lo = max(m["temp_range"][0], o["temp_range"][0])
    hi = min(m["temp_range"][1], o["temp_range"][1])
    if lo > hi:
        return None
    t = min(max(temp, lo), hi)
    return line["slope"] * t + line["intercept"]


def _power_at(table: dict[str, float] | None, other: dict[str, float] | None) -> tuple[float, float] | None:
    """kW from two draw tables at the outdoor temperature nearest in both."""
    if not table or not other:
        return None
    best = min(((abs(float(a) - float(b)), a, b) for a in table for b in other), default=None)
    if best is None or best[0] > 10.0:
        return None
    return table[best[1]] / 1000.0, other[best[2]] / 1000.0


def compare_facts(before: dict[str, Any], now: dict[str, Any], *, equipment: bool) -> list[dict[str, Any]]:
    """The house's own figures before a checkpoint and now, one row each.

    A row is left out until both sides have a value. ``changed`` is False
    when the difference is too small to call. ``better`` says which way is
    an improvement, so the panel never has to guess the sign.
    """
    rows: list[dict[str, Any]] = []

    def add(key: str, b: float | None, n: float | None, unit: str, lower_is_better: bool, digits: int = 1) -> None:
        if b is None or n is None:
            return
        scale = max(abs(b), abs(n))
        changed = scale > 0 and abs(n - b) / scale > FACT_NOISE
        rows.append(
            {
                "key": key,
                "before": round(b, digits),
                "now": round(n, digits),
                "unit": unit,
                "changed": changed,
                "better": None if not changed else (n < b) == lower_is_better,
            }
        )

    add("time_constant", before.get("time_constant_h"), now.get("time_constant_h"), "h", False)
    for key, temp in (("drift_cold", DRIFT_COLD_F), ("drift_hot", DRIFT_HOT_F)):
        b = _line_at(before.get("chart"), "resist", temp, now.get("chart"))
        n = _line_at(now.get("chart"), "resist", temp, before.get("chart"))
        if b is not None and n is not None:
            add(key, abs(b), abs(n), "deg_per_h", True, 2)
    b = _line_at(before.get("chart"), "heat_1", DRIFT_COLD_F, now.get("chart"))
    n = _line_at(now.get("chart"), "heat_1", DRIFT_COLD_F, before.get("chart"))
    add("heat_rate", b, n, "deg_per_h", False, 2)
    b = _line_at(before.get("chart"), "cool_1", DRIFT_HOT_F, now.get("chart"))
    n = _line_at(now.get("chart"), "cool_1", DRIFT_HOT_F, before.get("chart"))
    if b is not None and n is not None:
        add("cool_rate", abs(b), abs(n), "deg_per_h", False, 2)
    add("kwh_per_hdd", before.get("kwh_per_hdd"), now.get("kwh_per_hdd"), "kwh_per_dd", True, 2)
    add("kwh_per_cdd", before.get("kwh_per_cdd"), now.get("kwh_per_cdd"), "kwh_per_dd", True, 2)
    if equipment:
        for mode in ("heat", "cool"):
            pair = _power_at((before.get("power") or {}).get(mode), (now.get("power") or {}).get(mode))
            if pair:
                add(f"{mode}_kw", pair[0], pair[1], "kw", True)
        add(
            "strip_kw",
            (before.get("power") or {}).get("strip_kw"),
            (now.get("power") or {}).get("strip_kw"),
            "kw",
            True,
        )
        add("aux_threshold", before.get("aux_threshold"), now.get("aux_threshold"), "deg", True, 0)
    return rows
