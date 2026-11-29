"""The indoor temperature the model learns from, forecasts and plans against.

A thermostat reports one spot in the house, and often not even that: an
Ecobee blends in whichever remote sensor it thinks is occupied, and a
thermostat by a west window reads the afternoon sun as if the whole house
felt it. When room sensors are configured, the model follows the average of
all of them instead.

The thermostat still acts on its own reading, and comfort ranges and
setpoints are thermostat numbers. So the average is shifted by the long-run
difference between the thermostat and the average: the signal moves like the
house, on the thermostat's scale. Day-to-day wobble in that difference (the
sun on the thermostat's wall, a remote sensor taking over at night) is
averaged away, which is the point.

No Home Assistant imports: this is pure arithmetic, tested on its own.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# The offset is a running mean over this many cycles: one day at the
# five-minute update interval, so one day's swing cannot move it far.
OFFSET_WINDOW_SAMPLES = 288


@dataclass
class IndoorSignal:
    """Tracks the thermostat-to-house offset and produces the model's indoor temperature."""

    offset: float | None = None
    samples: int = 0
    composition: str | None = None
    composition_changed: bool = False

    def update(
        self,
        thermostat_temp: float | None,
        house_temp: float | None,
        *,
        includes_rooms: bool,
        composition: str | None = None,
    ) -> float | None:
        """Return the model's indoor temperature for this cycle.

        ``thermostat_temp`` is the thermostat's own reading. ``house_temp`` is
        the unsmoothed average of every configured indoor sensor (the
        thermostat among them), ``includes_rooms`` says whether anything
        other than the thermostat is in it, and ``composition`` names what
        went into it, so a sensor joining or leaving can be noticed.
        """
        if house_temp is None or not includes_rooms:
            # No room sensors answering: the thermostat is all there is.
            value = thermostat_temp if thermostat_temp is not None else house_temp
            composition = "thermostat"
        else:
            if thermostat_temp is not None:
                difference = thermostat_temp - house_temp
                self.samples += 1
                if self.offset is None:
                    self.offset = difference
                else:
                    weight = max(1.0 / self.samples, 1.0 / OFFSET_WINDOW_SAMPLES)
                    self.offset += weight * (difference - self.offset)
            value = house_temp + (self.offset or 0.0)

        self.composition_changed = self.composition is not None and composition != self.composition
        self.composition = composition
        return value

    def seed(self, offset: float | None) -> None:
        """Start from an offset measured elsewhere (the history replay), if none is known yet."""
        if offset is not None and self.offset is None:
            self.offset = float(offset)

    def to_dict(self) -> dict[str, Any]:
        return {"offset": self.offset, "samples": self.samples}

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> IndoorSignal:
        data = data or {}
        offset = data.get("offset")
        try:
            offset = None if offset is None else float(offset)
            samples = int(data.get("samples") or 0)
        except (TypeError, ValueError):
            offset, samples = None, 0
        return cls(offset=offset, samples=max(samples, 0))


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
    """Keeps a misbehaving sensor out of the whole-house average.

    Called once per cycle with every reading that would go into the average.
    Needs at least three readings to judge one against the rest; with fewer
    it passes them through.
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
        kept = {k: v for k, v in readings.items() if k not in self._held_out} or dict(readings)

        moved_alone = False
        changes = [value - self._previous[key] for key, value in kept.items() if key in self._previous]
        if len(changes) >= 3:
            typical = _median(changes)
            moved_alone = any(abs(change - typical) > LONE_MOVE_F for change in changes)

        self._previous = dict(readings)
        return kept, moved_alone
