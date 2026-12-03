"""Strip heat from supply duct temperature.

Compressor-only heat settles the supply air at one temperature; resistance
strips lift it by a further 20 F or more and hold it there. The detector
learns the compressor-only level and reports strips while the duct sits well
above it.

Fixed thresholds do not work. Where the probe sits decides the numbers: on
this project's reference house compressor-only supply is about 79 F and
strips hold 100 to 108 F, so a 110 F threshold never trips and a
"100 F and still rising" rule trips for the forty seconds of the rise.

Pure: fed one sample at a time, no Home Assistant imports.
"""

from __future__ import annotations

import statistics

# Readings outside this range are a failed probe, not a temperature.
PLAUSIBLE_MIN_F = 20.0
PLAUSIBLE_MAX_F = 160.0

# Strips are on when the duct is this far above the compressor-only level,
# and off again when it falls back inside the lower margin.
STRIP_ON_MARGIN_F = 12.0
STRIP_OFF_MARGIN_F = 6.0

# No compressor-only supply runs this hot, learned level or not.
ABSOLUTE_STRIP_F = 115.0

# A heating run needs this long before its supply air counts as settled.
SETTLE_MIN = 8.0

# Samples further apart than this belong to different runs.
MAX_GAP_MIN = 20.0

# The compressor-only level moves with outdoor temperature (a warmer day
# gives warmer supply air), so it is kept per outdoor band.
OUTDOOR_BAND_F = 10.0

# Settled compressor-only samples kept per band, and how many make it learned.
# One run is not enough: a single evening once taught a level that a defrost
# had dragged down, and the duct's recovery read as strips.
MAX_SAMPLES_PER_BAND = 120
MIN_LEARNED_SAMPLES = 12
MIN_LEARNED_RUNS = 3

# A defrost cycle drops the supply air 10 to 20 F for a few minutes, then it
# climbs back. Samples this far below the run's settled level, and for a
# while after, are neither learned nor taken as the run's level.
DIP_DROP_F = 6.0
DIP_HOLDOFF_MIN = 15.0

# Extra margin per band of distance when the level comes from another band.
BORROWED_SLACK_F = 4.0

# The level is a low quartile of the kept samples: strip samples that slip
# in sit at the top.
LEVEL_QUANTILE = 0.25


def _band(outdoor_f: float | None) -> int | None:
    if outdoor_f is None:
        return None
    return int(outdoor_f // OUTDOOR_BAND_F)


class DuctStripDetector:
    """Learns the compressor-only supply temperature and flags strip heat."""

    def __init__(self) -> None:
        # outdoor band -> settled compressor-only duct samples, oldest first
        self._bands: dict[int, list[float]] = {}
        # outdoor band -> how many separate heating runs gave it samples
        self._band_runs: dict[int, int] = {}
        self._run_start_ts: float | None = None
        self._run_settled: list[float] = []
        self._run_bands: set[int] = set()
        self._dip_until_ts: float | None = None
        self._last_ts: float | None = None
        self._strip_on = False
        self._last_result: bool | None = None

    # -- learned level -------------------------------------------------

    def _learned_bands(self) -> dict[int, list[float]]:
        return {
            b: v
            for b, v in self._bands.items()
            if len(v) >= MIN_LEARNED_SAMPLES and self._band_runs.get(b, 0) >= MIN_LEARNED_RUNS
        }

    @property
    def is_learned(self) -> bool:
        return bool(self._learned_bands())

    def compressor_level_f(self, outdoor_f: float | None = None) -> float | None:
        """Learned compressor-only supply temperature near this outdoor temperature.

        The nearest learned band answers; None until one is learned.
        """
        found = self._level(outdoor_f)
        return None if found is None else found[0]

    def _level(self, outdoor_f: float | None) -> tuple[float, int] | None:
        """``(level, bands away)`` from the nearest learned band."""
        learned = self._learned_bands()
        if not learned:
            return None
        want = _band(outdoor_f)
        if want is None:
            pool, away = [x for v in learned.values() for x in v], 0
        else:
            nearest = min(learned, key=lambda b: (abs(b - want), b))
            pool, away = learned[nearest], abs(nearest - want)
        # Defrost dips kept before they were screened out sit far below the
        # rest; leave them out so they cannot pull the level down.
        middle = statistics.median(pool)
        ordered = sorted(x for x in pool if x >= middle - DIP_DROP_F)
        return ordered[int(LEVEL_QUANTILE * (len(ordered) - 1))], away

    def _reference(self, outdoor_f: float | None) -> tuple[float, float] | None:
        """``(level, slack)`` to compare with: learned, else this run's settled level.

        A level borrowed from another outdoor band gets slack, so warmer
        weather's warmer supply air is learned instead of called strips.
        """
        found = self._level(outdoor_f)
        if found is not None:
            return found[0], BORROWED_SLACK_F * found[1]
        if len(self._run_settled) >= 2:
            return statistics.median(self._run_settled), 0.0
        return None

    # -- feed ----------------------------------------------------------

    def update(
        self,
        ts: float,
        duct_f: float | None,
        heating: bool,
        outdoor_f: float | None = None,
    ) -> bool | None:
        """Feed one sample; True/False for strips, None when it cannot tell.

        ``ts`` is epoch seconds. Calling again with the same ``ts`` returns
        the same answer without counting the sample twice.
        """
        if self._last_ts is not None and ts <= self._last_ts:
            return self._last_result

        gap_min = (ts - self._last_ts) / 60.0 if self._last_ts is not None else None
        self._last_ts = ts

        if not heating:
            self._end_run()
            self._last_result = False
            return False

        if gap_min is None or gap_min > MAX_GAP_MIN or self._run_start_ts is None:
            self._end_run()
            self._run_start_ts = ts

        if duct_f is None or not (PLAUSIBLE_MIN_F <= duct_f <= PLAUSIBLE_MAX_F):
            # A dead probe says nothing either way; keep the run, drop the answer.
            self._last_result = None
            return None

        run_min = (ts - self._run_start_ts) / 60.0
        found = self._reference(outdoor_f)
        reference, slack = found if found is not None else (None, 0.0)

        # A defrost dip, or the climb back from one: say what the duct shows,
        # but learn nothing from it.
        settled_level = statistics.median(self._run_settled) if self._run_settled else reference
        if settled_level is not None and duct_f < settled_level - DIP_DROP_F and run_min >= SETTLE_MIN:
            self._dip_until_ts = ts + DIP_HOLDOFF_MIN * 60.0
        in_dip = self._dip_until_ts is not None and ts <= self._dip_until_ts

        if duct_f >= ABSOLUTE_STRIP_F:
            self._strip_on = True
        elif reference is not None:
            if duct_f >= reference + STRIP_ON_MARGIN_F + slack:
                self._strip_on = True
            elif duct_f < reference + STRIP_OFF_MARGIN_F + slack:
                self._strip_on = False
        else:
            self._strip_on = False

        if not self._strip_on and not in_dip and run_min >= SETTLE_MIN:
            # Anything not flagged may move the level, so it can follow the season.
            self._run_settled.append(duct_f)
            band = _band(outdoor_f)
            if band is not None:
                kept = self._bands.setdefault(band, [])
                kept.append(duct_f)
                if len(kept) > MAX_SAMPLES_PER_BAND:
                    del kept[: len(kept) - MAX_SAMPLES_PER_BAND]
                if band not in self._run_bands:
                    self._run_bands.add(band)
                    self._band_runs[band] = self._band_runs.get(band, 0) + 1

        if reference is None and not self._strip_on:
            # Nothing to compare with yet.
            self._last_result = None
            return None
        self._last_result = self._strip_on
        return self._strip_on

    def _end_run(self) -> None:
        self._run_start_ts = None
        self._run_settled = []
        self._run_bands = set()
        self._dip_until_ts = None
        self._strip_on = False

    def adopt(self, other: DuctStripDetector) -> None:
        """Take another detector's learned level; the run in progress is kept."""
        self._bands = {b: list(v) for b, v in other._bands.items()}
        self._band_runs = dict(other._band_runs)

    # -- persistence ---------------------------------------------------

    def to_dict(self) -> dict:
        return {
            "bands": {str(b): [round(v, 2) for v in vals] for b, vals in self._bands.items()},
            "runs": {str(b): n for b, n in self._band_runs.items()},
        }

    @classmethod
    def from_dict(cls, data: dict | None) -> DuctStripDetector:
        det = cls()
        for key, vals in ((data or {}).get("bands") or {}).items():
            try:
                band = int(key)
                kept = [float(v) for v in vals][-MAX_SAMPLES_PER_BAND:]
            except (TypeError, ValueError):
                continue
            det._bands[band] = [v for v in kept if PLAUSIBLE_MIN_F <= v <= PLAUSIBLE_MAX_F]
        # Stores from before runs were counted have none: those bands learn
        # again over the next few runs, keeping their samples.
        for key, n in ((data or {}).get("runs") or {}).items():
            try:
                det._band_runs[int(key)] = max(0, int(n))
            except (TypeError, ValueError):
                continue
        return det


def replay_duct_strips(
    samples: list[tuple[float, float | None, bool, float | None]],
    learned: DuctStripDetector | None = None,
) -> list[bool]:
    """Strip heat over a stretch of history, from the duct probe.

    ``samples`` are ``(epoch seconds, duct F, heating, outdoor F)`` in time
    order. With a detector that has already learned the compressor-only
    level, its level is used throughout. Otherwise the history is read
    twice: once to learn the level, once to apply it from the first sample,
    so the early runs are not missed. A live detector that has not learned
    yet takes the level history taught, instead of guessing from its first
    run. Samples it cannot judge count as off.
    """
    if learned is not None and learned.is_learned:
        seed = learned.to_dict()
    else:
        first = DuctStripDetector()
        for ts, duct, heating, outdoor in samples:
            first.update(ts, duct, heating, outdoor)
        seed = first.to_dict()
        if learned is not None and first.is_learned:
            learned.adopt(first)
    detector = DuctStripDetector.from_dict(seed)
    return [bool(detector.update(ts, duct, heating, outdoor)) for ts, duct, heating, outdoor in samples]


# ── What the thermostat itself reports ──────────────────────────────

# Home Assistant's climate model has no "strip heat is running" state, so
# integrations that know put it in an attribute of their own. Each entry is
# (attribute, how to read it). "list" is a comma-separated equipment list,
# as the Ecobee cloud integration's ``equipment_running`` ("auxHeat1,fan").
THERMOSTAT_STRIP_ATTRIBUTES: tuple[tuple[str, str], ...] = (
    ("equipment_running", "list"),
    ("aux", "bool"),
)
_STRIP_WORDS = ("aux", "emergency", "emheat", "strip")
_LEGACY_ACTIONS = ("aux_heating", "emergency_heating")


def thermostat_strip_attribute(attributes: dict | None) -> str | None:
    """Name of the attribute this thermostat reports strip heat in, if any."""
    attrs = attributes or {}
    for name, _kind in THERMOSTAT_STRIP_ATTRIBUTES:
        if name in attrs and attrs[name] is not None:
            return name
    return None


def strip_from_thermostat(attributes: dict | None) -> bool | None:
    """Strip heat as the thermostat reports it; None when it does not say.

    A thermostat that lists its running equipment is taken at its word both
    ways. The old ``aux_heat`` flag and aux values of ``hvac_action`` only
    ever count as a yes: integrations left them reading "off" while strips ran.
    """
    attrs = attributes or {}
    for name, kind in THERMOSTAT_STRIP_ATTRIBUTES:
        value = attrs.get(name)
        if name not in attrs or value is None:
            continue
        if kind == "list":
            tokens = [t.strip().lower() for t in str(value).split(",")]
            return any(t.startswith(_STRIP_WORDS) for t in tokens if t)
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in ("on", "off", "true", "false"):
            return value.lower() in ("on", "true")
    if attrs.get("hvac_action") in _LEGACY_ACTIONS:
        return True
    legacy = attrs.get("aux_heat")
    if legacy is True or (isinstance(legacy, str) and legacy.lower() == "on"):
        return True
    return None
