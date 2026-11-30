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
from datetime import datetime, timedelta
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


# After the fan stops, the thermostat's reading takes about this long to come
# back to what it shows in still air.
FAN_SETTLE_MINUTES = 30
# How much each still-air cycle moves the remembered gap between the
# thermostat and the rooms: about the last twenty minutes at five-minute cycles.
GAP_WEIGHT = 0.25
# Actions with nothing running. Only these say what the thermostat reads in
# still air.
STILL_ACTIONS = (None, "idle", "off")


class FanHold:
    """Stands in for the thermostat's reading while only the fan is running.

    With the blower on and no heating or cooling, the air at the thermostat
    is swapped for air from the rest of the house and its reading moves
    toward the rooms. In the house this was written for it fell about 1.4 F
    an hour through fan-only runs while the rooms drifted as they always do,
    and came back over the half hour after the fan stopped. None of that is
    the house changing temperature.

    So while the fan runs alone, and until it has settled afterwards, the
    thermostat is taken to sit where it last sat relative to the rooms with
    the air still. With no room sensors there is nothing to stand in with:
    the reading passes through and ``active`` says not to learn from it.
    """

    def __init__(self) -> None:
        self._gap: float | None = None  # thermostat minus rooms, in still air
        self._settle_until: datetime | None = None
        self.active = False  # fan-only now, or settling after it
        self.held = False  # the reading returned this cycle is a stand-in
        self.released = False  # first cycle back on the real reading

    def track(self, hvac_action: str | None, now: datetime) -> None:
        """Note what the system is doing this cycle, without a reading to judge."""
        if hvac_action == "fan":
            self._settle_until = now + timedelta(minutes=FAN_SETTLE_MINUTES)
        elif hvac_action not in STILL_ACTIONS:
            # Heating or cooling: the reading the model has always learned
            # those from, so the hold ends at once.
            self._settle_until = None
        elif self._settle_until is not None and now >= self._settle_until:
            self._settle_until = None
        self.active = self._settle_until is not None

    def reading(
        self,
        thermostat_temp: float | None,
        rooms_temp: float | None,
        hvac_action: str | None,
        now: datetime,
    ) -> float | None:
        """The thermostat's reading to average this cycle.

        ``rooms_temp`` is the mean of the room sensors, None without any.
        A thermostat reading of None (the caller left it out) stays None.
        """
        was_held = self.held
        self.track(hvac_action, now)
        self.held = False
        value = thermostat_temp
        if thermostat_temp is not None:
            if self.active:
                if self._gap is not None and rooms_temp is not None:
                    self.held = True
                    value = rooms_temp + self._gap
            elif rooms_temp is None:
                self._gap = None
            elif hvac_action in STILL_ACTIONS:
                gap = thermostat_temp - rooms_temp
                self._gap = gap if self._gap is None else self._gap + GAP_WEIGHT * (gap - self._gap)
        self.released = was_held and not self.held
        return value

    @property
    def unsettled(self) -> bool:
        """The thermostat's reading is disturbed by the fan and nothing stands in for it."""
        return self.active and not self.held
