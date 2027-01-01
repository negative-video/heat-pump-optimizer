"""Performance profiler — builds temperature profile lookup tables from live data.

Accumulates observed HVAC performance (indoor °F/hr change vs outdoor temp)
into binned lookup tables for four modes: compressor cooling (cool_1),
compressor heating (heat_1), auxiliary heat (auxiliary_heat_1), and passive
drift (resist).

Over weeks/months of operation, this produces a measured temperature profile
from any thermostat via Home Assistant.  The profiler output is directly
consumable by PerformanceModel,
replacing the hardcoded linear COP degradation constants (ALPHA_COOL/ALPHA_HEAT)
with measured nonlinear reality.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

_LOGGER = logging.getLogger(__name__)

# ── Thresholds ────────────────────────────────────────────────────────
MIN_SAMPLES_PER_BIN = 6  # 30 min at a given outdoor temp
MIN_BINS_FOR_TRENDLINE = 5  # distinct temps for meaningful trendline
MIN_TOTAL_HOURS = 48.0  # total data before considering authoritative
OUTLIER_DELTA_THRESHOLD = 15.0  # max plausible °F/hr
OUTLIER_TEMP_CHANGE = 2.0  # max plausible °F change in one 5-min interval
INTERVAL_TOLERANCE = 0.5  # reject if interval deviates >50% from expected

# Expected outdoor temp ranges per mode (for confidence scoring)
EXPECTED_RANGES: dict[str, tuple[int, int]] = {
    "cool_1": (65, 100),
    "heat_1": (0, 55),
    "auxiliary_heat_1": (0, 35),
    "resist": (20, 90),
}

MODES = ("cool_1", "heat_1", "auxiliary_heat_1", "resist")
# The modes the overall confidence is the weakest of. Backup heat is a stage of
# heating that runs a few hours on the coldest mornings: its table is scored
# under its own name and never sets the overall number. The morning it reached
# 30 samples, its 9% took a house from 78% to "the model is not learning".
OVERALL_MODES = ("cool_1", "heat_1", "resist")

# Observations a bin needs before its recorded indoor temperature is trusted
# as that bin's anchor.
MIN_ANCHOR_SAMPLES = 3

# Smoothing of the exported delta tables. A bin's mean is shrunk toward the
# mode's trendline with the weight of this many pseudo-observations (two
# hours of samples), then averaged with its neighbours. A bin with thousands
# of observations is left essentially untouched; a bin with six is not
# allowed to claim the heat pump gains 2 F/hr of output between 47 and 48 F.
SMOOTHING_PRIOR_SAMPLES = 24.0
SMOOTHING_KERNEL = {0: 1.0, 1: 0.6, 2: 0.3}

# The displayed overall confidence is smoothed with a high-water mark so the
# number a user sees does not jitter every time a new outdoor temperature bin
# opens with a single sample.  The mark may never lead the raw value by more
# than this, so a profiler that has lost (or never restored) its bins cannot
# keep advertising a model it no longer has.
CONFIDENCE_HWM_MAX_LEAD = 0.10

# Solar condition classification
SOLAR_CONDITIONS = ("sunny", "cloudy", "night")
# Attic temp must exceed outdoor by this much (°F) during daytime to classify as sunny.
# Based on measured data: clear-sky avg attic delta = 15.2°F, cloudy avg = 7.7°F.
ATTIC_DELTA_SUNNY_THRESHOLD = 10.0


@dataclass
class BinAccumulator:
    """Running statistics for one (mode, outdoor_temp) bin."""

    sum_delta: float = 0.0
    sum_sq_delta: float = 0.0
    count: int = 0
    sum_solar: float = 0.0
    sum_sq_solar: float = 0.0
    # Indoor temperature the bin's observations were taken at. Tracked
    # separately from ``count`` because bins recorded before this existed
    # have observations with no indoor temperature attached.
    sum_indoor: float = 0.0
    indoor_count: int = 0

    @property
    def mean_indoor(self) -> float | None:
        return self.sum_indoor / self.indoor_count if self.indoor_count else None

    @property
    def mean_delta(self) -> float:
        return self.sum_delta / self.count if self.count else 0.0

    @property
    def std_delta(self) -> float:
        if self.count < 2:
            return 0.0
        variance = (self.sum_sq_delta / self.count) - (self.mean_delta**2)
        return math.sqrt(max(0.0, variance))

    def add(
        self,
        delta: float,
        solar: float | None = None,
        indoor: float | None = None,
    ) -> None:
        self.sum_delta += delta
        self.sum_sq_delta += delta * delta
        self.count += 1
        if solar is not None:
            self.sum_solar += solar
            self.sum_sq_solar += solar * solar
        if indoor is not None:
            self.sum_indoor += indoor
            self.indoor_count += 1


class PerformanceProfiler:
    """Accumulates live HVAC performance into temperature profile lookup tables.

    Usage:
        1. Call record_observation() every coordinator update cycle (5 min)
        2. Check confidence() to see if enough data has been collected
        3. Call to_performance_model() to get a PerformanceModel backed by
           measured data (or None if insufficient)
    """

    def __init__(self, expected_interval_minutes: float = 5.0) -> None:
        self._bins: dict[str, dict[int, BinAccumulator]] = {m: {} for m in MODES}
        # Solar-aware bins: _solar_bins[mode][condition][outdoor_temp]
        self._solar_bins: dict[str, dict[str, dict[int, BinAccumulator]]] = {
            m: {c: {} for c in SOLAR_CONDITIONS} for m in MODES
        }
        self._expected_interval = expected_interval_minutes
        self._previous_indoor_temp: float | None = None
        self._previous_timestamp: datetime | None = None
        self._total_observations: int = 0
        # High-water mark for the *displayed* overall confidence only.
        # Behavioral gates read confidence(raw=True); see confidence().
        self._confidence_hwm: float = 0.0

    # ── Recording ─────────────────────────────────────────────────────

    def record_observation(
        self,
        indoor_temp: float,
        outdoor_temp: float,
        hvac_action: str | None,
        hvac_mode: str,
        aux_heat_active: bool = False,
        solar_irradiance: float | None = None,
        now: datetime | None = None,
        appliance_btu: float = 0.0,
        c_air: float | None = None,
        attic_temp: float | None = None,
        sun_elevation: float | None = None,
    ) -> str:
        """Record a single observation from the coordinator update cycle.

        Returns a status string describing what happened:
        "recorded", "skipped_off", "skipped_first", "skipped_interval",
        "skipped_outlier_temp", "skipped_outlier_rate", "skipped_unclassified".
        """
        if now is None:
            now = datetime.now(UTC)

        # Gate: discard when HVAC is off entirely
        if hvac_mode == "off":
            _LOGGER.info("Profiler: skipped — hvac_mode is 'off'")
            self._previous_indoor_temp = indoor_temp
            self._previous_timestamp = now
            return "skipped_off"

        # Need a previous reading to compute delta
        if self._previous_indoor_temp is None or self._previous_timestamp is None:
            _LOGGER.info("Profiler: first observation — setting baseline")
            self._previous_indoor_temp = indoor_temp
            self._previous_timestamp = now
            return "skipped_first"

        # Compute interval
        interval_seconds = (now - self._previous_timestamp).total_seconds()
        interval_minutes = interval_seconds / 60.0

        # Reject bad intervals (restarts, gaps, etc.)
        min_interval = self._expected_interval * (1 - INTERVAL_TOLERANCE)
        max_interval = self._expected_interval * (1 + INTERVAL_TOLERANCE)
        if interval_minutes < min_interval or interval_minutes > max_interval:
            _LOGGER.info(
                "Profiler: skipped — interval %.1f min outside [%.1f, %.1f]",
                interval_minutes,
                min_interval,
                max_interval,
            )
            self._previous_indoor_temp = indoor_temp
            self._previous_timestamp = now
            return "skipped_interval"

        # Compute delta, subtracting known appliance contribution
        temp_change = indoor_temp - self._previous_indoor_temp
        delta_f_per_hr = temp_change / (interval_minutes / 60.0)
        if appliance_btu != 0.0 and c_air is not None and c_air > 0:
            appliance_drift = appliance_btu / c_air  # °F/hr from appliances
            delta_f_per_hr -= appliance_drift

        # Outlier rejection
        if abs(temp_change) > OUTLIER_TEMP_CHANGE:
            _LOGGER.info(
                "Profiler: skipped — temp change %.2f°F exceeds threshold",
                temp_change,
            )
            self._previous_indoor_temp = indoor_temp
            self._previous_timestamp = now
            return "skipped_outlier_temp"
        if abs(delta_f_per_hr) > OUTLIER_DELTA_THRESHOLD:
            _LOGGER.info(
                "Profiler: skipped — delta rate %.1f°F/hr exceeds threshold",
                delta_f_per_hr,
            )
            self._previous_indoor_temp = indoor_temp
            self._previous_timestamp = now
            return "skipped_outlier_rate"

        # Classify mode
        mode = self._classify_mode(hvac_action, hvac_mode, aux_heat_active)

        # Indoor temperature this delta was measured at (interval midpoint)
        interval_indoor = (indoor_temp + self._previous_indoor_temp) / 2.0

        self._previous_indoor_temp = indoor_temp
        self._previous_timestamp = now

        if mode is None:
            _LOGGER.info(
                "Profiler: skipped — unclassified (action=%s, mode=%s)",
                hvac_action,
                hvac_mode,
            )
            return "skipped_unclassified"

        temp_bin = round(outdoor_temp)
        if temp_bin not in self._bins[mode]:
            self._bins[mode][temp_bin] = BinAccumulator()
        self._bins[mode][temp_bin].add(delta_f_per_hr, solar_irradiance, interval_indoor)
        self._total_observations += 1

        # Solar-aware bin: classify by attic delta or sun elevation
        solar_cond = self._classify_solar_condition(
            attic_temp,
            outdoor_temp,
            sun_elevation,
        )
        if solar_cond is not None:
            cond_bins = self._solar_bins[mode][solar_cond]
            if temp_bin not in cond_bins:
                cond_bins[temp_bin] = BinAccumulator()
            cond_bins[temp_bin].add(delta_f_per_hr, solar_irradiance)

        _LOGGER.info(
            "Profiler: recorded %s observation at %d°F outdoor, solar=%s (total=%d)",
            mode,
            temp_bin,
            solar_cond or "unknown",
            self._total_observations,
        )
        return "recorded"

    @staticmethod
    def _classify_mode(
        hvac_action: str | None,
        hvac_mode: str,
        aux_heat_active: bool,
    ) -> str | None:
        """Classify observation into one of the four tracked modes."""
        if hvac_action == "cooling":
            return "cool_1"

        if hvac_action in ("heating", "aux_heating", "emergency_heating"):
            if aux_heat_active or hvac_action in ("aux_heating", "emergency_heating"):
                return "auxiliary_heat_1"
            return "heat_1"

        # idle, None, or any unrecognized action with HVAC not off → passive drift
        if hvac_mode != "off":
            return "resist"

        return None

    @staticmethod
    def _classify_solar_condition(
        attic_temp: float | None,
        outdoor_temp: float | None,
        sun_elevation: float | None,
    ) -> str | None:
        """Classify the current solar condition from sensor data.

        Returns "sunny", "cloudy", or "night", or None if insufficient data.
        Uses attic-outdoor delta as the primary signal (direct measurement
        of roof solar absorption), with sun elevation to separate night.
        """
        # Night: sun below horizon (or very low)
        if sun_elevation is not None and sun_elevation <= 0:
            return "night"

        # Daytime classification from attic delta
        if attic_temp is not None and outdoor_temp is not None:
            attic_delta = attic_temp - outdoor_temp
            if attic_delta > ATTIC_DELTA_SUNNY_THRESHOLD:
                return "sunny"
            return "cloudy"

        # No attic sensor and sun is up -- can't classify
        return None

    @staticmethod
    def classify_solar_from_forecast(
        cloud_cover: float | None,
        sun_elevation: float | None,
    ) -> str | None:
        """Classify solar condition from forecast data (for prediction time).

        Maps weather forecast cloud cover to the same conditions used
        during observation recording. Verified correlation from real data:
        clear (<30%) -> avg attic delta 15.2F, cloudy (>70%) -> 7.7F.
        """
        if sun_elevation is not None and sun_elevation <= 0:
            return "night"
        if cloud_cover is not None:
            if cloud_cover < 0.3:
                return "sunny"
            if cloud_cover > 0.7:
                return "cloudy"
            # Partial cloud: treat as cloudy (conservative -- don't
            # assume solar gain that might not materialize)
            return "cloudy"
        return None

    # ── Output ────────────────────────────────────────────────────────

    def to_profile_data(self) -> dict[str, Any]:
        """Export profiler data as a temperature profile dict.

        Produces the same dict structure consumed by PerformanceModel.__init__().
        """
        temperature: dict[str, Any] = {}
        balance_points: dict[str, float] = {}

        for mode in MODES:
            bins = self._bins[mode]
            qualified = {t: acc for t, acc in bins.items() if acc.count >= MIN_SAMPLES_PER_BIN}

            if not qualified:
                temperature[mode] = None
                continue

            trendline = self._fit_trendline(qualified)
            smoothed = self._smoothed_means(qualified, trendline)
            deltas = {str(t): round(smoothed[t], 2) for t in sorted(qualified)}
            durations = {
                str(t): round(acc.count * self._expected_interval / 60.0, 1) for t, acc in sorted(qualified.items())
            }

            temperature[mode] = {
                "deltas": deltas,
                "durations": durations,
                "linear_trendline": trendline,
            }

            # Indoor temperature the table was recorded at, per bin where it
            # was tracked and as a mode-level mean for the rest.
            anchors = {
                str(t): round(acc.mean_indoor, 2)
                for t, acc in sorted(qualified.items())
                if acc.indoor_count >= MIN_ANCHOR_SAMPLES
            }
            if anchors:
                temperature[mode]["indoor_anchor"] = anchors
            anchor_mean = self._indoor_anchor_mean(mode)
            if anchor_mean is not None:
                temperature[mode]["indoor_anchor_mean"] = round(anchor_mean, 2)

            # Balance points from resist and heat_1 trendlines
            if mode in ("resist", "heat_1") and trendline["slope"] != 0:
                bp = -trendline["intercept"] / trendline["slope"]
                # Sanity check: balance point should be in a reasonable range
                if -20 <= bp <= 120:
                    balance_points[mode] = round(bp, 1)

        return {
            "temperature": temperature,
            "balance_point": balance_points,
            "differential": {"cool": 1.0, "heat": 1.0},
            "setpoint": {"cool": 74.0, "heat": 68.0},
        }

    def _indoor_anchor_mean(self, mode: str) -> float | None:
        """Mean indoor temperature a mode's observations were recorded at.

        Falls back to the mean across all modes, and for data recorded before
        indoor tracking existed, to the last indoor temperature seen: the
        house's current season is a far better guess at where that data was
        recorded than a fixed 72 F.
        """

        def _mean(accs) -> float | None:
            total = sum(a.sum_indoor for a in accs)
            n = sum(a.indoor_count for a in accs)
            return total / n if n else None

        own = _mean(self._bins[mode].values())
        if own is not None:
            return own
        overall = _mean(acc for bins in self._bins.values() for acc in bins.values())
        if overall is not None:
            return overall
        if self._total_observations > 0 and self._previous_indoor_temp is not None:
            return self._previous_indoor_temp
        return None

    @staticmethod
    def _smoothed_means(
        qualified: dict[int, BinAccumulator],
        trendline: dict[str, float],
    ) -> dict[int, float]:
        """Bin means, shrunk toward the trendline and averaged with neighbours.

        Raw means were exported verbatim. With a few hundred heating
        observations spread over thirty bins that gave a table reading +0.12
        F/hr at 46-47 F outdoor and +2.18 at 48 F, and a simulator that
        could not lift the house three degrees in twelve hours at 46 F.
        """
        has_trend = bool(trendline) and (trendline.get("slope", 0.0) != 0.0 or trendline.get("intercept", 0.0) != 0.0)
        prior = SMOOTHING_PRIOR_SAMPLES if has_trend and len(qualified) >= MIN_BINS_FOR_TRENDLINE else 0.0

        shrunk: dict[int, float] = {}
        weight: dict[int, float] = {}
        for temp, acc in qualified.items():
            if prior > 0:
                trend = trendline["slope"] * temp + trendline["intercept"]
                shrunk[temp] = (acc.count * acc.mean_delta + prior * trend) / (acc.count + prior)
            else:
                shrunk[temp] = acc.mean_delta
            weight[temp] = acc.count + prior

        if prior <= 0:
            return shrunk

        smoothed: dict[int, float] = {}
        for temp in qualified:
            num = 0.0
            den = 0.0
            for offset, kernel in SMOOTHING_KERNEL.items():
                for neighbour in {temp - offset, temp + offset}:
                    if neighbour in shrunk:
                        w = weight[neighbour] * kernel
                        num += w * shrunk[neighbour]
                        den += w
            smoothed[temp] = num / den if den else shrunk[temp]
        return smoothed

    def to_performance_model(self):
        """Build a PerformanceModel from accumulated data.

        Returns None if insufficient data for the required modes (cool_1 or
        heat_1 and resist).
        """
        # Need at least resist + one active mode
        has_cool = self.has_sufficient_data("cool_1")
        has_heat = self.has_sufficient_data("heat_1")
        has_resist = self.has_sufficient_data("resist")

        if not has_resist or not (has_cool or has_heat):
            return None

        # Lazy import to avoid circular dependency
        from ..engine.performance_model import PerformanceModel

        data = self.to_profile_data()

        # PerformanceModel requires cool_1, heat_1, and resist to be non-None.
        # Fill missing modes from conservative defaults.
        defaults_data = None
        for required_mode in ("cool_1", "heat_1", "resist"):
            if data["temperature"][required_mode] is None:
                if defaults_data is None:
                    defaults_data = PerformanceModel.from_defaults()._raw
                data["temperature"][required_mode] = defaults_data["temperature"][required_mode]

        model = PerformanceModel(data)

        # Attach solar-condition-specific resist trendlines (if available)
        for condition in SOLAR_CONDITIONS:
            tl = self.solar_resist_trendline(condition)
            if tl is not None:
                model._solar_resist_trendlines[condition] = tl
                # Compute per-condition balance point
                if tl["slope"] != 0:
                    bp = -tl["intercept"] / tl["slope"]
                    if -20 <= bp <= 120:
                        model._solar_resist_balance_points[condition] = round(bp, 1)

        return model

    def to_solar_profile_data(self) -> dict[str, dict[str, Any]]:
        """Export solar-condition-specific trendlines.

        Returns a dict keyed by solar condition ("sunny", "cloudy", "night"),
        each containing the same structure as to_profile_data()["temperature"]
        but fitted from condition-specific bins.  Only includes modes/conditions
        with sufficient data for a trendline.
        """
        result: dict[str, dict[str, Any]] = {}

        for condition in SOLAR_CONDITIONS:
            temperature: dict[str, Any] = {}
            balance_points: dict[str, float] = {}

            for mode in MODES:
                bins = self._solar_bins[mode][condition]
                qualified = {t: acc for t, acc in bins.items() if acc.count >= MIN_SAMPLES_PER_BIN}

                if len(qualified) < MIN_BINS_FOR_TRENDLINE:
                    temperature[mode] = None
                    continue

                trendline = self._fit_trendline(qualified)
                temperature[mode] = {
                    "linear_trendline": trendline,
                    "observation_count": sum(acc.count for acc in qualified.values()),
                    "qualified_bins": len(qualified),
                }

                # Balance point from resist trendline
                if mode == "resist" and trendline["slope"] != 0:
                    bp = -trendline["intercept"] / trendline["slope"]
                    if -20 <= bp <= 120:
                        balance_points[mode] = round(bp, 1)

            result[condition] = {
                "temperature": temperature,
                "balance_point": balance_points,
            }

        return result

    def solar_resist_trendline(
        self,
        condition: str,
    ) -> dict[str, float] | None:
        """Get the resist trendline for a specific solar condition.

        Returns {"slope": float, "intercept": float} or None if insufficient
        data for that condition.  Used by the optimizer/simulator to select
        the appropriate passive drift model based on current or forecast
        solar conditions.
        """
        bins = self._solar_bins.get("resist", {}).get(condition, {})
        qualified = {t: acc for t, acc in bins.items() if acc.count >= MIN_SAMPLES_PER_BIN}
        if len(qualified) < MIN_BINS_FOR_TRENDLINE:
            return None
        trendline = self._fit_trendline(qualified)
        # Drift must rise with outdoor temperature. A flat or falling fit is
        # noise (bins from a narrow, mixed-season range), and using it made
        # forecasts run away; fall back to the aggregate line instead.
        if trendline["slope"] <= 0:
            return None
        # The outdoor range the fit rests on. A line fitted on a week of
        # 42-52 F nights says nothing about a 75 F night; the model uses the
        # aggregate line outside this range.
        temps = sorted(qualified)
        return {**trendline, "temp_range": [float(temps[0]), float(temps[-1])]}

    # ── Trendline fitting ─────────────────────────────────────────────

    @staticmethod
    def _fit_trendline(
        bins: dict[int, BinAccumulator],
    ) -> dict[str, float]:
        """Weighted OLS linear regression: delta = slope * outdoor_temp + intercept.

        Weights each bin by its observation count.
        """
        if len(bins) < 2:
            return {"slope": 0.0, "intercept": 0.0}

        # Weighted least squares (no numpy dependency)
        sum_w = 0.0
        sum_wx = 0.0
        sum_wy = 0.0
        sum_wxx = 0.0
        sum_wxy = 0.0

        for temp, acc in bins.items():
            if acc.count < MIN_SAMPLES_PER_BIN:
                continue
            w = acc.count
            y = acc.mean_delta
            sum_w += w
            sum_wx += w * temp
            sum_wy += w * y
            sum_wxx += w * temp * temp
            sum_wxy += w * temp * y

        if sum_w == 0:
            return {"slope": 0.0, "intercept": 0.0}

        denom = sum_w * sum_wxx - sum_wx * sum_wx
        if abs(denom) < 1e-10:
            return {"slope": 0.0, "intercept": sum_wy / sum_w if sum_w else 0.0}

        slope = (sum_w * sum_wxy - sum_wx * sum_wy) / denom
        intercept = (sum_wy - slope * sum_wx) / sum_w

        return {"slope": round(slope, 6), "intercept": round(intercept, 4)}

    # ── Confidence ────────────────────────────────────────────────────

    def confidence(self, mode: str | None = None, *, raw: bool = False) -> float:
        """Confidence score (0.0 to 1.0).

        If mode is specified, returns that mode's confidence, always unsmoothed.
        Otherwise returns the minimum confidence across modes that have enough
        observations to be meaningful, or 0.0 if no mode qualifies.

        Two flavors of the overall number exist on purpose:

        * ``raw=True`` is the measurement.  Anything that changes *behavior*
          (activation tier, how aggressively the optimizer is allowed to move
          setpoints) must use this, so that a season change, an HVAC repair,
          insulation work, or a partial model reset immediately pulls the
          optimizer back to conservative behavior.
        * ``raw=False`` (default) is the *displayed* number.  It is smoothed
          with a high-water mark so the value a user reads does not jitter
          every time a new outdoor temperature bin opens with one sample.  The
          mark is bounded: it may never lead the raw value by more than
          CONFIDENCE_HWM_MAX_LEAD, so the display stays calm without lying
          indefinitely about data the profiler no longer has.
        """
        if mode is not None:
            return self._mode_confidence(mode)

        raw_value = self._raw_overall_confidence()
        if raw:
            return raw_value

        # Displayed value: high-water mark, clamped to a bounded lead over raw.
        self._confidence_hwm = max(
            raw_value,
            min(self._confidence_hwm, raw_value + CONFIDENCE_HWM_MAX_LEAD),
        )
        return self._confidence_hwm

    def _raw_overall_confidence(self) -> float:
        """Unsmoothed overall confidence: min across modes with enough data.

        Modes below MIN_OBS_FOR_CONFIDENCE observations are excluded so that a
        seasonal mode (cooling in January) does not peg the whole model at 0%.
        Backup heat is never one of them (OVERALL_MODES).
        """
        MIN_OBS_FOR_CONFIDENCE = 30
        confidences = []
        for m in OVERALL_MODES:
            total = sum(acc.count for acc in self._bins[m].values())
            if total >= MIN_OBS_FOR_CONFIDENCE:
                confidences.append(self._mode_confidence(m))

        if not confidences:
            return 0.0

        return min(confidences)

    def conditioning_confidence(self) -> float:
        """The better known of heating and cooling: whether the equipment has been learned at all.

        The overall number is the weakest mode, so it drops when a new season's
        first hours arrive. That is a house with more to learn, not a stuck one.
        """
        return max(self._mode_confidence("heat_1"), self._mode_confidence("cool_1"))

    def _mode_confidence(self, mode: str) -> float:
        """Confidence for a single mode.

        Geometric mean of:
        1. Coverage: fraction of expected temp range with sufficient data
        2. Depth: min(total_mode_hours / MIN_TOTAL_HOURS, 1.0)
        3. Quality: fraction of populated bins with count >= MIN_SAMPLES_PER_BIN
        """
        bins = self._bins.get(mode, {})
        if not bins:
            return 0.0

        expected_lo, expected_hi = EXPECTED_RANGES.get(mode, (20, 90))
        expected_span = expected_hi - expected_lo

        # Coverage: how much of the expected range has qualified bins
        qualified_temps = [
            t for t, acc in bins.items() if acc.count >= MIN_SAMPLES_PER_BIN and expected_lo <= t <= expected_hi
        ]
        if qualified_temps and expected_span > 0:
            observed_span = max(qualified_temps) - min(qualified_temps)
            coverage = min(1.0, observed_span / expected_span)
        else:
            coverage = 0.0

        # Depth: total observation hours
        total_obs = sum(acc.count for acc in bins.values())
        total_hours = total_obs * self._expected_interval / 60.0
        depth = min(1.0, total_hours / MIN_TOTAL_HOURS)

        # Quality: fraction of populated bins that are well-sampled
        populated = len(bins)
        qualified = sum(1 for acc in bins.values() if acc.count >= MIN_SAMPLES_PER_BIN)
        quality = qualified / populated if populated else 0.0

        # Geometric mean
        product = coverage * depth * quality
        if product <= 0:
            return 0.0
        return round(product ** (1.0 / 3.0), 3)

    def has_sufficient_data(self, mode: str) -> bool:
        """Whether a mode has enough data for reliable deltas and trendline."""
        bins = self._bins.get(mode, {})
        qualified = sum(1 for acc in bins.values() if acc.count >= MIN_SAMPLES_PER_BIN)
        return qualified >= MIN_BINS_FOR_TRENDLINE

    @property
    def total_observations(self) -> int:
        return self._total_observations

    def bin_coverage(self, mode: str) -> dict[str, Any]:
        """Diagnostic: which outdoor temps have data and how much."""
        bins = self._bins.get(mode, {})
        return {
            "bins": {
                t: {"count": acc.count, "mean_delta": round(acc.mean_delta, 2)} for t, acc in sorted(bins.items())
            },
            "qualified_bins": sum(1 for acc in bins.values() if acc.count >= MIN_SAMPLES_PER_BIN),
            "total_observations": sum(acc.count for acc in bins.values()),
        }

    def observed_temp_range(self, mode: str) -> tuple[float, float] | None:
        """Return (min, max) outdoor temp with qualified observations for a mode.

        Returns None if no qualified bins exist for the mode.
        Used for condition-matching: the optimizer should only operate in
        conditions where it has sufficient data.
        """
        bins = self._bins.get(mode, {})
        qualified = [t for t, acc in bins.items() if acc.count >= MIN_SAMPLES_PER_BIN]
        if not qualified:
            return None
        return (min(qualified), max(qualified))

    def mode_observation_count(self, mode: str) -> int:
        """Total observation count for a specific mode."""
        bins = self._bins.get(mode, {})
        return sum(acc.count for acc in bins.values())

    # ── Persistence ───────────────────────────────────────────────────

    def to_dict(self) -> dict[str, Any]:
        """Serialize for HA Store persistence."""
        bins_data: dict[str, dict[str, dict[str, float]]] = {}
        for mode in MODES:
            bins_data[mode] = {}
            for temp, acc in self._bins[mode].items():
                bins_data[mode][str(temp)] = {
                    "sum_delta": acc.sum_delta,
                    "sum_sq_delta": acc.sum_sq_delta,
                    "count": acc.count,
                    "sum_solar": acc.sum_solar,
                    "sum_sq_solar": acc.sum_sq_solar,
                    "sum_indoor": acc.sum_indoor,
                    "indoor_count": acc.indoor_count,
                }

        # Solar-aware bins
        solar_bins_data: dict[str, dict[str, dict[str, dict[str, float]]]] = {}
        for mode in MODES:
            solar_bins_data[mode] = {}
            for condition in SOLAR_CONDITIONS:
                solar_bins_data[mode][condition] = {}
                for temp, acc in self._solar_bins[mode][condition].items():
                    solar_bins_data[mode][condition][str(temp)] = {
                        "sum_delta": acc.sum_delta,
                        "sum_sq_delta": acc.sum_sq_delta,
                        "count": acc.count,
                    }

        return {
            "bins": bins_data,
            "solar_bins": solar_bins_data,
            "total_observations": self._total_observations,
            "expected_interval": self._expected_interval,
            "previous_indoor_temp": self._previous_indoor_temp,
            "previous_timestamp": (self._previous_timestamp.isoformat() if self._previous_timestamp else None),
            "confidence_hwm": self._confidence_hwm,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> PerformanceProfiler:
        """Restore from persisted data."""
        profiler = cls(
            expected_interval_minutes=data.get("expected_interval", 5.0),
        )
        profiler._total_observations = data.get("total_observations", 0)
        profiler._previous_indoor_temp = data.get("previous_indoor_temp")
        profiler._confidence_hwm = data.get("confidence_hwm", 0.0)
        # Reset _previous_timestamp on restore so the first post-restart
        # observation is a clean "skipped_first" baseline instead of being
        # rejected as a bad interval (the gap since last persist is too long).
        profiler._previous_timestamp = None

        for mode in MODES:
            mode_bins = data.get("bins", {}).get(mode, {})
            for temp_str, acc_data in mode_bins.items():
                try:
                    temp = int(temp_str)
                    acc = BinAccumulator(
                        sum_delta=acc_data["sum_delta"],
                        sum_sq_delta=acc_data["sum_sq_delta"],
                        count=acc_data["count"],
                        sum_solar=acc_data.get("sum_solar", 0.0),
                        sum_sq_solar=acc_data.get("sum_sq_solar", 0.0),
                        sum_indoor=acc_data.get("sum_indoor", 0.0),
                        indoor_count=acc_data.get("indoor_count", 0),
                    )
                    profiler._bins[mode][temp] = acc
                except (KeyError, ValueError):
                    continue

        # Restore solar-aware bins (graceful migration: absent = empty)
        solar_data = data.get("solar_bins", {})
        for mode in MODES:
            for condition in SOLAR_CONDITIONS:
                cond_bins = solar_data.get(mode, {}).get(condition, {})
                for temp_str, acc_data in cond_bins.items():
                    try:
                        temp = int(temp_str)
                        acc = BinAccumulator(
                            sum_delta=acc_data["sum_delta"],
                            sum_sq_delta=acc_data["sum_sq_delta"],
                            count=acc_data["count"],
                        )
                        profiler._solar_bins[mode][condition][temp] = acc
                    except (KeyError, ValueError):
                        continue

        return profiler
