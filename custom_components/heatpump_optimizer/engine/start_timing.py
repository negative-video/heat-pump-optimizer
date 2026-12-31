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
  on either side. It grows with the square root of the time to that end of the
  range (``reach``): a start half an hour off is known far better than one six
  hours off. ``StartWatch`` holds each range against the start that came and
  sets the margins so that each side is missed one time in ten, for each
  quarter of the day apart: a night is quieter than an afternoon.
* The same record gives the narrower range that holds half the starts
  (``usual_from`` to ``usual_to``), and moves the likely time to where the
  starts of that quarter of the day really fell (``likely``).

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
# What a range is given per ``reach`` of its lead until this home has settled
# ``MIN_RESULTS`` ranges: what 20 months of one thermostat asked for.
# Minutes before the soonest run and after the latest, then where a quarter,
# half and three quarters of the starts fell around the likely run.
LEARNED = (3.7, 3.9, -3.4, 0.0, 2.6)
MIN_RESULTS = 20
KEPT = 400
HELD = 24
MARGIN_RANGE_MIN = (5.0, 180.0)
# A lead shorter than this counts as this long, min.
LEAD_FLOOR = 15.0

RUNNING = ("heating", "cooling")


def gap_left(minutes: float) -> float:
    """The share of the thermostat's present gap from the house still there after ``minutes``."""
    return math.exp(-max(minutes, 0.0) / GAP_FADE_MIN)


def spread(minutes: float) -> float:
    """How far off the forecast usually is after ``minutes`` with nothing running, F."""
    return SPREAD_F * math.sqrt(max(minutes, 0.0) / 60.0)


def reach(minutes: float | None) -> float:
    """What a miss is measured in: the square root of the minutes ahead."""
    return math.sqrt(max(minutes or 0.0, LEAD_FLOOR))


def part(hour: int | None) -> int:
    """The quarter of the day an hour is in: 9 PM to 3 AM, to 9 AM, to 3 PM, to 9 PM."""
    return ((hour or 0) - 21) % 24 // 6


def _quantile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(share * (len(ordered) + 1)) - 1))]


@dataclass
class NextStart:
    """The next start of the heating or cooling, as seen from ``made``.

    ``likely`` is as likely to be early as late, ``usual_from`` to ``usual_to``
    holds half the starts and ``earliest`` to ``latest`` four in five. ``at``
    or ``latest`` is None when the start may not come before ``until``.
    ``soonest``, ``at`` and ``last`` are what the runs said, before anything
    learned from past starts. ``hour`` is the local hour it was made in.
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
    hour: int | None = None
    likely: datetime | None = None
    usual_from: datetime | None = None
    usual_to: datetime | None = None

    def to_dict(self) -> dict[str, Any]:
        return {k: v.isoformat() if isinstance(v, datetime) else v for k, v in self.__dict__.items()}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> NextStart:
        known = cls.__dataclass_fields__
        out = {
            k: datetime.fromisoformat(v) if isinstance(v, str) and k not in ("basis", "mode") else v
            for k, v in data.items()
            if k in known
        }
        out.setdefault("likely", out.get("at"))
        return cls(**out)


def _first(points: list) -> tuple[datetime, str] | None:
    """When a simulation first runs the equipment, and which way."""
    return next(((p.time, p.hvac_mode) for p in points if p.hvac_running), None)


def next_start(
    now: datetime,
    until: datetime,
    basis: str,
    run: Callable[[float], list],
    learned: tuple[float, float, float, float, float] = LEARNED,
    hour: int | None = None,
) -> NextStart | None:
    """The range, from ``run(lean)``: a simulation from now, at rest, to ``until``.

    ``learned`` is ``StartWatch.learned`` for this hour. None when not even
    the soonest run starts.
    """
    early = _first(run(EARLY))
    if early is None:
        return None
    middle = _first(run(MIDDLE))
    late = _first(run(LATE)) if middle is not None else None

    def lead(when: datetime) -> float:
        return reach((when - now).total_seconds() / 60.0)

    high = MARGIN_RANGE_MIN[1]
    before = timedelta(minutes=min(max(learned[0] * lead(early[0]), 0.0), high))
    earliest = max(now, early[0] - before)
    latest = likely = usual_from = usual_to = None
    if late is not None:
        latest = late[0] + timedelta(minutes=min(max(learned[1] * lead(late[0]), 0.0), high))
        latest = latest if latest < until else None
    if middle is not None:
        end = latest or until
        step = lead(middle[0])
        usual_from, likely, usual_to = (
            min(max(middle[0] + timedelta(minutes=k * step), earliest), end) for k in sorted(learned[2:5])
        )
    return NextStart(
        made=now,
        until=until,
        basis=basis,
        mode=(middle or early)[1],
        soonest=early[0],
        last=late[0] if late is not None else None,
        earliest=earliest,
        at=middle[0] if middle is not None else None,
        latest=latest,
        hour=hour,
        likely=likely,
        usual_from=usual_from,
        usual_to=usual_to,
    )


class StartWatch:
    """Holds each range against the start that came, and learns the margins from it.

    A rest's ranges are held as they are made, half an hour apart, so that
    what is learned covers a start seen from far off and from close by.
    """

    def __init__(self) -> None:
        self.held: list[NextStart] = []
        # [date, min sooner than ``soonest``, min later than ``last``, min off ``at`` or None, within,
        #  hour made, min ahead of ``soonest``, of ``last`` and of ``at`` (None without), within the usual range or None]
        # A row from before 0.19 stops after ``within``.
        self.results: list[list] = []

    @property
    def open(self) -> NextStart | None:
        """The first range of this rest."""
        return self.held[0] if self.held else None

    def learned(self, hour: int | None = None) -> tuple[float, float, float, float, float]:
        """What to give a range made in this hour, per ``reach`` of its lead: see ``LEARNED``.

        From the starts of this quarter of the day when there are enough,
        else from all of them, else what one thermostat's 20 months asked for.
        """
        rows = [r for r in self.results if len(r) >= 10]
        mine = [r for r in rows if part(r[5]) == part(hour)]
        rows = mine if len(mine) >= MIN_RESULTS else rows
        if len(rows) < MIN_RESULTS:
            return LEARNED
        low = MARGIN_RANGE_MIN[0]
        before = _quantile([max(r[1], low) / reach(r[6]) for r in rows], 1.0 - MISS)
        after = _quantile([max(r[2], low) / reach(r[7]) for r in rows], 1.0 - MISS)
        off = [r[3] / reach(r[8]) for r in rows if r[3] is not None and r[8] is not None]
        if len(off) < MIN_RESULTS:
            return (before, after, *LEARNED[2:])
        return (before, after, *(_quantile(off, share) for share in (0.25, 0.5, 0.75)))

    def hold(self, found: NextStart | None) -> None:
        """A range was worked out while nothing ran."""
        if found is None:
            return
        if self.held and found.basis != self.held[0].basis:
            self.held = []  # another is in charge now
        if not self.held or (found.made - self.held[-1].made >= REFRESH and len(self.held) < HELD):
            self.held = [*self.held, found]

    def note(self, now: datetime, action: str | None, mode: str | None) -> None:
        """What the equipment is doing now."""
        first = self.open
        if first is None or now <= first.made:
            return
        if mode not in ("heat", "cool", "heat_cool"):
            self.held = []  # switched off: nothing is going to start
            return
        started = action in RUNNING
        # A start settles every range of the rest; without one, each waits for its own end.
        due = [f for f in self.held if now > f.made and (started or now >= f.until)]
        if not due:
            return
        rows = [self._row(found, now, started) for found in due]
        self.results = [*self.results, *rows][-KEPT:]
        self.held = [] if started else [f for f in self.held if all(f is not d for d in due)]

    @staticmethod
    def _row(found: NextStart, now: datetime, started: bool) -> list:
        def ahead(when: datetime | None) -> int | None:
            return None if when is None else round((when - found.made).total_seconds() / 60.0)

        sooner = later = 0.0
        if started:
            sooner = max(0.0, (found.soonest - now).total_seconds() / 60.0)
        if found.last is not None:
            later = max(0.0, (now - found.last).total_seconds() / 60.0)
        within = (not started or now >= found.earliest - SAMPLE) and (
            found.latest is None or now <= found.latest + SAMPLE
        )
        off = round((now - found.at).total_seconds() / 60.0) if started and found.at is not None else None
        usual = None
        if found.usual_from is not None and found.usual_to is not None:
            usual = started and found.usual_from - SAMPLE <= now <= found.usual_to + SAMPLE
        return [
            found.made.date().isoformat(), round(sooner), round(later), off, within,
            found.hour, ahead(found.soonest), ahead(found.last), ahead(found.at), usual,
        ]  # fmt: skip

    def score(self) -> dict[str, Any] | None:
        """How the ranges have done, or None with too few to say."""
        if len(self.results) < MIN_RESULTS:
            return None
        off = sorted(abs(r[3]) for r in self.results if r[3] is not None)
        usual = [r[9] for r in self.results if len(r) >= 10 and r[9] is not None]
        return {
            "count": len(self.results),
            "within": sum(bool(r[4]) for r in self.results),
            "typical_off_min": off[len(off) // 2] if off else None,
            "usual_count": len(usual),
            "usual_within": sum(usual),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "held": [found.to_dict() for found in self.held],
            "results": [list(r) for r in self.results],
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> StartWatch:
        out = cls()
        if data:
            held = data.get("held") or ([data["open"]] if data.get("open") else [])
            out.held = [NextStart.from_dict(found) for found in held]
            out.results = [list(r) for r in data.get("results") or []]
        return out
