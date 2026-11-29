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
