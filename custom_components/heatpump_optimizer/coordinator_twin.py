"""Coordinator mixin for the twin ledger (TWIN_STATS_SPEC section 6).

The ledger and the twin engine are plain Python. This mixin is the Home
Assistant side: one feed per cycle, the day close, a one-time recorder
backfill, the history import service, the sensor summary and the panel
payload. Observation only: nothing here writes a setpoint or touches the
lifetime savings ledger.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util

from .const import (
    CONF_THERMOSTAT_AUX_MAX_OUTDOOR_F,
    CONF_THERMOSTAT_COMP_MIN_OUTDOOR_F,
    CONF_THERMOSTAT_OUTDOOR_NIGHT_OFFSET_F,
    CONF_TWIN_REFERENCE_COOL_F,
    CONF_TWIN_REFERENCE_HEAT_F,
    DEFAULT_TWIN_REFERENCE_F,
)
from .engine.data_types import ScheduleEntry
from .engine.start_timing import HORIZON, MIDDLE, REFRESH, RUNNING, SAMPLE, NextStart, next_start
from .engine.thermal_simulator import ThermalSimulator
from .engine.thermostat_schedule import expected_entries
from .engine.twin import parse_beestat_csv, plan_row, setpoint_row
from .faults import clear_fault, note_fault
from .learning.twin_ledger import TRUSTED_GRADES, TwinLedger, replay_twin_history

_LOGGER = logging.getLogger(__name__)

TWIN_BACKFILL_DAYS = 10
TWIN_BACKFILL_IF_FEWER_DAYS = 2
TWIN_SUMMARY_TTL_S = 900


def twin_location(hass: Any) -> tuple[str, float | None, float | None]:
    """``(time zone, latitude, longitude)`` from HA config, tolerant of mocks."""
    cfg = getattr(hass, "config", None)
    tz = getattr(cfg, "time_zone", None)
    lat = getattr(cfg, "latitude", None)
    lon = getattr(cfg, "longitude", None)
    return (
        tz if isinstance(tz, str) and tz else "UTC",
        float(lat) if isinstance(lat, (int, float)) else None,
        float(lon) if isinstance(lon, (int, float)) else None,
    )


def _between(entries: list[ScheduleEntry], start: datetime, end: datetime) -> list[ScheduleEntry]:
    """The part of ``entries`` from ``start`` to ``end``."""
    return [
        replace(e, start_time=max(e.start_time, start), end_time=min(e.end_time, end))
        for e in entries
        if e.end_time > start and e.start_time < end
    ]


class TwinMixin:
    """Twin ledger plumbing for the coordinator."""

    twin_ledger: TwinLedger

    # -- settings ----------------------------------------------------------

    def _twin_reference(self) -> tuple[float, float]:
        opts = self.entry.options if getattr(self, "entry", None) is not None else {}
        try:
            heat = float(opts.get(CONF_TWIN_REFERENCE_HEAT_F, DEFAULT_TWIN_REFERENCE_F))
            cool = float(opts.get(CONF_TWIN_REFERENCE_COOL_F, DEFAULT_TWIN_REFERENCE_F))
        except (TypeError, ValueError):
            heat = cool = DEFAULT_TWIN_REFERENCE_F
        return heat, cool

    def _twin_thermostat(self) -> dict[str, float]:
        """The thermostat's own thresholds from the options, the ones that are set.

        ``aux_max_outdoor_f``: no strip heat above it. ``comp_min_outdoor_f``:
        no compressor below it. ``outdoor_night_offset_f``: how far below the
        outdoor sensor the thermostat's weather reads after dark.
        """
        opts = self.entry.options if getattr(self, "entry", None) is not None else {}
        out: dict[str, float] = {}
        for key, conf in (
            ("aux_max_outdoor_f", CONF_THERMOSTAT_AUX_MAX_OUTDOOR_F),
            ("comp_min_outdoor_f", CONF_THERMOSTAT_COMP_MIN_OUTDOOR_F),
            ("outdoor_night_offset_f", CONF_THERMOSTAT_OUTDOOR_NIGHT_OFFSET_F),
        ):
            try:
                value = opts.get(conf)
                if value is not None and value != "":
                    out[key] = float(value)
            except (TypeError, ValueError, AttributeError):
                continue
        return out

    def _twin_close_kwargs(self) -> dict[str, Any]:
        hub = self.sensor_hub
        ref_heat, ref_cool = self._twin_reference()
        learner = getattr(self, "aux_heat_learner", None)
        return {
            "rated_heat": float(getattr(hub, "_heating_watts", 3500.0) or 3500.0),
            "rated_cool": float(getattr(hub, "_cooling_watts", 3500.0) or 3500.0),
            "aux_kw": getattr(self, "_aux_heat_kw", None),
            # The whole-home meter fit, when there is one, and whether stored
            # power-sensor sums still mean anything (no sensor: they do not).
            "power_fit": getattr(self, "power_fit", None),
            "use_metered": bool(getattr(self, "_power_entity_id", None)),
            "ref_heat": ref_heat,
            "ref_cool": ref_cool,
            "aux_threshold": learner.threshold_f if learner is not None and learner.is_learned else None,
        }

    def _degree_step_f(self) -> float:
        """One degree of the user's scale, in F: 1.8 on a °C install."""
        cfg = getattr(getattr(self, "hass", None), "config", None)
        unit = str(getattr(getattr(cfg, "units", None), "temperature_unit", ""))
        return 1.8 if unit.endswith("C") else 1.0

    def _twin_prices_now(self) -> tuple[float | None, float | None]:
        """The current electricity price and carbon intensity (or the fixed figure)."""
        hub = getattr(self, "sensor_hub", None)
        if hub is None:
            return None, None
        try:
            return hub.read_electricity_rate(), hub.read_co2_intensity()
        except (AttributeError, TypeError, ValueError):
            return None, None

    def _twin_set_location(self) -> None:
        _, lat, lon = twin_location(self.hass)
        if lat is not None and lon is not None:
            self.twin_ledger.set_location(lat, lon)

    # -- per cycle ---------------------------------------------------------

    def _record_twin_cycle(
        self,
        now: datetime,
        thermo_state: Any,
        outdoor_temp: float | None,
        aux_heat_active: bool,
        power_watts: float | None,
        power_measured: bool,
        forecast: list | None,
    ) -> None:
        cloud = sun = None
        if forecast:
            cloud = getattr(forecast[0], "cloud_cover", None)
            sun = getattr(forecast[0], "sun_elevation", None)
        mode, heat_sp, cool_sp = plan_row(self._get_current_entry(now))
        # The twin's house model learns from H, like every other model, and
        # its simulated thermostat compares H + b with the setpoints. The
        # recorder backfill and an import build the same pair
        # (engine/indoor_signal.py).
        house = getattr(self, "_house_temp", None)
        offset_sample = self._thermostat_offset_sample() if hasattr(self, "_thermostat_offset_sample") else None
        price, co2 = self._twin_prices_now()
        self.twin_ledger.degree_step = self._degree_step_f()
        self.twin_ledger.thermostat = self._twin_thermostat()
        res = self.twin_ledger.record_cycle(
            now,
            indoor_temp=house if house is not None else getattr(thermo_state, "indoor_temp", None),
            offset=offset_sample,
            co2=co2,
            price=price,
            outdoor_temp=outdoor_temp,
            hvac_mode=getattr(thermo_state, "hvac_mode", None),
            target_temp=getattr(thermo_state, "target_temp", None),
            target_low=getattr(thermo_state, "target_temp_low", None),
            target_high=getattr(thermo_state, "target_temp_high", None),
            hvac_action=getattr(thermo_state, "hvac_action", None),
            aux_active=bool(aux_heat_active),
            power_watts=power_watts,
            power_measured=bool(power_measured),
            controlled=bool(self.optimizer_is_controlling),
            cloud=cloud,
            sun_elevation=sun,
            plan=(mode, heat_sp, cool_sp),
            outdoor_humidity=self._twin_outdoor_humidity(),
        )
        if res is None:
            return
        day, next_top = res
        self._twin_set_location()
        base_model = self._get_active_model()
        self.twin_ledger.close_day(day, base_model=base_model, next_top=next_top, **self._twin_close_kwargs())
        self._twin_summary_cache = None
        if hasattr(self, "_checkpoint_day_rolled"):
            self._checkpoint_day_rolled(now.astimezone(self.twin_ledger.tz).date().isoformat())
        # The day just closed may have given the fit enough days to simulate
        # the stored days it could not before. Run them now, not at the next
        # restart.
        if self.twin_ledger.pending_ready(base_model):
            self._schedule_twin_catch_up()
        # The setback depth runs take in the day just closed.
        self._schedule_twin_depth()

    def _twin_outdoor_humidity(self) -> float | None:
        """Outdoor relative humidity now, from the configured sensors; None when stale or absent."""
        hub = getattr(self, "sensor_hub", None)
        if hub is None or not hasattr(hub, "read_outdoor_humidity"):
            return None
        try:
            snapshot = getattr(getattr(self, "strategic", None), "forecast_snapshot", None)
            reading = hub.read_outdoor_humidity(forecast_snapshot=snapshot)
            if reading is None or getattr(reading, "stale", False):
                return None
            value = float(reading.value)
        except (AttributeError, TypeError, ValueError):
            return None
        return value if 0.0 <= value <= 100.0 else None

    def _schedule_twin_catch_up(self) -> None:
        coro = self.async_resimulate_twin_reference()
        entry = getattr(self, "entry", None)
        if hasattr(entry, "async_create_background_task"):
            entry.async_create_background_task(self.hass, coro, "hpo.twin_catch_up")
        else:
            self.hass.async_create_task(coro)

    def _schedule_twin_depth(self) -> None:
        """Start the setback depth runs in the background; a day close never waits on them."""
        entry = getattr(self, "entry", None)
        background = getattr(entry, "async_create_background_task", None)
        plain = getattr(getattr(self, "hass", None), "async_create_task", None)
        if background is not None:
            background(self.hass, self.async_refresh_twin_depth(), "hpo.twin_depth")
        elif plain is not None:
            plain(self.async_refresh_twin_depth())

    async def async_refresh_twin_depth(self) -> None:
        """Run the setback depth comparison over the kept days, off the event loop.

        Reads a copy of the ledger and changes nothing stored: the result
        lives in memory and is rebuilt after a restart and at each day close.
        """
        if getattr(self, "_twin_depth_running", False):
            return
        self._twin_depth_running = True
        try:
            ledger = self.twin_ledger
            ledger.degree_step = self._degree_step_f()
            ledger.thermostat = self._twin_thermostat()
            self._twin_set_location()
            snapshot = ledger.to_dict()
            tz = ledger.tz
            base_model = self._get_active_model()
            rate, _ = self._twin_prices_now()

            def _run() -> tuple[dict | None, dict | None]:
                copy = TwinLedger.from_dict(snapshot, tz)
                depth = copy.setback_depths(base_model, price=rate)
                try:
                    whatifs = copy.what_ifs(base_model, price=rate)
                except (ValueError, TypeError, AttributeError, KeyError, ZeroDivisionError, IndexError):
                    _LOGGER.warning("What-if runs failed", exc_info=True)
                    whatifs = None
                return depth, whatifs

            self._twin_depth, self._twin_whatifs = await self.hass.async_add_executor_job(_run)
            self._twin_summary_cache = None
        except (ValueError, TypeError, AttributeError, KeyError, ZeroDivisionError, IndexError):
            _LOGGER.warning("Setback depth runs failed", exc_info=True)
        finally:
            self._twin_depth_running = False

    # -- forecast under the thermostat's own schedule -----------------------

    def _thermostat_gap(self, now: datetime) -> float:
        """What the thermostat reads now beyond what it usually does at this hour, F."""
        signal = getattr(self, "indoor_signal", None)
        step = signal.last if signal is not None else None
        if step is None or step.offset is None:
            return 0.0
        return step.offset - signal.offset_at(now)

    # -- when the equipment starts next --------------------------------------

    def _next_start_search(
        self, now: datetime, thermo_state: Any, forecast: list | None, model: Any
    ) -> Callable[[], NextStart | None] | None:
        """The search for the next start, ready to run in any thread. None when there is nothing to look for."""
        mode = getattr(thermo_state, "hvac_mode", None)
        if (
            getattr(thermo_state, "indoor_temp", None) is None
            or mode not in ("heat", "cool", "heat_cool")
            or getattr(thermo_state, "hvac_action", None) in RUNNING
            or not forecast
        ):
            return None
        until = min(now + HORIZON, forecast[-1].time)
        if until - now < timedelta(hours=1):
            return None
        basis = "thermostat" if getattr(self, "_forecast_basis", "plan") == "thermostat" else "plan"
        if basis == "thermostat":
            current = setpoint_row(
                mode, thermo_state.target_temp, thermo_state.target_temp_low, thermo_state.target_temp_high
            )
            entries = expected_entries(self.twin_ledger.inputs.values(), now, until, self.twin_ledger.tz, current)
        else:
            schedule = self.strategic.schedule
            entries = _between(schedule.entries if schedule else [], now, until)
        if not entries:
            return None
        run = self._simulation_from(now, thermo_state, forecast, model, entries, own=basis == "thermostat")
        hour = now.astimezone(self.twin_ledger.tz).hour
        learned = self.twin_ledger.starts.learned(hour)
        return lambda: next_start(now, until, basis, run, learned, hour)

    async def _async_refresh_next_start(self, now: datetime, thermo_state: Any, forecast: list | None) -> None:
        """Work out the next start again when it is half an hour old or something it rests on changed."""
        rests_on = (
            getattr(self, "_forecast_basis", "plan"),
            getattr(thermo_state, "hvac_mode", None),
            getattr(thermo_state, "hvac_action", None) in RUNNING,
            getattr(thermo_state, "target_temp", None),
            getattr(thermo_state, "target_temp_low", None),
            getattr(thermo_state, "target_temp_high", None),
        )
        last = getattr(self, "_next_start_from", None)
        if last is not None and last[1] == rests_on and now - last[0] < REFRESH:
            found = self._next_start
            # Its likely time can pass with nothing started: look again from here.
            if found is None or found.likely is None or now < found.likely + SAMPLE:
                return
        try:
            search = self._next_start_search(now, thermo_state, forecast, self._get_active_model())
            self._next_start = await self.hass.async_add_executor_job(search) if search is not None else None
            clear_fault(self, "next_start")
        except (ValueError, TypeError, AttributeError, KeyError, IndexError, ZeroDivisionError):
            note_fault(_LOGGER, self, "next_start", "Working out the next start failed")
            self._next_start = None
        self._next_start_from = (now, rests_on)
        self._hold_next_start()

    def _hold_next_start(self) -> None:
        """Have the ledger in place now, whatever a background job made of it, settle this range."""
        if self._next_start is not None:
            self.twin_ledger.starts.hold(self._next_start)

    def _next_start_data(self) -> dict[str, Any] | None:
        """The next start for the sensor and the panel, None while running or with none in sight."""
        found = getattr(self, "_next_start", None)
        if found is None:
            return None
        return {
            "mode": found.mode,
            "earliest": found.earliest.isoformat(),
            "likely": found.likely.isoformat() if found.likely is not None else None,
            "latest": found.latest.isoformat() if found.latest is not None else None,
            # Half the starts fall between these two.
            "usual_from": found.usual_from.isoformat() if found.usual_from is not None else None,
            "usual_to": found.usual_to.isoformat() if found.usual_to is not None else None,
        }

    def _thermostat_schedule_simulation(
        self,
        now: datetime,
        end: datetime,
        thermo_state: Any,
        forecast: list | None,
        model: Any,
    ) -> list | None:
        """Indoor forecast with the thermostat running its own program.

        For the hours the optimizer is not writing setpoints: the house then
        follows the thermostat, so that is what the forecast should follow.
        None when there is nothing to simulate from.
        """
        # The setpoints this forecast follows, kept for the panel's "Your settings" view.
        self._own_schedule_entries = None
        indoor = getattr(thermo_state, "indoor_temp", None)
        if indoor is None or not forecast or end <= now:
            return None
        current = setpoint_row(
            getattr(thermo_state, "hvac_mode", None),
            getattr(thermo_state, "target_temp", None),
            getattr(thermo_state, "target_temp_low", None),
            getattr(thermo_state, "target_temp_high", None),
        )
        entries = expected_entries(self.twin_ledger.inputs.values(), now, end, self.twin_ledger.tz, current)
        if not entries:
            return None
        self._own_schedule_entries = entries
        return self._simulation_from(now, thermo_state, forecast, model, entries, own=True)(MIDDLE)

    def _plan_simulation(
        self, now: datetime, thermo_state: Any, forecast: list | None, model: Any, entries: list | None
    ) -> list | None:
        """Indoor forecast with the plan's setpoints held, from the house as it is now.

        The planner ranks its candidates from a resting house at the top of the
        hour. Shown beside the thermostat's own forecast, that start made hours
        with the same setpoint run differently: 4.8 h against 5.1 h on a day the
        two only parted at 22:00. So what is published of the plan starts where
        that forecast does: this minute, the compressor as it is, the heat
        earlier runs left in the air. None when there is nothing to simulate from.
        """
        if getattr(thermo_state, "indoor_temp", None) is None or not forecast or not entries:
            return None
        held = _between(entries, now, entries[-1].end_time)
        if not held:
            return None
        return self._simulation_from(now, thermo_state, forecast, model, held, own=False)(MIDDLE)

    def _simulation_from(
        self, now: datetime, thermo_state: Any, forecast: list, model: Any, entries: list, own: bool
    ) -> Callable[[float], list]:
        """``run(lean)``: the house from now on, with the thermostat holding ``entries``.

        ``own`` is its own program, which it may start early for. ``lean`` is
        how much nearer its next start the house is taken to be
        (``engine/start_timing.py``). ``run`` changes nothing of the
        coordinator's, so it can go to another thread.
        """
        ledger = self.twin_ledger
        running = {"heating": "heat", "cooling": "cool"}.get(getattr(thermo_state, "hvac_action", None))
        offset = getattr(self, "_thermostat_offset_at", None)
        preheat, pace = (ledger.preheat, ledger.early_pace_on()) if own else (False, None)
        start = {
            "initial_hvac_on": running is not None,
            "initial_mode": running,
            "initial_run_minutes": ledger.heat_run_minutes if running == "heat" else None,
            "initial_staged_minutes": ledger.staged_minutes if running == "heat" else None,
            "initial_strips_on": running == "heat" and ledger.strips_running,
            "initial_air": {k: list(v) for k, v in ledger.air.units.items()},
            "initial_gap": self._thermostat_gap(now),
        }

        def run(lean: float) -> list:
            simulator = ThermalSimulator(model, offset=offset, preheat=preheat, early_pace=pace, lean=lean)
            return simulator.simulate(thermo_state.indoor_temp, forecast, entries, **start)

        return run

    # -- sensors -----------------------------------------------------------

    def _twin_payload_now(self) -> dict[str, Any]:
        rate, co2 = self._twin_prices_now()
        ref_heat, ref_cool = self._twin_reference()
        self.twin_ledger.degree_step = self._degree_step_f()
        # Kept here, not on the ledger: a background job can swap the ledger.
        self.twin_ledger.depth = getattr(self, "_twin_depth", None)
        self.twin_ledger.whatifs = getattr(self, "_twin_whatifs", None)
        return self.twin_ledger.payload(
            datetime.now(UTC),
            rate=rate,
            co2=co2,
            today_outdoor=self._twin_today_outdoor(),
            base_model=self._get_active_model(),
            ref_heat=ref_heat,
            ref_cool=ref_cool,
        )

    def _twin_today_outdoor(self) -> float | None:
        """Today's full-day mean outdoor temperature: the hours so far, then the forecast.

        The twin's degree figures are kept by whole-day mean, so the rest of
        the day alone (colder by evening, warmer by noon) would look up the
        wrong bin.
        """
        today = dt_util.as_local(datetime.now(UTC)).date()
        hours: dict[int, float] = {}
        open_day = getattr(self.twin_ledger, "_open", None)
        if open_day is not None and open_day.date == today.isoformat():
            for h in range(open_day.hours):
                if open_day.out_n[h]:
                    hours[h] = open_day.out_sum[h] / open_day.out_n[h]
        snapshot = getattr(getattr(self, "strategic", None), "forecast_snapshot", None) or []
        by_hour: dict[int, list[float]] = {}
        for point in snapshot:
            when = getattr(point, "time", None)
            temp = getattr(point, "outdoor_temp", None)
            if when is None or temp is None:
                continue
            local = dt_util.as_local(when)
            if local.date() == today:
                by_hour.setdefault(local.hour, []).append(temp)
        for h, temps in by_hour.items():
            hours.setdefault(h, sum(temps) / len(temps))
        return sum(hours.values()) / len(hours) if hours else None

    def _twin_sensor_data(self) -> dict[str, Any]:
        """Twin figures for the four sensors, cached for a quarter hour."""
        cache = getattr(self, "_twin_summary_cache", None)
        now = datetime.now(UTC)
        if cache is not None and (now - cache[0]).total_seconds() < TWIN_SUMMARY_TTL_S:
            return cache[1]
        try:
            p = self._twin_payload_now()
        except (ValueError, TypeError, AttributeError, KeyError, ZeroDivisionError):
            note_fault(_LOGGER, self, "twin_summary", "Twin summary failed")
            return {}
        clear_fault(self, "twin_summary")
        trusted = p["grade"] in TRUSTED_GRADES
        ref = p["reference"]
        effect = p.get("effect") or {}
        deg = p["degree"]
        data = {
            "twin_grade": p["grade"],
            "twin_accuracy_pct": None if p["gain"] is None else round((p["gain"] - 1) * 100, 1),
            "twin_daily_error_pct": None if p["daily_error"] is None else round(p["daily_error"] * 100, 1),
            "twin_indoor_mae": p["indoor_mae"],
            "twin_days": p["days"],
            "twin_compressor_gain": p["comp_gain"],
            "twin_aux_gain": p["aux_gain"],
            "twin_reference_kwh": ref["saved_kwh"] if trusted else None,
            "twin_reference_cost": ref["saved_cost"] if trusted else None,
            "twin_reference_pct": None if ref["pct"] is None or not trusted else round(ref["pct"] * 100, 1),
            "twin_reference_band_pct": round(ref["band"] * 100, 1),
            "twin_reference_heat_f": ref["heat_f"],
            "twin_reference_cool_f": ref["cool_f"],
            "twin_reference_days": ref["days"],
            "twin_reference_co2_g": ref.get("saved_co2_g") if trusted else None,
            "twin_effect_kwh": effect.get("kwh") if trusted else None,
            "twin_effect_cost": effect.get("cost") if trusted else None,
            "twin_effect_co2_g": effect.get("co2_g") if trusted else None,
            "twin_effect_band_pct": None if not effect else round(effect["band"] * 100, 1),
            "twin_effect_days": effect.get("days", 0),
            "twin_effect_arm": effect.get("key"),
            "twin_degree_kwh": deg["today_kwh"],
            "twin_degree_cost": deg["today_cost"],
            "twin_degree_co2_g": deg["up"]["today_co2_g"],
            "twin_degree_source": deg["source"],
            "twin_degree_month_kwh": deg["up"]["month_kwh"],
            "twin_degree_month_cost": deg["up"]["month_cost"],
            "twin_degree_month_share": deg["up"]["month_share"],
            "twin_degree_season": deg["season"],
            "twin_setback_kwh": deg["down"]["today_kwh"],
            "twin_setback_cost": deg["down"]["today_cost"],
            "twin_setback_co2_g": deg["down"]["today_co2_g"],
            "twin_lifetime": p.get("lifetime"),
        }
        self._twin_summary_cache = (now, data)
        return data

    def twin_payload(self) -> dict[str, Any]:
        """The panel's ``twin`` section."""
        return self._twin_payload_now()

    # -- recorder backfill -------------------------------------------------

    def _twin_job(self) -> asyncio.Lock:
        """Held by every job that changes the ledger after waiting on work done off the event loop.

        Each works on a copy and puts its results back. Run together, the last
        to finish undid the other: an import lost the replayed days.
        """
        return self.__dict__.setdefault("_twin_job_lock", asyncio.Lock())

    async def async_backfill_twin(self) -> None:
        """Replay recorder history into the ledger when it has under 2 days of its own."""
        async with self._twin_job():
            replayed = await self._async_backfill_twin()
        if replayed:
            # The replayed days hold the thermostat's schedule, which the forecast
            # follows; the plan made before them had none.
            await self._rebuild_forecast("the history replay")

    async def _rebuild_forecast(self, after: str) -> None:
        """Plan again on what was just learned; the next plan can be hours away."""
        try:
            await self.async_force_reoptimize()
        except Exception:  # noqa: BLE001 - what was learned is kept either way
            _LOGGER.warning("Forecast rebuild after %s failed", after, exc_info=True)

    async def _async_backfill_twin(self) -> int:
        """Returns how many recorder days were replayed."""
        # Imported days do not count: they come without the inputs the
        # thermostat's schedule and the strip check are read from.
        own = sum(r.get("source") != "import" for r in self.twin_ledger.records.values())
        if own >= TWIN_BACKFILL_IF_FEWER_DAYS:
            await self._async_backfill_twin_watts()
            return 0
        series = await self._async_recorder_series(days=TWIN_BACKFILL_DAYS)
        if series is None:
            return 0
        self._twin_set_location()
        snapshot = self.twin_ledger.to_dict()
        live_ledger = self.twin_ledger
        tz = self.twin_ledger.tz
        base_model = self._get_active_model()
        kwargs = self._twin_close_kwargs()

        def _run() -> TwinLedger:
            # With the version: without it the fit is taken for one of an old format and dropped.
            tmp = TwinLedger.from_dict({"version": snapshot["version"], "fit": snapshot["fit"]}, tz)
            tmp.adopt_era(live_ledger)
            finished = replay_twin_history(tmp, series)
            tmp.fit.add_days([d for d, _ in finished])
            for day, next_top in finished:
                tmp.close_day(day, base_model=base_model, next_top=next_top, **kwargs)
            return tmp

        tmp = await self.hass.async_add_executor_job(_run)
        replayed = len(tmp.records)
        self._merge_twin_ledger(tmp, take_open=True)
        # The replay read the power sensor, so these days are already metered
        self.twin_ledger.metered_backfilled = series.get("power") is not None
        _LOGGER.info("Twin ledger backfilled with %d recorder days", replayed)
        # The same days give the power fit a head start.
        if hasattr(self, "_seed_power_hours_from_twin"):
            self._seed_power_hours_from_twin()
        return replayed

    async def async_resimulate_twin_reference(self) -> None:
        """Section 4.4: rerun stored days' reference arm after the reference changes.

        Also simulates stored days that were closed before the fit was ready.

        Options take effect on reload, which runs this. Days whose inputs have
        been pruned (and imported days, which never keep inputs) are flagged
        stale_reference so the savings window skips them.
        """
        async with self._twin_job():
            await self._async_resimulate_twin_reference()

    async def _async_resimulate_twin_reference(self) -> None:
        ledger = self.twin_ledger
        ledger.thermostat = self._twin_thermostat()
        ref = [*self._twin_reference()]
        if not ledger.pending_dates() and not any(
            r.get("ref") != ref or r.get("stale_reference") for r in ledger.records.values()
        ):
            return
        self._twin_set_location()
        snapshot = ledger.to_dict()
        tz = ledger.tz
        base_model = self._get_active_model()
        aux_threshold = self._twin_close_kwargs().get("aux_threshold")

        def _run() -> tuple[TwinLedger, list[str], int]:
            tmp = TwinLedger.from_dict(snapshot, tz)
            # Days closed before the fit was ready (for example before a
            # history import) can be simulated now that it is
            done = tmp.simulate_pending(base_model, ref[0], ref[1], aux_threshold)
            return tmp, done, tmp.resimulate_reference(base_model, ref[0], ref[1])

        tmp, done, n = await self.hass.async_add_executor_job(_run)
        for d in done:
            if d in ledger.records:
                ledger.records[d] = tmp.records[d]
        if done:
            _LOGGER.info("Twin simulated %d stored days that were closed before the fit was ready", len(done))
        stale = 0
        for d, rec in tmp.records.items():
            live = ledger.records.get(d)
            if live is None or d in done:
                continue
            if rec.get("stale_reference"):
                live["stale_reference"] = True
                stale += 1
            elif rec.get("ref") == ref:
                if "reference" in rec.get("arms", {}):
                    live.setdefault("arms", {})["reference"] = rec["arms"]["reference"]
                live["ref"] = rec["ref"]
                live.pop("stale_reference", None)
        ledger._today_cache = None
        self._twin_summary_cache = None
        if n:
            _LOGGER.info("Twin reference re-simulated for %d days at %s/%s F (%d left stale)", n, ref[0], ref[1], stale)

    async def _async_backfill_twin_watts(self) -> None:
        """Once, give stored days the metered watts the recorder kept.

        Days backfilled before the replay read the power sensor were closed
        with rated watts. Replays the recorder's power and runtime into a
        scratch ledger and copies each day's metered sums across.
        """
        ledger = self.twin_ledger
        if ledger.metered_backfilled or not getattr(self, "_power_entity_id", None):
            return
        series = await self._async_recorder_series(days=TWIN_BACKFILL_DAYS)
        if series is None or series.get("power") is None:
            return
        tz = ledger.tz

        def _run() -> dict[str, dict[str, float]]:
            tmp = TwinLedger(tz)
            replay_twin_history(tmp, series)
            return dict(tmp._pending_watts)

        sums = await self.hass.async_add_executor_job(_run)
        filled = ledger.fill_metered(sums, base_model=self._get_active_model(), **self._twin_close_kwargs())
        ledger.metered_backfilled = True
        self._twin_summary_cache = None
        _LOGGER.info("Twin metered watts filled for %d stored days", filled)

    def _merge_twin_ledger(self, tmp: TwinLedger, take_open: bool = False) -> None:
        """Adopt a ledger built in an executor job, keeping what the live one
        gained meanwhile (a day closed while the job ran)."""
        live = self.twin_ledger
        # The working copy may have been built without the checkpoint state.
        if tmp.era_checkpoint != live.era_checkpoint:
            # A checkpoint was made or removed while the job ran: its fit and
            # its runs for the days since belong to the other house.
            tmp.fit = live.fit
            since = live.era_checkpoint or tmp.era_checkpoint or ""
            for d in [d for d in tmp.records if d >= since and d in live.records]:
                tmp.records[d] = live.records[d]
        tmp.adopt_era(live)
        for d, rec in live.records.items():
            tmp.records.setdefault(d, rec)
        for d, inp in live.inputs.items():
            tmp.inputs.setdefault(d, inp)
        for d in sorted(live.fit.dates):
            if d not in tmp.fit.dates and d in live.inputs and tmp.in_era(d):
                tmp.fit.add_day(live.inputs[d])
        if not take_open or tmp._open is None:
            tmp._open = live._open
            tmp._last_sample = live._last_sample
            tmp._heat_run_min = live._heat_run_min
            tmp._stage = copy.copy(live._stage)  # its own, so the job cannot move the live count
            tmp.air, tmp._blowing = live.air, live._blowing
        tmp.starts = live.starts  # only the live cycle settles these
        self._next_start_from = None  # what the job learned may move the next one
        tmp.metered_backfilled = tmp.metered_backfilled or live.metered_backfilled
        tmp.prune()
        tmp.share_recent()
        self.twin_ledger = tmp
        self._twin_summary_cache = None

    # -- history import (section 7) ----------------------------------------

    async def async_import_thermostat_history(self, path: str) -> dict[str, int]:
        """Parse a Beestat export and merge it. Returns counts."""
        async with self._twin_job():
            return await self._async_import_thermostat_history(path)

    async def _async_import_thermostat_history(self, path: str) -> dict[str, int]:
        self._twin_set_location()
        self.twin_ledger.thermostat = self._twin_thermostat()
        tz = self.twin_ledger.tz
        base_model = self._get_active_model()
        kwargs = self._twin_close_kwargs()
        kwargs.pop("ref_heat", None)
        kwargs.pop("ref_cool", None)
        ref_heat, ref_cool = self._twin_reference()
        snapshot = self.twin_ledger.to_dict()

        def _run() -> tuple[dict[str, int], list, TwinLedger]:
            with open(path, newline="", encoding="utf-8") as fh:
                days = parse_beestat_csv(fh, tz)
            tmp = TwinLedger.from_dict(snapshot, tz)
            counts = tmp.add_imported(days, base_model=base_model, ref_heat=ref_heat, ref_cool=ref_cool, **kwargs)
            return counts, days, tmp

        counts, days, tmp = await self.hass.async_add_executor_job(_run)
        self._merge_twin_ledger(tmp)
        # The imported days may have readied the fit for stored days that
        # were closed without a twin run.
        try:
            await self._async_resimulate_twin_reference()
        except Exception:  # noqa: BLE001 - the import itself has succeeded
            _LOGGER.warning("Twin catch-up after import failed", exc_info=True)
        try:
            counts["archive_days"] = self.dashboard_archive.merge_days(days)
        except (AttributeError, TypeError, ValueError):
            _LOGGER.warning("Dashboard archive merge failed", exc_info=True)
            counts["archive_days"] = 0
        # Every day of the export, whatever temperature signal it carries: the
        # power fit only needs runtime, and the thermostat's own strip minutes.
        try:
            counts["power_hours"] = self.merge_power_history(days, trusted=True)
        except (AttributeError, TypeError, ValueError):
            _LOGGER.warning("Power history merge failed", exc_info=True)
            counts["power_hours"] = 0
        self._twin_summary_cache = None
        # What the import taught about the thermostat (how early it starts, where it
        # cuts in) changes the forecast, which otherwise waits hours for the next plan.
        await self._rebuild_forecast("the import")
        return counts
