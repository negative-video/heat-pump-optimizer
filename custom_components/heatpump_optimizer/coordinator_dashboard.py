"""Coordinator mixin that feeds and serves the dashboard archive.

The archive itself (``dashboard_archive.py``) is plain Python. This mixin is
the Home Assistant side: it hands the archive one reading per cycle, replays
recorder history into it once so the panel is not empty on day one, and
assembles the payload the panel requests over the websocket.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util

from .const import DEFAULT_SENSOR_STALE_MINUTES
from .dashboard_archive import DashboardArchive, spread_at
from .engine.indoor_signal import IndoorSignal
from .faults import clear_fault, note_fault
from .learning.strip_signal import replay_duct_strips

_LOGGER = logging.getLogger(__name__)

BACKFILL_DAYS = 10
BACKFILL_STEP_MINUTES = 5
# Below this many logged hours the archive is treated as new and backfilled.
BACKFILL_IF_FEWER_HOURS = 24


def _heat_setpoint(thermo_state: Any) -> float | None:
    """The heating setpoint in force, whichever mode the thermostat is in."""
    low = getattr(thermo_state, "target_temp_low", None)
    if low is not None:
        return low
    if getattr(thermo_state, "hvac_mode", None) == "heat":
        return getattr(thermo_state, "target_temp", None)
    return None


def _local_stamp(iso_utc: str | None) -> str | None:
    if not iso_utc:
        return None
    try:
        return dt_util.as_local(datetime.fromisoformat(iso_utc)).strftime("%Y-%m-%dT%H:%M")
    except (TypeError, ValueError):
        return None


def _fill_forward(series: list[tuple[datetime, Any]], grid: list[datetime]) -> list[Any]:
    """Last value at or before each grid instant (None before the first)."""
    out: list[Any] = []
    index = 0
    last: Any = None
    for instant in grid:
        while index < len(series) and series[index][0] <= instant:
            if series[index][1] is not None:
                last = series[index][1]
            index += 1
        out.append(last)
    return out


def _fill_forward_fresh(series: list[tuple[datetime, Any]], grid: list[datetime], max_age: timedelta) -> list[Any]:
    """Like ``_fill_forward``, but a reading lapses after ``max_age`` and an unavailable row clears it.

    For room sensors, which the live cycle trusts for as long as this and
    drops while they report unavailable.
    """
    out: list[Any] = []
    index = 0
    last: Any = None
    last_when: datetime | None = None
    for instant in grid:
        while index < len(series) and series[index][0] <= instant:
            last_when, last = series[index]
            index += 1
        out.append(last if last_when is not None and instant - last_when <= max_age else None)
    return out


def _round(value: float | None, digits: int) -> float | None:
    return None if value is None else round(value, digits)


def open_hour(archive: DashboardArchive) -> list[Any] | None:
    """The archive's hour in progress, shaped like its hourly rows (minutes so far)."""
    bucket = getattr(archive, "_bucket", None)
    if not bucket or bucket.get("min", 0) <= 0:
        return None
    return [
        bucket["key"],
        _round(bucket["in"] / bucket["n_in"], 1) if bucket["n_in"] else None,
        _round(bucket["out"] / bucket["n_out"], 1) if bucket["n_out"] else None,
        round(bucket["heat"], 1),
        round(bucket["cool"], 1),
        round(bucket["aux"], 1),
        _round(bucket["sp"], 1),
        round(min(1.0, bucket["ctl"] / bucket["min"]), 2),
    ]


def recent_setpoints(ledger: Any, since: datetime) -> list[list[Any]]:
    """The thermostat's setpoints since ``since``, from the twin's day rows.

    ``[ISO time, mode, heat setpoint, cool setpoint]`` (°F) at each change;
    the row in force at ``since`` comes first, stamped ``since``.
    """
    days = [ledger.inputs[key] for key in sorted(ledger.inputs)[-2:]]
    sources = [(day.start, day.setpoints) for day in days]
    live = getattr(ledger, "_open", None)
    if live is not None:
        sources.append((live.start, live.setpoints))
    before = None
    out: list[list[Any]] = []
    for start, rows in sources:
        for minute, mode, heat, cool in rows:
            when = start + timedelta(minutes=minute)
            if when <= since:
                before = [since.isoformat(), mode, heat, cool]
            else:
                out.append([when.isoformat(), mode, heat, cool])
    return ([before] if before else []) + out


def forecast_with_spread(
    points: list[dict[str, Any]], spread: dict[str, Any] | None, now: datetime, local_hour: Any
) -> list[dict[str, Any]]:
    """Copies of the forecast points, each ahead of now carrying ``spread``.

    ``spread`` is ``[low, high]``, offsets in °F from the point's indoor
    forecast that nine in ten readings at that lead and hour of day fell
    between. ``local_hour(t)`` gives the hour of day at ``t``.
    """
    if not spread:
        return list(points)
    out = []
    for point in points:
        try:
            t = datetime.fromisoformat(point["time"])
        except (KeyError, TypeError, ValueError):
            out.append(point)
            continue
        lead = (t - now).total_seconds() / 3600.0
        if lead < 0:
            out.append(point)
            continue
        lo, hi = spread_at(spread, lead, local_hour(t))
        out.append({**point, "spread": [round(lo, 2), round(hi, 2)]})
    return out


def meter_check(effect: dict | None, measured: dict | None, trial: dict | None) -> dict[str, Any]:
    """Whether the meter agrees with the twin about what the optimizer saved.

    ``effect`` is the twin's 30-day optimizer effect (kWh over the window,
    with its noise band as a fraction); ``measured`` the weather-normalized
    regression's verdict on the same kind of days. They agree when they are
    closer than the two uncertainties added. ``trial`` is the A/B trial,
    the strongest check there is when one has been run.
    """
    twin_kwh = (effect or {}).get("kwh")
    measured_kwh = (measured or {}).get("saved_kwh")
    agrees = None
    if twin_kwh is not None and measured_kwh is not None:
        allowance = abs(twin_kwh) * float((effect or {}).get("band") or 0.0)
        allowance += float((measured or {}).get("uncertainty_kwh") or 0.0)
        agrees = abs(twin_kwh - measured_kwh) <= max(allowance, 1.0)
    return {
        "twin_kwh": twin_kwh,
        "twin_days": (effect or {}).get("days"),
        "twin_arm": (effect or {}).get("key"),
        "measured_kwh": None if measured_kwh is None else round(measured_kwh, 1),
        "measured_pct": None if not measured or measured.get("saved_pct") is None else round(measured["saved_pct"], 1),
        "measured_days": (measured or {}).get("days", 0),
        "measured_uncertainty_kwh": None
        if not measured or measured.get("uncertainty_kwh") is None
        else round(measured["uncertainty_kwh"], 1),
        "agrees": agrees,
        "ab_trial": trial,
    }


def replay_history(
    archive: DashboardArchive,
    grid: list[datetime],
    *,
    indoor: list[float | None],
    outdoor: list[float | None],
    action: list[str | None],
    aux: list[bool | None],
    heat_setpoint: list[float | None],
) -> int:
    """Feed aligned historical series through the archive. Returns steps fed."""
    fed = 0
    for i, instant in enumerate(grid):
        if action[i] is None and indoor[i] is None:
            continue
        archive.record_cycle(
            instant,
            dt_util.as_local(instant),
            indoor=indoor[i],
            outdoor=outdoor[i],
            hvac_action=action[i],
            aux_active=bool(aux[i]),
            heat_setpoint=heat_setpoint[i],
            interval_minutes=BACKFILL_STEP_MINUTES,
            controlled=False,
        )
        fed += 1
    return fed


class DashboardMixin:
    """Dashboard archive plumbing for the coordinator."""

    dashboard_archive: DashboardArchive

    def _planned_recovery_today(self, local_now: datetime) -> tuple[str | None, str | None]:
        """(planned start, deadline) for this morning, as local minute stamps."""
        today = local_now.date()
        for plan in self.strategic.recovery_plan:
            deadline = _local_stamp(plan.get("target_time"))
            if deadline and deadline[:10] == today.isoformat():
                return _local_stamp(plan.get("recovery_start")), deadline
        return None, None

    def _record_dashboard_cycle(
        self,
        now: datetime,
        thermo_state: Any,
        outdoor_temp: float | None,
        aux_heat_active: bool,
    ) -> None:
        local_now = dt_util.as_local(now)
        planned_start, deadline = self._planned_recovery_today(local_now)
        # thermo_state carries the model's indoor temperature by this point;
        # the chart shows the same signal the forecast is made in.
        thermostat_indoor = getattr(thermo_state, "indoor_temp", None)
        shown_indoor = getattr(self, "_model_indoor_temp", None)
        action = getattr(thermo_state, "hvac_action", None)
        if aux_heat_active and action not in ("heating", "cooling"):
            action = "heating"  # strips alone still heat the house
        self.dashboard_archive.record_cycle(
            now,
            local_now,
            indoor=shown_indoor if shown_indoor is not None else thermostat_indoor,
            forecast_indoor=thermostat_indoor,
            outdoor=outdoor_temp,
            hvac_action=action,
            aux_active=bool(aux_heat_active),
            heat_setpoint=_heat_setpoint(thermo_state),
            interval_minutes=self.update_interval.total_seconds() / 60.0 if self.update_interval else 5.0,
            controlled=self.optimizer_is_controlling,
            planned_start=planned_start,
            deadline=deadline,
        )

    def dashboard_payload(self) -> dict[str, Any]:
        """Everything the panel cannot read from entity states or the recorder."""
        now = datetime.now(UTC)
        local_now = dt_util.as_local(now)
        payload = self.dashboard_archive.payload(now, local_now)

        fit = self.energy_baseline.fit()
        diagnostics = self.energy_baseline.diagnostics()
        payload["energy"] = {
            "days": [
                {
                    "d": day.date,
                    "kwh": round(day.kwh, 2),
                    "out": round(day.mean_outdoor_f, 1),
                    "label": day.label,
                }
                for day in self.energy_baseline.days
                if day.usable
            ][-400:],
            "source": fit.source,
            "kwh_per_hdd": round(fit.kwh_per_hdd, 4),
            "kwh_per_cdd": round(fit.kwh_per_cdd, 4),
            "baseline_days": diagnostics["baseline_days"],
            "optimized_days": diagnostics["optimized_days"],
            "days_until_fit": diagnostics["days_until_measured_fit"],
        }
        # What the heat pump draws, learned from the whole-home meter (coordinator_power.py).
        power = self._power_fit_data(now) if hasattr(self, "_power_fit_data") else {}
        payload["power"] = {
            "fit": power.get("power_fit"),
            "meter": power.get("power_fit_meter"),
            "meter_lag_hours": power.get("power_fit_meter_lag_hours"),
            "meter_error": power.get("power_fit_meter_error"),
            "hours_recorded": power.get("power_fit_hours_recorded", 0),
            "strip_hours_estimated": power.get("strip_hours_estimated") or {},
            "review": power.get("power_review") or [],
        }
        payload["plan"] = {
            "recovery": [
                {
                    "mode": plan.get("mode"),
                    "start": _local_stamp(plan.get("recovery_start")),
                    "deadline": _local_stamp(plan.get("target_time")),
                    "night_floor": plan.get("night_floor"),
                    "day_floor": plan.get("day_floor"),
                    # Strip heat the plan expects, and what the configured setback would have cost.
                    "strip_minutes": plan.get("strip_minutes"),
                    "energy_kwh": plan.get("energy_kwh"),
                    "configured_night_floor": plan.get("configured_night_floor"),
                    "configured_strip_minutes": plan.get("configured_strip_minutes"),
                    "configured_energy_kwh": plan.get("configured_energy_kwh"),
                }
                for plan in self.strategic.recovery_plan
            ],
            "controlling": self.optimizer_is_controlling,
            "monitor_only": bool(self._monitor_only),
            "forecast_basis": getattr(self, "_forecast_basis", "plan"),
            "forecast_model": getattr(self, "_forecast_model", "tables"),
            # When heating or cooling starts next, and how past ranges did (engine/start_timing.py).
            "next_start": self._next_start_data(),
            "next_start_record": self.twin_ledger.starts.score(),
        }
        try:
            payload["twin"] = self.twin_payload()
        except (ValueError, TypeError, AttributeError, KeyError, ZeroDivisionError):
            _LOGGER.warning("Twin payload failed", exc_info=True)
            payload["twin"] = None
        try:
            payload["meter_check"] = meter_check(
                (payload.get("twin") or {}).get("effect"),
                self.savings_tracker.measured_savings_window(days=30),
                self.ab_trial.result(),
            )
            clear_fault(self, "meter_check")
        except (ValueError, TypeError, AttributeError, KeyError, ZeroDivisionError):
            note_fault(_LOGGER, self, "meter_check", "Meter check failed")
            payload["meter_check"] = None
        # What to change, what is coming and which rate plan (coordinator_advice.py).
        try:
            payload["advice"] = self.advice_payload(payload.get("twin"))
            payload["rate_compare"] = self.rate_compare_payload()
            payload["outlook"] = {
                "strip": getattr(self, "_strip_outlook", None),
                "windows": getattr(self, "_window_outlook", None),
                "cooler_outside": self.cooler_outside_payload(),
            }
        except (ValueError, TypeError, AttributeError, KeyError, ZeroDivisionError):
            _LOGGER.warning("Advice payload failed", exc_info=True)
        try:
            payload.update(self._panel_sections())
        except (ValueError, TypeError, AttributeError, KeyError, ZeroDivisionError):
            _LOGGER.warning("Panel state failed", exc_info=True)
        schedule = payload.get("schedule")
        if schedule and schedule.get("forecast"):
            schedule["forecast"] = forecast_with_spread(
                schedule["forecast"],
                (payload.get("verification") or {}).get("spread"),
                now,
                lambda t: dt_util.as_local(t).hour,
            )
        payload["generated"] = local_now.strftime("%Y-%m-%dT%H:%M")
        return payload

    def _aux_threshold_shown(self, d: dict[str, Any]) -> dict[str, Any]:
        """The outdoor temperature below which backup heat is expected, and where it came from.

        The thermostat's own setting, where it is entered, over the learned
        figure: it is the one the simulations use.
        """
        thermostat = self._twin_thermostat() if hasattr(self, "_twin_thermostat") else {}
        setting = thermostat.get("aux_max_outdoor_f")
        if setting is not None:
            return {"aux_threshold": setting, "aux_threshold_learned": True, "aux_threshold_source": "thermostat"}
        return {
            "aux_threshold": d.get("aux_heat_threshold_f"),
            "aux_threshold_learned": d.get("aux_heat_threshold_learned"),
            "aux_threshold_source": "learned",
        }

    def _panel_sections(self) -> dict[str, Any]:
        """What the panel shows that it used to read from entity attributes.

        Temperatures are °F (the panel converts to the user's unit); energy is
        kWh; money is in Home Assistant's currency.
        """
        d = self.data or {}
        aux_shown = self._aux_threshold_shown(d)
        try:
            thermo = self.thermostat.read_state()
        except (AttributeError, TypeError, ValueError):
            thermo = None
        today = self.savings_tracker.today()
        rate = d.get("electricity_rate")
        typical = getattr(self.twin_ledger, "typical", None) or {}
        return {
            "now": {
                "status": self.status,
                "indoor": _round(getattr(self, "_model_indoor_temp", None), 2),
                "house": _round(getattr(self, "_house_temp", None), 2),
                "thermostat": _round(getattr(self, "_thermostat_indoor_temp", None), 2),
                "offset": d.get("thermostat_offset_expected"),
                "outdoor": (d.get("outdoor_temp_info") or {}).get("value"),
                "outdoor_source": (d.get("outdoor_temp_info") or {}).get("source"),
                "humidity": d.get("indoor_humidity"),
                "feels_like": d.get("apparent_temperature"),
                "hvac_mode": getattr(thermo, "hvac_mode", None),
                "hvac_action": getattr(thermo, "hvac_action", None),
                "setpoint": getattr(thermo, "target_temp", None),
                "setpoint_low": getattr(thermo, "target_temp_low", None),
                "setpoint_high": getattr(thermo, "target_temp_high", None),
                "target_setpoint": d.get("target_setpoint"),
                "next_action": d.get("next_action"),
                "phase": d.get("phase"),
                "aux_active": bool(d.get("aux_heat_active")),
                "monitor_only": bool(d.get("monitor_only")),
                "paused": bool(d.get("paused")),
                "override": bool(d.get("override_detected")),
                "energy_today_kwh": today["kwh"],
                "energy_source": today["energy_source"],
                "aux_kwh_today": today["aux_kwh"],
                "cost_today": None if rate is None else round(today["kwh"] * rate, 2),
                "rate": rate,
                "co2_intensity": d.get("co2_intensity"),
            },
            "schedule": {
                "entries": (d.get("schedule_detail") or [])[:24],
                "forecast": (d.get("forecast_detail") or [])[:24],
                "weather": (d.get("weather_forecast") or [])[:24],
                "basis": d.get("forecast_basis", "plan"),
                "label": d.get("plan_label"),
                "savings_pct": d.get("savings_pct"),
                "planner": d.get("planner"),
                # Hourly prices, only when they differ through the day.
                "rates": d.get("hour_rates") or [],
                "price_shifting": d.get("price_shifting", True),
                "own_entries": (d.get("own_schedule_detail") or [])[:48],
            },
            "model": {
                "confidence": d.get("profiler_confidence"),
                "observations": d.get("profiler_observations"),
                "modes": d.get("profiler_mode_detail"),
                "chart": d.get("profiler_chart_data"),
                "time_constant_h": d.get("thermal_time_constant_hours"),
                "heating_rate": d.get("effective_heating_capacity"),
                "cooling_rate": d.get("effective_cooling_capacity"),
                **aux_shown,
                "mae": d.get("model_accuracy_mae"),
                "bias": d.get("model_bias"),
                "prediction_error": d.get("prediction_error"),
                "tactical": {"state": d.get("tactical_state"), "correction": d.get("tactical_correction")},
            },
            "checkpoint": self.checkpoint_payload() if hasattr(self, "checkpoint_payload") else None,
            "learning": {
                "history_replayed": bool(d.get("history_bootstrap_completed")),
                "model_pct": d.get("profiler_confidence"),
                # The thermostat-schedule forecast needs two days of setpoints.
                "schedule_days": len(self.twin_ledger.inputs),
                "schedule_days_needed": 2,
                # The Energy tab's trend lines need ten days in season.
                "archive_days": len(getattr(self.dashboard_archive, "_days", [])),
                "archive_days_needed": 10,
                # The optimizer's effect is measured against the household's usual schedule.
                "usual_schedule": sorted(typical),
            },
            "inputs": {
                "sources": d.get("source_health"),
                "indoor": d.get("indoor_temp_info"),
                "outdoor": d.get("outdoor_temp_info"),
                "power_entity": getattr(self, "_power_entity_id", None),
                "rate": rate,
                "weather": self._weather_services() if hasattr(self, "_weather_services") else None,
            },
            # The Today chart's last hours: the archive's hourly rows stop at
            # the last whole hour, and keep only the heating setpoint.
            "recent": {
                "hour": open_hour(self.dashboard_archive),
                "setpoints": recent_setpoints(self.twin_ledger, datetime.now(UTC) - timedelta(hours=25)),
            },
            "unit": "F",
        }

    async def _async_recorder_series(
        self, days: int = BACKFILL_DAYS, step_minutes: int = BACKFILL_STEP_MINUTES
    ) -> dict[str, Any] | None:
        """Recorder history on a regular grid, shared by the archive and twin backfills.

        Returns ``{"grid": [...], <series>: [...]}`` with every series filled
        forward onto the grid: ``house`` (H) and ``offset`` (thermostat-minus-
        house samples), rebuilt from the room sensors by IndoorSignal,
        ``indoor`` (H + b, the panel's line), ``thermostat_indoor`` (the
        climate entity's reading), ``outdoor``, ``action``, ``aux``,
        ``heat_setpoint``, ``mode``, ``temperature``, ``target_low``,
        ``target_high`` and ``power`` (None without a power sensor). None when the recorder is unavailable or has no
        thermostat history.
        """
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.history import get_significant_states
        except ImportError:
            return None

        outdoor_ids = list(getattr(self.sensor_hub, "_outdoor_temp_entities", []) or [])[:1]
        aux_id = getattr(self, "_aux_heat_override_entity_id", None)
        entity_ids = [self.climate_entity_id, *outdoor_ids]
        if aux_id:
            entity_ids.append(aux_id)
        # The room sensors, from which H is rebuilt as the live cycle builds it.
        room_ids = [
            eid for eid in getattr(self.sensor_hub, "_indoor_temp_entities", None) or [] if eid not in entity_ids
        ]
        entity_ids.extend(room_ids)
        power_id = getattr(self, "_power_entity_id", None)
        if power_id:
            entity_ids.append(power_id)
        # With no chosen strip sensor, the duct probe says when strips ran.
        duct_id = getattr(self, "_duct_temp_entity", None) if not aux_id else None
        if duct_id and duct_id not in entity_ids:
            entity_ids.append(duct_id)
        # Grid carbon intensity and price, so backfilled twin days are priced hour by hour.
        co2_id = getattr(self, "_co2_entity_id", None)
        rate_id = getattr(self, "_rate_entity_id", None)
        for extra in (co2_id, rate_id):
            if extra and extra not in entity_ids:
                entity_ids.append(extra)

        # Never reach back past a checkpoint: those days are another house.
        days = self._history_days(days) if hasattr(self, "_history_days") else days
        if days <= 0:
            return None
        end = datetime.now(UTC).replace(second=0, microsecond=0)
        start = end - timedelta(days=days)
        try:
            states = await get_instance(self.hass).async_add_executor_job(
                get_significant_states,
                self.hass,
                start,
                end,
                entity_ids,
                None,  # filters
                True,  # include_start_time_state
                False,  # significant_changes_only
                False,  # minimal_response
                False,  # no_attributes
            )
        except Exception:  # noqa: BLE001 - recorder API differs across versions
            _LOGGER.warning("Recorder history query failed", exc_info=True)
            return None

        def _stamp(state: Any) -> datetime | None:
            when = getattr(state, "last_updated", None) or getattr(state, "last_changed", None)
            if when is None:
                return None
            return when if when.tzinfo else when.replace(tzinfo=UTC)

        celsius = str(getattr(self.hass.config.units, "temperature_unit", "")).endswith("C")

        def _number(value: Any, convert: bool = False) -> float | None:
            try:
                number = float(value)
            except (TypeError, ValueError):
                return None
            if number != number:  # NaN
                return None
            return number * 9.0 / 5.0 + 32.0 if convert else number

        climate: list[tuple[datetime, Any]] = []
        for state in states.get(self.climate_entity_id, []):
            when = _stamp(state)
            if when is None or getattr(state, "state", None) in (None, "unavailable", "unknown"):
                continue
            climate.append((when, state))
        if not climate:
            return None

        def _attr(name: str) -> list[tuple[datetime, Any]]:
            return [(when, (state.attributes or {}).get(name)) for when, state in climate]

        def _temps(name: str) -> list[tuple[datetime, float | None]]:
            return [(when, _number(value, celsius)) for when, value in _attr(name)]

        low = _attr("target_temp_low")
        single = [
            (when, (state.attributes or {}).get("temperature") if state.state == "heat" else None)
            for when, state in climate
        ]
        setpoints = [
            (when, _number(value if value is not None else single[i][1], celsius))
            for i, (when, value) in enumerate(low)
        ]
        thermostat_indoor = _temps("current_temperature")
        rooms = {
            eid: [
                (
                    when,
                    None
                    if state.state in ("unavailable", "unknown")
                    else _number(
                        state.state, str((state.attributes or {}).get("unit_of_measurement", "")).endswith("C")
                    ),
                )
                for state in states.get(eid, [])
                if (when := _stamp(state)) is not None
            ]
            for eid in room_ids
        }
        action = [(when, value) for when, value in _attr("hvac_action")]

        if aux_id:
            aux = [
                (when, state.state == "on")
                for state in states.get(aux_id, [])
                if (when := _stamp(state)) is not None and state.state in ("on", "off")
            ]
        else:
            aux = [(when, "aux" in str(value or "").lower()) for when, value in _attr("equipment_running")]

        outdoor: list[tuple[datetime, float | None]] = []
        if outdoor_ids:
            outdoor = [
                (
                    when,
                    _number(
                        state.state,
                        str((state.attributes or {}).get("unit_of_measurement", "")).endswith("C"),
                    ),
                )
                for state in states.get(outdoor_ids[0], [])
                if (when := _stamp(state)) is not None
            ]

        # HVAC power, so the twin's backfilled days carry metered watts
        power: list[tuple[datetime, float | None]] = []
        if power_id:
            for state in states.get(power_id, []):
                when = _stamp(state)
                if when is None:
                    continue
                watts = _number(state.state)
                if watts is not None and str((state.attributes or {}).get("unit_of_measurement", "")) == "kW":
                    watts *= 1000.0
                power.append((when, watts))

        from .adapters.sensor_hub import co2_to_g_per_kwh

        co2_series = (
            [
                (when, co2_to_g_per_kwh(_number(state.state), (state.attributes or {}).get("unit_of_measurement")))
                for state in states.get(co2_id, [])
                if (when := _stamp(state)) is not None
            ]
            if co2_id
            else []
        )
        rate_series = (
            [(when, _number(state.state)) for state in states.get(rate_id, []) if (when := _stamp(state)) is not None]
            if rate_id
            else []
        )
        steps = int((end - start).total_seconds() // (step_minutes * 60))
        grid = [start + timedelta(minutes=step_minutes * i) for i in range(steps)]
        co2_fixed = getattr(self, "_co2_fixed", None)
        flat_rate = getattr(getattr(self, "sensor_hub", None), "_flat_rate", None)
        co2_f = [v if v is not None else co2_fixed for v in _fill_forward(co2_series, grid)]
        price_f = [v if v is not None else flat_rate for v in _fill_forward(rate_series, grid)]
        thermostat_f = _fill_forward(thermostat_indoor, grid)
        action_f = _fill_forward(action, grid)
        max_age = timedelta(minutes=DEFAULT_SENSOR_STALE_MINUTES)
        rooms_f = {eid: _fill_forward_fresh(series, grid, max_age) for eid, series in rooms.items()}
        # H + b, built by the same IndoorSignal as the live cycle. The panel's
        # line is H on the thermostat's scale with the offsets known now.
        live_signal = getattr(self, "indoor_signal", None)
        signal = IndoorSignal(getattr(live_signal, "time_zone", None))
        thermostat_sensors = getattr(self.sensor_hub, "thermostat_sensor_ids", frozenset())
        house: list[float | None] = []
        offset: list[float | None] = []
        indoor: list[float | None] = []
        for i, instant in enumerate(grid):
            readings = {eid: values[i] for eid, values in rooms_f.items() if values[i] is not None}
            step = signal.step(readings, thermostat_f[i], action_f[i], instant, thermostat_sensors=thermostat_sensors)
            house.append(step.house)
            offset.append(step.offset)
            if step.house is not None and step.includes_rooms and live_signal is not None:
                indoor.append(step.house + live_signal.offset_at(instant))
            else:
                indoor.append(step.house)
        outdoor_f = _fill_forward(outdoor, grid)
        aux_f = _fill_forward(aux, grid)
        reports_equipment = any("equipment_running" in (state.attributes or {}) for _when, state in climate)
        if duct_id and not reports_equipment:
            duct_f = _fill_forward_fresh(
                [
                    (
                        when,
                        _number(
                            state.state, str((state.attributes or {}).get("unit_of_measurement", "")).endswith("C")
                        ),
                    )
                    for state in states.get(duct_id, [])
                    if (when := _stamp(state)) is not None
                ],
                grid,
                max_age,
            )
            aux_f = replay_duct_strips(
                [
                    (instant.timestamp(), duct_f[i], action_f[i] == "heating", outdoor_f[i])
                    for i, instant in enumerate(grid)
                ],
                getattr(self, "duct_strip_detector", None),
            )
        return {
            "grid": grid,
            "indoor": indoor,
            "house": house,
            "offset": offset,
            "thermostat_indoor": thermostat_f,
            "outdoor": outdoor_f,
            "action": action_f,
            "aux": aux_f,
            "heat_setpoint": _fill_forward(setpoints, grid),
            "mode": _fill_forward([(when, state.state) for when, state in climate], grid),
            "temperature": _fill_forward(_temps("temperature"), grid),
            "target_low": _fill_forward(_temps("target_temp_low"), grid),
            "target_high": _fill_forward(_temps("target_temp_high"), grid),
            "power": _fill_forward(power, grid) if power else None,
            "co2": co2_f,
            "price": price_f,
        }

    async def async_backfill_dashboard_archive(self) -> None:
        """Replay recorder history into a new archive so the panel has a past.

        Runs once, when fewer than a day of hours have been logged. It fills
        the hourly log and the morning recoveries; forecast scoring cannot be
        backfilled because past plans were never stored.
        """
        if self.dashboard_archive.hour_count >= BACKFILL_IF_FEWER_HOURS:
            return
        series = await self._async_recorder_series()
        if series is None:
            return
        archive = DashboardArchive()
        fed = replay_history(
            archive,
            series["grid"],
            indoor=series["indoor"],
            outdoor=series["outdoor"],
            action=series["action"],
            aux=series["aux"],
            heat_setpoint=series["heat_setpoint"],
        )
        if archive.hour_count <= self.dashboard_archive.hour_count:
            return
        # Keep anything the live archive has already scored; take the history.
        live = self.dashboard_archive.to_dict()
        merged = archive.to_dict()
        merged["pending"] = live["pending"]
        merged["samples"] = live["samples"]
        merged["last_plan_hour"] = live["last_plan_hour"]
        self.dashboard_archive = DashboardArchive.from_dict(merged)
        _LOGGER.info("Dashboard archive backfilled from %d recorder steps (%d hours)", fed, archive.hour_count)
