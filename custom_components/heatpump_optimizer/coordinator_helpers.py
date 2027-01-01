"""Helpers mixin for the Heat Pump Optimizer coordinator.

Houses pure-logic helpers: activation-tier classification, phase
classification, comfort-range selection, rate limiting, dwell-time
bookkeeping, HVAC state inspection, and diagnostic predicates. All methods
operate entirely off ``self`` and the coordinator's subsystem attributes;
they do not own state of their own.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import homeassistant.helpers.issue_registry as ir
from homeassistant.core import callback
from homeassistant.util import dt as dt_util

from .const import (
    ACTIVATION_TIER_CONFIDENT,
    ACTIVATION_TIER_CONSERVATIVE,
    ACTIVATION_TIER_LEARNING,
    ACTIVATION_TIER_STANDARD,
    CONSERVATIVE_DRIFT_CONFIDENCE,
    CONSERVATIVE_MIN_MODE_OBS,
    DEFAULT_FORECAST_DEVIATION_THRESHOLD,
    DEFAULT_STALE_FORECAST_HOURS,
    DOMAIN,
    EVENT_BASELINE_COMPLETE,
    EVENT_MODEL_ALERT,
    PHASE_COASTING,
    PHASE_MAINTAINING,
    PHASE_PRE_COOLING,
    PHASE_PRE_HEATING,
)
from .engine.comfort import derive_effective_comfort_band
from .engine.data_types import ScheduleEntry, hour_in_progress
from .engine.twin import TYPICAL_SLOT_MINUTES, setpoint_row
from .faults import clear_fault, note_fault
from .learning.strip_signal import strip_from_thermostat

LEARNING_PERSIST_INTERVAL_HOURS = 1

_LOGGER = logging.getLogger(__name__)

# Phases that say what the plan is doing.
_PLAN_PHASES = (PHASE_PRE_COOLING, PHASE_PRE_HEATING, PHASE_COASTING)


class HelpersMixin:
    """Pure helpers previously inlined in HeatPumpOptimizerCoordinator."""

    # ── Helpers ─────────────────────────────────────────────────────

    def _plan_mode(self) -> str:
        """The side the current plan is steering: "heat" or "cool".

        The plan knows this. The thermostat's idle state does not, which is
        why asking the thermostat first selected the cooling band for every
        idle winter cycle.
        """
        mode = self.strategic.mode
        if mode in ("heat", "cool"):
            return mode
        return self.thermostat.get_active_mode()

    def _active_comfort_range(self, mode: str | None = None) -> tuple[float, float]:
        """Get the current comfort range: occupancy, DR, constraints, safety, tier.

        ``mode`` selects the heat or cool band; it defaults to the side the
        plan is steering. The starting point is the band the planner derived
        for this hour (occupancy, sleep window, morning recovery, safety), so
        a write is clamped against the same band the plan was made in. Only
        when nothing has been planned yet is it rebuilt from configuration.

        All narrowing goes through ``derive_effective_comfort_band`` so the
        layers cannot compound invisibly and the result has a documented
        minimum width. See engine/comfort.py for the ordering.
        """
        if mode not in ("heat", "cool"):
            mode = self._plan_mode()
        planned = self.strategic.band_at(datetime.now(UTC), mode)
        if isinstance(planned, tuple):
            comfort = planned
        else:
            base = self.comfort_heat if mode == "heat" else self.comfort_cool
            comfort = self.occupancy.adjust_comfort_range(base, mode)

        # Demand response expiry has a side effect, so it is resolved here
        # rather than inside the pure band derivation.
        dr_delta = 0.0
        if self._demand_response_active:
            now = datetime.now(UTC)
            if self._demand_response_end and now >= self._demand_response_end:
                # Auto-restore
                self._demand_response_active = False
                self._demand_response_end = None
                _LOGGER.info("Demand response auto-expired — restoring normal comfort")
                self._fire_event(f"{DOMAIN}_demand_response", {"mode": "auto_restored"})
            else:
                dr_delta = self._demand_response_delta

        if self._is_conservative_mode:
            tier = ACTIVATION_TIER_CONSERVATIVE
        elif self._is_learning_active():
            tier = ACTIVATION_TIER_LEARNING
        else:
            tier = None

        effective = derive_effective_comfort_band(
            comfort,
            demand_response_delta=dr_delta,
            constraints=self._active_constraints,
            safety_limits=self.safety_limits,
            tier=tier,
        )

        if effective != comfort:
            _LOGGER.debug(
                "Effective comfort band %.1f-%.1fF (from %.1f-%.1f; dr=%.1f, tier=%s, constraints=%d)",
                effective[0],
                effective[1],
                comfort[0],
                comfort[1],
                dr_delta,
                tier or "none",
                len(self._active_constraints),
            )

        return effective

    @property
    def learning_active(self) -> bool:
        """Whether the model is still in learning mode."""
        return self._is_learning_active()

    def _is_learning_active(self) -> bool:
        """Check if the model is still in learning mode (not yet controlling).

        Respects the graduated activation tier: if the optimizer has
        activated (conservative/standard/confident), it is no longer
        in learning mode even if overall profiler confidence is below 50%.
        """
        return self._activation_tier == ACTIVATION_TIER_LEARNING

    @property
    def _activation_tier(self) -> str:
        """Determine the optimizer's current activation tier (cached per cycle).

        Graduated activation allows the optimizer to provide value sooner
        by operating conservatively when it has partial data, rather than
        waiting for full confidence on all parameters.

        Tiers:
        - learning: baseline not captured, or insufficient data
        - conservative: baseline captured + good passive drift data + some HVAC obs
        - standard: profiler confidence >= 50% or mode-specific readiness
        - confident: profiler confidence >= 70%
        """
        if self._cached_activation_tier is not None:
            return self._cached_activation_tier

        tier = self._compute_activation_tier()
        self._cached_activation_tier = tier
        return tier

    def _compute_activation_tier(self) -> str:
        """Compute the activation tier (called once per cycle, cached by property).

        The profiler's confidence decides it. The profiler bootstraps
        from recorder history and can produce a model within minutes.

        All profiler confidence reads here are raw (unsmoothed).  The
        displayed overall confidence is smoothed with a bounded high-water
        mark for a calm UI; behavior must never inherit that smoothing, or
        stale confidence would keep the optimizer aggressive after a season
        change, an HVAC repair, insulation work, or a partial model reset.
        """
        profiler_conf = self.profiler.confidence(raw=True)

        # Confident: profiler has broad coverage
        if profiler_conf >= 0.7:
            return ACTIVATION_TIER_CONFIDENT

        # Standard: profiler has moderate coverage or mode-specific readiness
        current_mode = self.thermostat.get_active_mode()
        profiler_mode = "heat_1" if current_mode == "heat" else "cool_1"
        profiler_mode_conf = self.profiler.confidence(profiler_mode)
        if profiler_conf >= 0.5 or profiler_mode_conf >= 0.5:
            return ACTIVATION_TIER_STANDARD

        # Conservative: good passive drift data + some active mode observations
        drift_conf = self.profiler.confidence("resist")
        mode_obs = self.profiler.mode_observation_count(profiler_mode)
        if drift_conf >= CONSERVATIVE_DRIFT_CONFIDENCE and mode_obs >= CONSERVATIVE_MIN_MODE_OBS:
            return ACTIVATION_TIER_CONSERVATIVE

        # Fallback: check if baseline is captured (legacy path)
        return ACTIVATION_TIER_LEARNING

    @property
    def _baseline_ready_for_control(self) -> bool:
        """Optimizer may write setpoints when activation tier is above learning."""
        return self._activation_tier != ACTIVATION_TIER_LEARNING

    @property
    def _is_conservative_mode(self) -> bool:
        """True when the model has limited data and optimization is restrained.

        Conservative activation *narrows* the band the optimizer may work in
        to the inner 80% of the configured comfort range.  A wider band lets
        the optimizer push setpoints further from the midpoint, so narrowing
        is what makes it less aggressive.  All narrowing layers and their
        ordering live in engine/comfort.py.
        """
        return self._activation_tier == ACTIVATION_TIER_CONSERVATIVE

    def _build_profiler_chart_data(self) -> dict:
        """Build temperature profile chart data for the frontend.

        Returns per-mode bin data (outdoor temp -> mean delta, count) and
        trendlines for rendering a BeeStat-style observation coverage chart.
        """
        profile = self.profiler.to_profile_data()
        chart = {}
        for mode in ("cool_1", "heat_1", "auxiliary_heat_1", "resist"):
            coverage = self.profiler.bin_coverage(mode)
            temp_range = self.profiler.observed_temp_range(mode)
            trendline = None
            if profile["temperature"].get(mode) is not None:
                trendline = profile["temperature"][mode].get("linear_trendline")
            chart[mode] = {
                "bins": coverage["bins"],
                "total_observations": coverage["total_observations"],
                "temp_range": list(temp_range) if temp_range else None,
                "trendline": trendline,
            }
        chart["balance_points"] = profile.get("balance_point", {})
        return chart

    def _check_baseline_complete(self) -> None:
        """Fire the baseline-complete event once the twin knows the household's usual schedule.

        That schedule is what the optimizer's effect is measured against
        (learning/twin_ledger.py), built from about a week of days it did not
        control.
        """
        typical = getattr(self.twin_ledger, "typical", None) or {}
        if not self._baseline_complete_fired and typical:
            self._baseline_complete_fired = True
            self._fire_event(EVENT_BASELINE_COMPLETE, {"seasons": sorted(typical)})

    def _check_model_progress(self) -> None:
        """Create or clear a repair issue if the model seems stuck.

        Stuck is a week gone with neither heating nor cooling learned. The
        overall confidence does not say that: it falls when a mode's first
        hours arrive, which is the model learning something new.
        """
        days = len(self.twin_ledger.inputs)
        confidence = self.profiler.conditioning_confidence()
        if days >= 7 and confidence < 0.15:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                "model_not_progressing",
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key="model_not_progressing",
                translation_placeholders={
                    "days": str(days),
                    "confidence": f"{confidence * 100:.0f}%",
                },
            )
        elif confidence >= 0.15:
            ir.async_delete_issue(self.hass, DOMAIN, "model_not_progressing")

    def _apply_rate_limit(self, target: float, current: float | None) -> float:
        """Limit setpoint change to max_setpoint_change_per_hour per write cycle.

        Prevents jarring temperature swings by ramping the setpoint gradually.
        """
        if current is None:
            return target
        max_change = self._max_setpoint_change_per_hour
        diff = target - current
        if abs(diff) <= max_change:
            return target
        # Clamp to max change in the desired direction
        return current + max_change if diff > 0 else current - max_change

    def _check_dwell_time(self, now: datetime) -> bool:
        """Enforce minimum dwell time between setpoint writes (15 min)."""
        if self._last_written_setpoint_time is None:
            return True
        elapsed = (now - self._last_written_setpoint_time).total_seconds()
        return elapsed >= self._min_dwell_seconds

    def _get_current_entry(self, now: datetime) -> ScheduleEntry | None:
        schedule = self.strategic.schedule
        if not schedule:
            return None
        for entry in schedule.entries:
            if entry.start_time <= now < entry.end_time:
                return entry
        return None

    def _get_next_entry(self, now: datetime) -> ScheduleEntry | None:
        """The next setpoint change on the schedule the house is following.

        That is the thermostat's own program whenever the forecast follows it
        (control off, paused, overridden), and the plan otherwise.
        """
        if getattr(self, "_forecast_basis", "plan") == "thermostat":
            return self._next_thermostat_change(now)
        schedule = self.strategic.schedule
        if not schedule:
            return None
        # The next entry that changes something; the plan repeats a target hour after hour.
        previous = self._get_current_entry(now)
        for entry in schedule.entries:
            if entry.start_time <= now:
                continue
            if previous is None or (entry.target_temp, entry.mode) != (previous.target_temp, previous.mode):
                return entry
            previous = entry
        return None

    def _target_setpoint(self, thermo_state: Any, current_entry: ScheduleEntry | None) -> float | None:
        """The setpoint the house is held to now (°F).

        The thermostat's own while the forecast follows it, and the plan's
        otherwise. A thermostat holding both setpoints reports the one for
        the season.
        """
        if getattr(self, "_forecast_basis", "plan") != "thermostat":
            return current_entry.target_temp if current_entry else None
        if thermo_state is None:
            return None
        _, heat, cool = setpoint_row(
            thermo_state.hvac_mode,
            thermo_state.target_temp,
            thermo_state.target_temp_low,
            thermo_state.target_temp_high,
        )
        if heat is None or (cool is not None and self.strategic.mode == "cool"):
            return cool
        return heat

    def _published_phase(self) -> str:
        """The phase, without the plan's steps while the thermostat runs its own program."""
        if getattr(self, "_forecast_basis", "plan") == "thermostat" and self._phase in _PLAN_PHASES:
            return PHASE_MAINTAINING
        return self._phase

    def _next_thermostat_change(self, now: datetime) -> ScheduleEntry | None:
        """The thermostat's own next step, from the setpoints the forecast follows."""
        previous: ScheduleEntry | None = None
        for entry in getattr(self, "_own_schedule_entries", None) or []:
            # The program is known by the quarter hour; the entries start up to
            # five minutes into it, wherever the forecast's steps fell.
            at = entry.start_time.replace(second=0, microsecond=0)
            at -= timedelta(minutes=at.minute % TYPICAL_SLOT_MINUTES)
            if previous is not None and at > now:
                if (entry.target_temp, entry.mode) != (previous.target_temp, previous.mode):
                    return replace(entry, start_time=at)
                if entry.target_temp_high != previous.target_temp_high:
                    # Both setpoints are held and only the cooling one moves.
                    return replace(entry, start_time=at, target_temp=entry.target_temp_high, mode="cool")
            previous = entry
        return None

    def _classify_phase(
        self,
        entry: ScheduleEntry,
        indoor_temp: float | None = None,
    ) -> str:
        """Determine phase from schedule entry reason text and current conditions."""
        reason = entry.reason.lower()

        # Override: if indoor temp already at or beyond the target, the HVAC
        # would not actually run -- label as maintaining, not pre-heating/cooling.
        if indoor_temp is not None:
            if "pre-heating" in reason and indoor_temp >= entry.target_temp - 0.5:
                return PHASE_MAINTAINING
            if "pre-cooling" in reason and indoor_temp <= entry.target_temp + 0.5:
                return PHASE_MAINTAINING

        if "pre-cooling" in reason:
            return PHASE_PRE_COOLING
        if "pre-heating" in reason:
            return PHASE_PRE_HEATING
        if "coasting" in reason:
            return PHASE_COASTING
        return PHASE_MAINTAINING

    def _is_forecast_stale(self) -> bool:
        last = self._last_forecast_time
        if not last:
            # No forecast has ever been fetched — not stale, just needs first fetch.
            # Returning True here would immediately enter safe_mode on startup.
            return False
        elapsed = (datetime.now(UTC) - last).total_seconds() / 3600
        return elapsed >= DEFAULT_STALE_FORECAST_HOURS

    def _should_persist_learning(self, now: datetime) -> bool:
        if self._last_learning_persist is None:
            return True
        elapsed = (now - self._last_learning_persist).total_seconds() / 3600
        return elapsed >= LEARNING_PERSIST_INTERVAL_HOURS

    def _get_latitude(self) -> float:
        """Get latitude from HA config or default."""
        return self.hass.config.latitude or 37.9

    def _describe_next_action(self, entry: ScheduleEntry | None) -> str:
        if entry is None:
            return "No upcoming actions"
        # Plan times are UTC; the sensor is read in the house's own time.
        start = dt_util.as_local(entry.start_time)
        time_str = start.strftime("%-I:%M %p")
        if start.date() != dt_util.as_local(datetime.now(UTC)).date():
            time_str = f"{start.strftime('%a')} {time_str}"
        return f"Target {entry.target_temp:.0f}°F at {time_str}"

    def _check_model_alert(self, accuracy_report: dict) -> bool:
        """Check for model alert and fire event on transition to alert state."""
        alert = any(accuracy_report[m].get("alert", False) for m in ("cool", "heat", "resist"))
        if alert and not self._last_model_alert:
            alerting_modes = [m for m in ("cool", "heat", "resist") if accuracy_report[m].get("alert", False)]
            self._fire_event(
                EVENT_MODEL_ALERT,
                {
                    "modes": alerting_modes,
                    "corrections": {m: accuracy_report[m]["correction"] for m in alerting_modes},
                },
            )
        self._last_model_alert = alert
        return alert

    def _compute_net_passive_load(self) -> float | None:
        """Net passive thermal load on the house (BTU/hr).

        Sum of all non-HVAC, non-coupling heat flows: envelope, solar,
        internal gains, boundary zones, appliances, and aux resistive heat.
        Positive = house gaining heat, negative = losing heat.
        """
        profile = self._thermal_profile()
        if not profile.is_measured or profile.envelope_loss_btu_per_hour_f is None:
            return None

        outdoor = self.sensor_hub.get_outdoor_temp_info(self.strategic.forecast_snapshot)
        outdoor_val = outdoor.get("value") if outdoor else None
        indoor = self._in_model_terms(self.thermostat.read_state())
        indoor_val = getattr(indoor, "indoor_temp", None) if indoor else None
        if outdoor_val is None or indoor_val is None:
            return None

        # Envelope flow only, from the measured conductance. The EKF used to
        # itemise solar, internal, boundary and appliance flows here; those
        # were separate states of an unobservable filter, so the breakdown was
        # arithmetic on numbers that could not be identified. One measured
        # aggregate is less informative and considerably more honest.
        return profile.envelope_loss_btu_per_hour_f * (outdoor_val - indoor_val)

    # ── Event firing ──────────────────────────────────────────────

    @callback
    def _fire_event(self, event_type: str, data: dict[str, Any] | None = None) -> None:
        """Fire an HA event for automation triggers."""
        self.hass.bus.async_fire(event_type, data or {})

    # ── HVAC state helpers ──────────────────────────────────────────

    def _is_hvac_running(self, thermo_state) -> bool:
        """Check if the HVAC is currently running (actively heating/cooling)."""
        if thermo_state is None or not thermo_state.available:
            return False
        action = getattr(thermo_state, "hvac_action", None)
        if action:
            return action in ("heating", "cooling")
        # Fallback: if no hvac_action, check if mode is not idle/off
        mode = getattr(thermo_state, "hvac_mode", None)
        return mode is not None and mode not in ("off", "fan_only")

    def _is_aux_heat_running(self, thermo_state) -> bool:
        """Whether strip (auxiliary or emergency) heat is running.

        Asks the best signal this home has, in order: the thermostat's own
        report, a sensor the user chose, the supply duct probe. The one that
        answered is kept in ``_aux_signal_source``.
        """
        # 1. The thermostat says so itself (few do; see learning/strip_signal.py).
        climate = self.hass.states.get(self.climate_entity_id) if self.climate_entity_id else None
        if climate is not None and climate.state not in ("unavailable", "unknown"):
            reported = strip_from_thermostat(dict(climate.attributes))
            if reported is not None:
                self._aux_signal_source = "thermostat"
                return reported

        # 2. A sensor the user chose.
        if self._aux_heat_override_entity_id:
            state = self.hass.states.get(self._aux_heat_override_entity_id)
            if state and state.state not in ("unavailable", "unknown"):
                self._aux_signal_source = "sensor"
                return state.state == "on"
            # Unavailable: fall through.

        # 3. The supply duct probe.
        if self._duct_temp_entity:
            duct_result = self._detect_aux_heat_from_duct(thermo_state)
            if duct_result is not None:
                self._aux_signal_source = "duct"
                return duct_result

        self._aux_signal_source = "none"
        return False

    def _duct_compressor_level(self) -> float | None:
        """Learned compressor-only supply temperature at today's outdoor temperature."""
        detector = getattr(self, "duct_strip_detector", None)
        if not getattr(self, "_duct_temp_entity", None) or detector is None:
            return None
        last_outdoor = getattr(getattr(self, "sensor_hub", None), "_last_outdoor_temp", None)
        level = detector.compressor_level_f(last_outdoor.value if last_outdoor is not None else None)
        return None if level is None else round(level, 1)

    def _detect_aux_heat_from_duct(self, thermo_state) -> bool | None:
        """Strip heat from the supply duct probe; None when it cannot tell."""
        reading = self.sensor_hub.read_duct_temp()
        if reading is None or reading.stale:
            return None
        heating = (
            thermo_state is not None
            and thermo_state.available
            and getattr(thermo_state, "hvac_action", None) == "heating"
        )
        # The cycle has already read outdoor temperature; reading it again would smooth it twice.
        last_outdoor = getattr(self.sensor_hub, "_last_outdoor_temp", None)
        outdoor = last_outdoor.value if last_outdoor is not None else None
        return self.duct_strip_detector.update(
            reading.timestamp.timestamp(),
            reading.value,
            heating,
            outdoor,
        )

    # ── Diagnostic helpers ─────────────────────────────────────────

    def _outdoor_sensor_diverges_from_forecast(self) -> bool:
        """Check if standalone outdoor sensor diverges from forecast snapshot.

        Only triggers when outdoor temp entities are configured and the reading
        differs from the forecast by more than the deviation threshold.
        """
        if not self.sensor_hub._outdoor_temp_entities:
            return False
        snapshot = self.strategic.forecast_snapshot
        if not snapshot:
            return False

        # Read from standalone sensor only (not forecast fallback)
        reading = self.sensor_hub._read_multi_temp(self.sensor_hub._outdoor_temp_entities, "Outdoor temp")
        if reading is None or reading.stale:
            return False

        now = self.sensor_hub._now()
        current = hour_in_progress(snapshot, now)
        if current is None:
            return False

        deviation = abs(reading.value - current.outdoor_temp)
        if deviation > DEFAULT_FORECAST_DEVIATION_THRESHOLD:
            _LOGGER.debug(
                "Outdoor sensor (%.1f°F) diverges from forecast (%.1f°F) by %.1f°F",
                reading.value,
                current.outdoor_temp,
                deviation,
            )
            return True
        return False

    def _is_sensor_stale(self) -> bool:
        """Check if the thermostat has reported identical temps for 24+ hours."""
        if len(self._temp_history) < 288:  # need at least 24h of data
            return False
        # Check if all readings within ±0.1°F of first reading
        ref = self._temp_history[0]
        return all(abs(t - ref) <= 0.1 for t in self._temp_history)

    def _get_last_tactical_correction(self) -> float | None:
        """Get the last tactical correction applied (°F)."""
        if not hasattr(self, "_last_tactical_correction"):
            return None
        return self._last_tactical_correction

    def _compute_forecast_deviation(self) -> float | None:
        """Max deviation between current forecast snapshot and optimization snapshot."""
        if not self.strategic._last_forecast_snapshot:
            return None
        try:
            current = self.strategic._last_forecast_snapshot
            # If we have both snapshots, compare them
            if not hasattr(self.strategic, "_optimization_forecast_snapshot"):
                return None
            opt_snapshot = self.strategic._optimization_forecast_snapshot
            if not opt_snapshot:
                return None
            deviations = []
            for i in range(min(len(current), len(opt_snapshot), 6)):
                deviations.append(abs(current[i].outdoor_temp - opt_snapshot[i].outdoor_temp))
            clear_fault(self, "forecast_deviation")
            return max(deviations) if deviations else None
        except Exception:  # noqa: BLE001 - the next plan is due within hours anyway
            note_fault(_LOGGER, self, "forecast_deviation", "Could not compare the forecast with the one planned on")
            return None
