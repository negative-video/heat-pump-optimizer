"""The indoor temperature the integration learns from and plans with.

A thermostat reports one spot in the house, and often not even that: an
Ecobee blends in whichever remote sensor it thinks is occupied, and a
thermostat by a west window reads the afternoon sun as if the whole house
felt it. So two quantities are kept apart (H + b):

* **H, the house.** An equal-weight average of the room sensors. A sensor far
  from the rest is held out (``ReadingScreen``), and each sensor's usual
  difference from the house is remembered, so one dropping out or coming back
  does not move H. It is never weighted by occupancy. Every model learns
  from H: rates of change do not care what scale they are read on, and a
  signal that jumps whenever the thermostat changes what it blends would be
  learned as weather.
* **b, the thermostat offset.** What the thermostat reads minus H. It follows
  the comfort-setting schedule through the day (the bedroom sensor at night,
  the living room by day), so it is kept as a profile by hour of day.

A simulated thermostat runs while H + b(t) is on the wrong side of its
setpoint, because that is what the real one compares. Comfort ranges and
setpoints stay thermostat numbers, and so does the "model temperature" shown
and planned against: H + b(t).

With no room sensors H is the thermostat's own reading and b is 0.

The live cycle, the history replay, the recorder backfills and the Beestat
import all go through ``IndoorSignal.step``, so they never mix signals.

No Home Assistant imports: this is pure arithmetic, tested on its own.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo

# ── Screening one cycle of room readings ──────────────────────────────

# A reading further than this from the median of all readings is left out
# of the average. Rooms in one house routinely sit 3-5 F apart; a sensor that is
# 6 F off on its own has been moved, covered, or put somewhere it should not
# be. (One was put in a fridge for an evening and read 29 F.)
OUTLIER_F = 6.0
# Cycles a returning sensor must stay in line before it counts again: an hour
# at the five-minute interval, so its slow settling is not learned as drift.
REJOIN_CYCLES = 12
# One reading changing this much more than the others within a cycle is that
# sensor moving, not the house.
LONE_MOVE_F = 1.0


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2.0


class ReadingScreen:
    """Keeps a misbehaving sensor out of the house average.

    Called once per cycle with every room reading. Needs at least three
    readings to judge one against the rest; with fewer it passes them through.
    """

    def __init__(self) -> None:
        self._previous: dict[str, float] = {}
        self._held_out: dict[str, int] = {}

    def screen(self, readings: dict[str, float]) -> tuple[dict[str, float], bool]:
        """Return the readings to average, and whether one of them moved alone this cycle."""
        if len(readings) >= 3:
            # The median of all of them, the suspect included: with three
            # readings the "others" would be two, and their midpoint is
            # dragged by the very sensor being judged.
            middle = _median(list(readings.values()))
            for key, value in readings.items():
                if abs(value - middle) > OUTLIER_F:
                    self._held_out[key] = REJOIN_CYCLES
                elif key in self._held_out:
                    self._held_out[key] -= 1
                    if self._held_out[key] <= 0:
                        del self._held_out[key]
        kept = self.peek(readings)

        moved_alone = False
        changes = [value - self._previous[key] for key, value in kept.items() if key in self._previous]
        if len(changes) >= 3:
            typical = _median(changes)
            moved_alone = any(abs(change - typical) > LONE_MOVE_F for change in changes)

        self._previous = dict(readings)
        return kept, moved_alone

    def peek(self, readings: dict[str, float]) -> dict[str, float]:
        """The readings that would count, without judging this cycle."""
        return {k: v for k, v in readings.items() if k not in self._held_out} or dict(readings)


# ── H: the house temperature ──────────────────────────────────────────

# How fast a sensor's remembered difference from the house follows it: about a
# day at five-minute cycles. Only used while that sensor is away.
BIAS_WEIGHT = 1.0 / 288.0
# The thermostat's key when it votes in the screen.
_REFERENCE = "__thermostat__"


class HouseTemperature:
    """The equal-weight average of the room sensors, steady as sensors come and go.

    Each sensor's usual difference from the house (its bias) is remembered.
    H is the mean of ``reading - bias`` over the sensors answering, so when
    every sensor answers it is their plain mean, and when one is missing (or
    held out, or set aside while the fan runs) the others still say where the
    house is. A sensor seen for the first time takes its bias from the
    others, so it joins without a step.
    """

    def __init__(self) -> None:
        self.screen = ReadingScreen()
        self.bias: dict[str, float] = {}

    def update(
        self,
        readings: dict[str, float],
        *,
        reference: float | None = None,
        learn: bool = True,
    ) -> tuple[float | None, bool, tuple[str, ...]]:
        """Return ``(H, moved_alone, sensors used)`` for this cycle's readings.

        ``reference`` (the thermostat's reading) votes in the screen without
        being averaged, so two room sensors can still be judged against a
        third reading. With ``learn`` False nothing is remembered.
        """
        if not readings:
            return None, False, ()
        judged = dict(readings)
        if reference is not None:
            judged[_REFERENCE] = reference
        if learn:
            kept, moved_alone = self.screen.screen(judged)
        else:
            kept, moved_alone = self.screen.peek(judged), False
        kept.pop(_REFERENCE, None)
        kept = kept or dict(readings)
        known = {k: v for k, v in kept.items() if k in self.bias}
        if known:
            value = sum(v - self.bias[k] for k, v in known.items()) / len(known)
        else:
            value = sum(kept.values()) / len(kept)
        if learn:
            for key, reading in kept.items():
                gap = reading - value
                previous = self.bias.get(key)
                self.bias[key] = gap if previous is None else previous + BIAS_WEIGHT * (gap - previous)
        return value, moved_alone, tuple(sorted(kept))


# ── Fan-only running ──────────────────────────────────────────────────

# After the fan stops, a sensor at the thermostat takes about this long to
# come back to what it shows in still air.
FAN_SETTLE_MINUTES = 30
# Actions with nothing running.
STILL_ACTIONS = (None, "idle", "off")


class FanState:
    """Whether only the fan is running, or has just stopped.

    With the blower on and no heating or cooling, the air at the thermostat is
    swapped for air from the rest of the house, so anything mounted there
    reads toward the rooms. In the house this was written for the thermostat
    fell about 1.4 F an hour through fan-only runs while the rooms drifted as
    they always do, and came back over the half hour after the fan stopped.
    """

    def __init__(self) -> None:
        self._settle_until: datetime | None = None
        self.active = False

    def track(self, hvac_action: str | None, now: datetime) -> None:
        if hvac_action == "fan":
            self._settle_until = now + timedelta(minutes=FAN_SETTLE_MINUTES)
        elif hvac_action not in STILL_ACTIONS:
            # Heating or cooling moves the air too, but those are the readings
            # the model has always learned from.
            self._settle_until = None
        elif self._settle_until is not None and now >= self._settle_until:
            self._settle_until = None
        self.active = self._settle_until is not None


# ── b: the thermostat offset, by hour of day ──────────────────────────

# Each hour's offset is a running mean over about two weeks of that hour.
SLOT_WINDOW = 12 * 14


class OffsetProfile:
    """What the thermostat reads minus the house, for each local hour.

    ``at`` interpolates between hour centres, so the offset changes smoothly
    across a comfort-setting change instead of in an hourly step. An hour with
    no samples yet uses the mean of the others; with none at all it is 0.
    """

    def __init__(self, tz: tzinfo | None = None) -> None:
        self.tz = tz or UTC
        self.slots: list[float | None] = [None] * 24
        self.counts: list[int] = [0] * 24

    def record(self, sample: float, when: datetime) -> None:
        hour = when.astimezone(self.tz).hour
        self.counts[hour] += 1
        previous = self.slots[hour]
        if previous is None:
            self.slots[hour] = sample
        else:
            weight = max(1.0 / self.counts[hour], 1.0 / SLOT_WINDOW)
            self.slots[hour] = previous + weight * (sample - previous)

    @property
    def mean(self) -> float | None:
        known = [v for v in self.slots if v is not None]
        return sum(known) / len(known) if known else None

    @property
    def empty(self) -> bool:
        return all(v is None for v in self.slots)

    def at(self, when: datetime) -> float:
        mean = self.mean
        if mean is None:
            return 0.0
        local = when.astimezone(self.tz)
        position = local.hour + local.minute / 60.0 - 0.5
        lower = math.floor(position)
        frac = position - lower
        first = self.slots[lower % 24]
        second = self.slots[(lower + 1) % 24]
        first = mean if first is None else first
        second = mean if second is None else second
        return first + frac * (second - first)

    def to_dict(self) -> dict[str, Any]:
        return {"slots": [None if v is None else round(v, 4) for v in self.slots], "counts": list(self.counts)}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None, tz: tzinfo | None = None) -> OffsetProfile:
        profile = cls(tz)
        data = data or {}
        slots = data.get("slots") or []
        counts = data.get("counts") or []
        if len(slots) == 24:
            try:
                profile.slots = [None if v is None else float(v) for v in slots]
                profile.counts = [max(int(c), 0) for c in counts] if len(counts) == 24 else [0] * 24
            except (TypeError, ValueError):
                profile.slots, profile.counts = [None] * 24, [0] * 24
        return profile


# ── One cycle ─────────────────────────────────────────────────────────


@dataclass
class IndoorStep:
    """What one cycle's readings say about the house."""

    house: float | None  # H; the thermostat's reading when there are no room sensors
    offset: float | None  # this cycle's thermostat-minus-house sample, when it is a clean one
    includes_rooms: bool
    skip_learning: bool  # the change since last cycle is not the house changing temperature
    composition: str  # which sensors made H


def _zone(name: str | None) -> tzinfo:
    if not name:
        return UTC
    try:
        return ZoneInfo(name)
    except (KeyError, ValueError):
        return UTC


class IndoorSignal:
    """H and b for one house: the one place every path builds them."""

    def __init__(self, time_zone: str | None = None) -> None:
        self.time_zone = time_zone or "UTC"
        self.house = HouseTemperature()
        self.fan = FanState()
        self.profile = OffsetProfile(_zone(self.time_zone))
        self.composition: str | None = None
        self.last: IndoorStep | None = None

    def step(
        self,
        rooms: dict[str, float],
        thermostat: float | None,
        hvac_action: str | None,
        now: datetime,
        *,
        thermostat_sensors: frozenset[str] | set[str] = frozenset(),
        learn: bool = True,
    ) -> IndoorStep:
        """Build this cycle's H from the room readings and the thermostat's.

        ``rooms`` maps each answering room sensor to its °F reading.
        ``thermostat_sensors`` names the ones mounted on the thermostat, which
        are set aside while the fan runs. With ``learn`` False nothing is
        remembered (a peek for a plan made between cycles).
        """
        if learn:
            self.fan.track(hvac_action, now)
        fan = self.fan.active
        if fan and thermostat_sensors:
            rooms = {k: v for k, v in rooms.items() if k not in thermostat_sensors}
        house, moved_alone, used = self.house.update(rooms, reference=None if fan else thermostat, learn=learn)
        if house is None:
            # The thermostat is all there is. While the fan pulls its reading
            # toward the rooms there is nothing to stand in with, so those
            # cycles are not learned from.
            step = IndoorStep(thermostat, None, False, fan, "thermostat")
        else:
            sample = thermostat - house if thermostat is not None and not fan else None
            if learn and sample is not None:
                self.profile.record(sample, now)
            step = IndoorStep(house, sample, True, moved_alone, ",".join(used))
        if learn:
            if self.composition is not None and step.composition != self.composition:
                step.skip_learning = True
            self.composition = step.composition
            self.last = step
        return step

    def offset_at(self, when: datetime) -> float:
        """b at ``when``: what the thermostat is expected to read above the house."""
        return self.profile.at(when)

    def model_temperature(self, step: IndoorStep | None, when: datetime) -> float | None:
        """H + b: the house on the thermostat's scale."""
        if step is None or step.house is None:
            return None
        return step.house + self.offset_at(when) if step.includes_rooms else step.house

    def seed(self, other: IndoorSignal | None) -> None:
        """Start from what the history replay measured, where nothing is known yet."""
        if other is None:
            return
        if self.profile.empty and not other.profile.empty:
            self.profile.slots = list(other.profile.slots)
            # A handful of samples, so live readings take over quickly.
            self.profile.counts = [min(c, 12) for c in other.profile.counts]
        if not self.house.bias:
            self.house.bias = dict(other.house.bias)

    def to_dict(self) -> dict[str, Any]:
        return {
            "bias": {k: round(v, 4) for k, v in self.house.bias.items()},
            "profile": self.profile.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None, time_zone: str | None = None) -> IndoorSignal:
        signal = cls(time_zone)
        data = data or {}
        signal.profile = OffsetProfile.from_dict(data.get("profile"), _zone(signal.time_zone))
        bias = data.get("bias")
        if isinstance(bias, dict):
            try:
                signal.house.bias = {str(k): float(v) for k, v in bias.items()}
            except (TypeError, ValueError):
                signal.house.bias = {}
        # Before H + b the offset was one running mean: start every hour there.
        old = data.get("offset")
        if signal.profile.empty and isinstance(old, (int, float)):
            signal.profile.slots = [float(old)] * 24
            signal.profile.counts = [1] * 24
        return signal
