"""When the equipment starts next, and how sure that is.

A thermostat starts at a sharp point on its own reading. What is not sharp is
when the house gets there. The forecast is off by a little more every hour, and
a house that levels off just short of that point may cross it now or not for
hours. So the forecast is run three times, with the house a number of usual
misses (``spread``) nearer the start: a few for the soonest it may come, a
little for the likely time, and slightly further off for the latest.

* The likely start is not where the expected line crosses. Any wobble towards
  the start sets it off, so it comes sooner than the line says (``MIDDLE``).
* The thermostat's reading strays from the house and comes back over hours
  (``gap_left``). It decides on the reading.
* What the runs cannot know, a setpoint changed by hand above all, is a margin
  in minutes on either side. ``StartWatch`` holds each range against the start
  that came and sets the margins so that each side is missed one time in ten.

No Home Assistant imports.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

# The thermostat's gap from the house is down to a third after this long.
# Anything from 90 to 180 min does about as well.
GAP_FADE_MIN = 120.0
# How far off the forecast usually is an hour into a rest, F. It grows with
# the square root of the time. The same within a tenth for heating and
# cooling, on a thermostat's own reading and on six room sensors.
SPREAD_F = 0.47

HORIZON = timedelta(hours=12)
REFRESH = timedelta(minutes=30)
SAMPLE = timedelta(minutes=5)
# How many usual misses nearer the start, for the soonest, likely and latest.
EARLY, MIDDLE, LATE = 1.6, 0.5, -0.4
# Each side of the range is to be missed this often.
MISS = 0.1
# Minutes on either side until this home has settled ``MIN_RESULTS`` ranges:
# what 20 months of one thermostat asked for.
MARGINS_MIN = (45.0, 60.0)
MIN_RESULTS = 20
KEPT = 100
MARGIN_RANGE_MIN = (5.0, 180.0)

RUNNING = ("heating", "cooling")


def gap_left(minutes: float) -> float:
    """The share of the thermostat's present gap from the house still there after ``minutes``."""
    return math.exp(-max(minutes, 0.0) / GAP_FADE_MIN)


def spread(minutes: float) -> float:
    """How far off the forecast usually is after ``minutes`` with nothing running, F."""
    return SPREAD_F * math.sqrt(max(minutes, 0.0) / 60.0)


@dataclass
class NextStart:
    """The next start of the heating or cooling, as seen from ``made``.

    ``at`` is as likely to be early as late, and ``earliest`` to ``latest``
    holds four starts in five. ``at`` or ``latest`` is None when the start may
    not come before ``until``. ``soonest`` and ``last`` are the ends without
    the margins.
    """

    made: datetime
    until: datetime
    basis: str  # whose setpoints: "thermostat" or "plan"
    mode: str
    soonest: datetime
    last: datetime | None
    earliest: datetime
    at: datetime | None
    latest: datetime | None

    def to_dict(self) -> dict[str, Any]:
        return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in self.__dict__.items()}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NextStart:
        out = {k: datetime.fromisoformat(v) if v and k not in ("basis", "mode") else v for k, v in data.items()}
        return cls(**out)


def _first(points: list) -> tuple[datetime, str] | None:
    """When a simulation first runs the equipment, and which way."""
    return next(((p.time, p.hvac_mode) for p in points if p.hvac_running), None)


def next_start(
    now: datetime, until: datetime, basis: str, run: Callable[[float], list], margins: tuple[float, float]
) -> NextStart | None:
    """The range, from ``run(lean)``: a simulation from now, at rest, to ``until``.

    None when not even the soonest run starts.
    """
    early = _first(run(EARLY))
    if early is None:
        return None
    middle = _first(run(MIDDLE))
    late = _first(run(LATE)) if middle is not None else None
    before, after = (timedelta(minutes=m) for m in margins)
    return NextStart(
        made=now,
        until=until,
        basis=basis,
        mode=(middle or early)[1],
        soonest=early[0],
        last=late[0] if late is not None else None,
        earliest=max(now, early[0] - before),
        at=middle[0] if middle is not None else None,
        latest=late[0] + after if late is not None and late[0] + after < until else None,
    )


class StartWatch:
    """Holds each range against the start that came, and learns the margins from it.

    One range at a time: the first made in a rest is held until it is settled.
    """

    def __init__(self) -> None:
        self.open: NextStart | None = None
        # [date, min sooner than ``soonest``, min later than ``last``, min off the likely time or None, within]
        self.results: list[list] = []

    @property
    def margins(self) -> tuple[float, float]:
        """Minutes to add before and after what the simulations say."""
        if len(self.results) < MIN_RESULTS:
            return MARGINS_MIN
        lo, hi = MARGIN_RANGE_MIN
        at = min(len(self.results) - 1, math.ceil((1.0 - MISS) * (len(self.results) + 1)) - 1)
        before, after = (min(max(sorted(r[i] for r in self.results)[at], lo), hi) for i in (1, 2))
        return before, after

    def hold(self, found: NextStart | None) -> None:
        """A range was worked out while nothing ran."""
        if self.open is not None and found is not None and found.basis != self.open.basis:
            self.open = None  # another is in charge now
        if self.open is None:
            self.open = found

    def note(self, now: datetime, action: str | None, mode: str | None) -> None:
        """What the equipment is doing now."""
        found = self.open
        if found is None or now <= found.made:
            return
        if mode not in ("heat", "cool", "heat_cool"):
            self.open = None  # switched off: nothing is going to start
        elif action in RUNNING or now >= found.until:
            started = action in RUNNING
            sooner = later = 0.0
            if started:
                sooner = max(0.0, (found.soonest - now).total_seconds() / 60.0)
            if found.last is not None:
                later = max(0.0, (now - found.last).total_seconds() / 60.0)
            within = (not started or now >= found.earliest - SAMPLE) and (
                found.latest is None or now <= found.latest + SAMPLE
            )
            off = round((now - found.at).total_seconds() / 60.0) if started and found.at is not None else None
            row = [found.made.date().isoformat(), round(sooner), round(later), off, within]
            self.results = [*self.results, row][-KEPT:]
            self.open = None

    def score(self) -> dict[str, Any] | None:
        """How the ranges have done, or None with too few to say."""
        if len(self.results) < MIN_RESULTS:
            return None
        off = sorted(abs(r[3]) for r in self.results if r[3] is not None)
        return {
            "count": len(self.results),
            "within": sum(bool(r[4]) for r in self.results),
            "typical_off_min": off[len(off) // 2] if off else None,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "open": self.open.to_dict() if self.open is not None else None,
            "results": [list(r) for r in self.results],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> StartWatch:
        out = cls()
        if data:
            out.open = NextStart.from_dict(data["open"]) if data.get("open") else None
            out.results = [list(r) for r in data.get("results") or []]
        return out
