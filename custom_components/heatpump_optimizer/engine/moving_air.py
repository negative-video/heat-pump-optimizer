"""What the sensors read apart from the house while air is being blown.

When heating, cooling or the fan starts, the air that has been standing in the
ducts comes out first, and the air near a sensor moves before the walls do. So
the reading goes its own way for a while and comes back once the air is still:

    reading = house + f1 * u1 + f2 * u2
    u' = (1 - u) / tau while blowing, -u / tau after

with one fast and one slow ``tau``. The two ``f`` are learned per house for
heating, cooling and the fan, from how the reading moved over the first 40
minutes of a run beside what the house model says the run should have done.
They have either sign: at a thermostat in a hallway the reading dips when heat
starts, beside a register it dips and then warms ahead of the house.

It is the reading and not the house, so it is no part of the house's rates.
"""

from __future__ import annotations

import math
from collections.abc import Callable

KINDS = {"heating": "air_heat", "cooling": "air_cool", "fan": "air_fan"}
MODES = {"heat": "air_heat", "cool": "air_cool", "fan": "air_fan"}
MARKS_MIN = (5, 10, 20, 30, 40)  # when into a run the reading is noted
IMPORTED = ":import"  # rows of an import are kept under the kind and this: other sensors, other habits
FITTED = ("heat", "cool")  # kinds the house fit has columns for; the fan alone moves too little
REST_MIN = 30.0  # still air before a run, for its start to say anything
RECENT_RUNS = 60  # the latest runs of a kind, so new sensors are learned in weeks
MIN_RUNS = 10
TAUS_MIN = (8.0, 30.0)
N_TAUS = len(TAUS_MIN)
SHRINK = 0.02  # keeps the two from cancelling each other on little evidence
MAX_F = 3.0


def blown(action: str | None, strips: bool = False) -> str | None:
    """The kind of run ``action`` is: "heat", "cool", "fan", or None.

    Strips make the air warm enough that the reading comes back to the house,
    so a run they have joined counts as still air.
    """
    return None if strips else {"heating": "heat", "cooling": "cool", "fan": "fan"}.get(action or "")


class AirTracker:
    """Notes how the reading moves over the start of each run.

    A row is ``[F/hr before the run, outdoor, change at 5, 10, 20, 30, 40 min]``,
    None from where the run ended or strips joined.
    """

    def __init__(self) -> None:
        self.events: dict[str, list[list]] = {k: [] for k in KINDS.values()}
        self._still: list[list[float]] = []  # [minutes of still air, reading]
        self._run: list | None = None  # [action, minutes, reading at start, drift, outdoor, changes]

    def note(self, dt: float, *, action: str | None, aux: bool, reading: float | None, outdoor: float | None) -> None:
        if self._run is not None:
            run = self._run
            if action != run[0] or aux or reading is None:
                self.close()
            else:
                run[1] += dt
                while len(run[5]) < len(MARKS_MIN) and run[1] >= MARKS_MIN[len(run[5])] - 1.0:
                    run[5].append(round(reading - run[2], 2))
                if len(run[5]) == len(MARKS_MIN):
                    self.close()
                return
        if action not in KINDS:
            if reading is not None:
                self._still.append([self._still[-1][0] + dt if self._still else 0.0, reading])
                while self._still[-1][0] - self._still[0][0] > REST_MIN + 1.0:
                    self._still.pop(0)
            return
        still, self._still = self._still, []
        rested = still[-1][0] - still[0][0] if still else 0.0
        if rested < REST_MIN - 6.0 or aux or reading is None or outdoor is None:
            return
        drift = (still[-1][1] - still[0][1]) / (rested / 60.0)
        self._run = [action, 0.0, reading, round(drift, 2), round(outdoor, 1), []]

    def close(self) -> None:
        run, self._run = self._run, None
        if run is not None and run[5]:
            changes = run[5] + [None] * (len(MARKS_MIN) - len(run[5]))
            self.events[KINDS[run[0]]].append([run[3], run[4], *changes])

    def snapshot(self) -> dict[str, list[list]]:
        return {k: [list(r) for r in v] for k, v in self.events.items() if v}

    def finish(self) -> dict[str, list[list]]:
        self.close()
        return self.snapshot()

    def to_dict(self) -> dict:
        return {"events": self.events, "still": self._still, "run": self._run}

    @classmethod
    def from_dict(cls, data: dict | None) -> AirTracker:
        out = cls()
        if isinstance(data, dict):
            events = data.get("events") or {}
            out.events = {k: [list(r) for r in events.get(k) or []] for k in KINDS.values()}
            out._still = [list(s) for s in data.get("still") or []]
            out._run = list(data["run"]) if data.get("run") else None
        return out


def learn_air(runs: dict[str, list[list]], forcing: Callable[[str, float], float]) -> dict[str, dict] | None:
    """``{"heat"|"cool"|"fan": {"f": [fast, slow], "runs"}}`` for what is known, or None.

    ``runs`` holds ``AirTracker`` rows by kind, oldest first. ``forcing(mode,
    outdoor)`` is what the machine does to the house, F/hr.
    """
    out: dict[str, dict] = {}
    for mode, kind in MODES.items():
        rows = (runs.get(kind) or [])[-RECENT_RUNS:]
        a11 = a12 = a22 = b1 = b2 = 0.0
        marks = []
        for i, minutes in enumerate(MARKS_MIN):
            diffs = [
                r[2 + i] - (r[0] + (0.0 if mode == "fan" else forcing(mode, r[1]))) * minutes / 60.0
                for r in rows
                if len(r) > 2 + i and r[2 + i] is not None
            ]
            if len(diffs) < MIN_RUNS:
                break
            marks.append(len(diffs))
            fast, slow = (1.0 - math.exp(-minutes / tau) for tau in TAUS_MIN)
            total = sum(diffs)
            a11 += len(diffs) * fast * fast
            a12 += len(diffs) * fast * slow
            a22 += len(diffs) * slow * slow
            b1 += fast * total
            b2 += slow * total
        if len(marks) < 3:
            continue
        a11 += SHRINK * sum(marks)
        a22 += SHRINK * sum(marks)
        det = a11 * a22 - a12 * a12
        f = [(b1 * a22 - b2 * a12) / det, (b2 * a11 - b1 * a12) / det]
        out[mode] = {"f": [round(max(-MAX_F, min(MAX_F, v)), 2) for v in f], "runs": marks[0]}
    return out or None


class MovingAir:
    """How far the air has moved from the house, for each kind of run, step by step.

    ``units`` holds the two ``u`` of each kind. What they are worth in degrees
    is the caller's ``learned`` (``learn_air``), so one record of the runs
    serves whatever is learned later.
    """

    def __init__(self, units: dict[str, list[float]] | None = None) -> None:
        self.units = {mode: list((units or {}).get(mode) or [0.0] * N_TAUS) for mode in MODES}

    def step(self, minutes: float, mode: str | None) -> None:
        """``mode`` ("heat", "cool", "fan", or None for still air) for ``minutes``."""
        for kind, u in self.units.items():
            goal = 1.0 if kind == mode else 0.0
            for i, tau in enumerate(TAUS_MIN):
                u[i] = goal + (u[i] - goal) * math.exp(-minutes / tau)

    def apart(self, learned: dict[str, dict] | None) -> float:
        """The reading less the house, F."""
        if not learned:
            return 0.0
        return sum(f * u for mode, v in learned.items() for f, u in zip(v["f"], self.units[mode], strict=True))

    def top(self) -> list[float]:
        """The heating and cooling units, as the house fit takes them."""
        return [round(u, 3) for mode in FITTED for u in self.units[mode]]
