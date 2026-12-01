"""Learning the heat pump's power draw from a whole-home meter (coordinator side).

The fit itself is learning/power_fit.py and the hourly record it works on is
learning/power_store.py; both are pure. This module is the Home Assistant
side: one runtime sample per cycle, an hourly look at the meter's long-term
statistic, a refit when either has something new, and handing the result to
everything that turns runtime into energy.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from homeassistant.helpers.storage import Store

from .const import DEFAULT_UPDATE_INTERVAL_MINUTES, DOMAIN
from .learning.power_fit import PowerFit, fit_power, infer_strip_hours
from .learning.power_store import HOUR, PowerHourStore

_LOGGER = logging.getLogger(__name__)

POWER_STORE_KEY = f"{DOMAIN}_power_hours"
POWER_STORE_VERSION = 1
# The meter is looked at this often. It costs one small statistics query.
METER_CHECK_SECONDS = 3600.0


class PowerFitMixin:
    """Coordinator methods for the whole-home meter power fit.

    Concrete class is expected to provide: hass, sensor_hub, twin_ledger,
    appliance_manager, _whole_home_stat_id, _twin_close_kwargs,
    _get_active_model, _twin_summary_cache.
    """

    def _init_power_fit(self) -> None:
        self.power_hours = PowerHourStore(self.hass.config.time_zone or "UTC")
        self.power_fit: PowerFit | None = None
        self._power_store: Any = None  # created on first use
        self._power_meter_checked_at = 0.0
        self._power_meter_error: str | None = None
        # local date -> strip hours estimated from the meter, for hours no signal covered
        self.strip_estimates: dict[str, float] = {}

    def _power_storage(self) -> Any:
        if self._power_store is None:
            self._power_store = Store(self.hass, POWER_STORE_VERSION, POWER_STORE_KEY)
        return self._power_store

    async def _async_load_power_fit(self) -> None:
        """Restore the hourly record and the last fit, then re-price stored days."""
        try:
            stored = await self._power_storage().async_load()
        except Exception:  # noqa: BLE001 - a bad file must not stop setup
            _LOGGER.warning("Could not load the power fit store; starting fresh", exc_info=True)
            stored = None
        if stored:
            self.power_hours = PowerHourStore.from_dict(stored.get("hours"), self.hass.config.time_zone or "UTC")
            self._install_power_fit(PowerFit.from_dict(stored.get("fit")), reprice=False)
            estimates = stored.get("strip_estimates")
            if isinstance(estimates, dict):
                self.strip_estimates = {str(k): float(v) for k, v in estimates.items() if isinstance(v, (int, float))}
        self._reprice_stored_days()

    def _reprice_stored_days(self) -> None:
        """Bring stored days' watt constants in line with the options as they are now.

        Setup runs on every start and after every options change, so a
        removed power sensor or a corrected strip size reaches history at
        once, without waiting for the next power fit.
        """
        try:
            changed = self.twin_ledger.reprice(base_model=self._get_active_model(), **self._twin_close_kwargs())
        except Exception:  # noqa: BLE001 - history keeps its old figures; setup must go on
            _LOGGER.warning("Re-pricing stored days failed", exc_info=True)
            return
        if changed:
            self._twin_summary_cache = None
            _LOGGER.info("Re-priced %d stored days with the current power settings", changed)

    async def _async_save_power_fit(self) -> None:
        await self._power_storage().async_save(
            {
                "hours": self.power_hours.to_dict(),
                "fit": self.power_fit.to_dict() if self.power_fit is not None else None,
                "strip_estimates": self.strip_estimates,
            }
        )

    # -- per cycle -----------------------------------------------------

    def _record_power_cycle(
        self, now: datetime, thermo_state: Any, aux_heat_active: bool, outdoor_temp: float | None
    ) -> None:
        """One cycle of runtime, outdoor temperature and side loads into the hourly record."""
        if not self._whole_home_stat_id:
            return
        side: list[str] = []
        manager = getattr(self, "appliance_manager", None)
        if manager is not None:
            side = [state.config.id for state in manager.get_active_appliances()]
        available = thermo_state is not None and getattr(thermo_state, "available", False)
        # Strips can only hide where there are strips and nothing is watching for them.
        has_strips = getattr(self, "_aux_heat_type", "unknown") in ("electric_strip", "unknown")
        strip_known = not has_strips or getattr(self, "_aux_signal_source", "none") != "none"
        self.power_hours.record_cycle(
            now,
            DEFAULT_UPDATE_INTERVAL_MINUTES if available else 0.0,
            getattr(thermo_state, "hvac_action", None) if available else None,
            bool(aux_heat_active),
            outdoor_temp,
            side,
            strip_known,
        )

    async def _async_refresh_power_fit(self, now: datetime) -> None:
        """Hourly: read the meter's trailing days, refit if anything is new."""
        if not self._whole_home_stat_id:
            return
        if now.timestamp() - self._power_meter_checked_at < METER_CHECK_SECONDS:
            return
        self._power_meter_checked_at = now.timestamp()

        read_from = self.power_hours.meter_read_from(now)
        readings = await self._async_read_meter(read_from, now)
        if readings is not None:
            self.power_hours.update_meter(readings, read_from)

        if self.power_hours.dirty:
            rows = self.power_hours.rows()
            self.power_hours.mark_fitted()
            fit = await self.hass.async_add_executor_job(fit_power, rows) if rows else None
            if fit is not None:
                self._install_power_fit(fit, reprice=True)
            if self.power_fit is not None and any(r.aux_h is None for r in rows):
                self.strip_estimates = await self.hass.async_add_executor_job(self._estimate_strips, rows)
                _LOGGER.info(
                    "Power fit over %d days: heat %s W, cool %s W, strips %s kW (R2 %s)",
                    fit.days,
                    _rounded(fit.watts("heat", None)),
                    _rounded(fit.watts("cool", None)),
                    None if fit.strip_kw is None else round(fit.strip_kw, 1),
                    None if fit.r2 is None else round(fit.r2, 2),
                )
        await self._async_save_power_fit()

    async def _async_read_meter(self, read_from: int, now: datetime) -> dict[int, float] | None:
        """Hourly kWh from the statistic since ``read_from``; None when it cannot be read."""
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import statistics_during_period
        except ImportError:
            self._power_meter_error = "recorder_unavailable"
            return None
        stat_id = self._whole_home_stat_id
        try:
            stats = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period,
                self.hass,
                datetime.fromtimestamp(read_from, UTC),
                now,
                {stat_id},
                "hour",
                {"energy": "kWh"},
                {"change"},
            )
        except Exception:  # noqa: BLE001 - the recorder's errors are its own; the fit just waits
            _LOGGER.warning("Could not read whole-home energy statistic %s", stat_id, exc_info=True)
            self._power_meter_error = "read_failed"
            return None
        rows = (stats or {}).get(stat_id)
        if not rows:
            self._power_meter_error = "no_data"
            return {}
        self._power_meter_error = None
        readings: dict[int, float] = {}
        for row in rows:
            start, change = row.get("start"), row.get("change")
            if start is None or change is None:
                continue
            ts = start.timestamp() if isinstance(start, datetime) else float(start)
            if ts > 1e11:  # milliseconds
                ts /= 1000.0
            readings[int(ts // HOUR) * HOUR] = float(change)
        return readings

    def _estimate_strips(self, rows: list) -> dict[str, float]:
        """Strip hours per day, estimated from the meter for hours no signal covered."""
        fit = self.power_fit
        configured = getattr(self, "_aux_heat_kw", None)
        by_ts = infer_strip_hours(rows, fit, fit.strip_kw or configured)
        day_of = {r.ts: r.day for r in rows}
        days: dict[str, float] = {}
        for ts, hours in by_ts.items():
            days[day_of[ts]] = days.get(day_of[ts], 0.0) + hours
        return {day: round(hours, 2) for day, hours in sorted(days.items())}

    # -- using the fit -------------------------------------------------

    def _install_power_fit(self, fit: PowerFit | None, *, reprice: bool) -> None:
        """Hand a fit to the live power estimate and the twin ledger."""
        if fit is None:
            return
        self.power_fit = fit
        hub = getattr(self, "sensor_hub", None)
        if hub is not None:
            hub.set_power_fit(fit)
        if reprice:
            self._reprice_stored_days()

    def _apply_power_fit(self, model: Any) -> Any:
        """Give a performance model the fitted draw, so plans are costed with it."""
        fit = getattr(self, "power_fit", None)
        if fit is None or model is None or not hasattr(model, "set_power_table"):
            return model
        for mode in ("heat", "cool"):
            table = fit.table(mode)
            if table:
                model.set_power_table(mode, table)
        if fit.strip_watts is not None:
            model.aux_power_watts = fit.strip_watts
        return model

    def _apply_strip_rule(self, model: Any) -> Any:
        """Give a performance model the learned rule for when strips come on.

        The twin learns it from real strip starts: how long the compressor
        had run, and how warm it can be outside and still happen. Without it
        the planner only expects strips near the balance point, and misses
        the ones a long morning recovery brings in on a merely cold day.
        """
        if model is None or getattr(self, "_aux_heat_type", "unknown") not in ("electric_strip", "unknown"):
            return model
        twin_fit = getattr(getattr(self, "twin_ledger", None), "fit", None)
        rule = twin_fit.aux_rule() if twin_fit is not None and hasattr(twin_fit, "aux_rule") else None
        if isinstance(rule, dict) and rule.get("runtime_min") is not None and rule.get("lockout_f") is not None:
            model.aux_rule = rule
        return model

    def _power_fit_data(self, now: datetime | None = None) -> dict[str, Any]:
        """What the entities and the panel show about the fit."""
        fit = getattr(self, "power_fit", None)
        hours = getattr(self, "power_hours", None)
        lag = hours.meter_lag_hours(now) if hours is not None and now is not None else None
        return {
            "power_fit": fit.to_dict() if fit is not None else None,
            "power_fit_meter": getattr(self, "_whole_home_stat_id", None),
            "power_fit_meter_lag_hours": None if lag is None else round(lag, 1),
            "power_fit_meter_error": getattr(self, "_power_meter_error", None),
            "power_fit_hours_recorded": len(hours.hours) if hours is not None else 0,
            # Days with hours no strip signal covered, and the strip hours the meter suggests.
            "strip_hours_estimated": dict(list(getattr(self, "strip_estimates", {}).items())[-30:]),
        }


def _rounded(value: float | None) -> int | None:
    return None if value is None else round(value)
