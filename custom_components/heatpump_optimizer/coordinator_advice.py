"""Advice for the owner: what to change, what is coming, and which rate plan.

Coordinator mixin, kept out of coordinator.py for size. Four things:

* **Ranked changes** (``advice_payload``): learning/advice.py over the twin.
* **Backup heat ahead** (``_update_outlooks``): engine/outlook.strip_outlook
  over the forecast run, with an event the evening before.
* **Cooler outside** (``_update_outlooks``): engine/outlook.window_outlook,
  with an event when it comes on.
* **Rate plans** (``async_compare_rate_plan``): learning/rate_compare.py over
  the metered hours.

None of it changes the thermostat or anything learned.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.util import dt as dt_util

from .const import EVENT_COOLER_OUTSIDE, EVENT_STRIP_HEAT_EXPECTED
from .engine.outlook import cooler_outside_share, strip_outlook, window_outlook
from .engine.rates import RatePlan, plan_from_fields
from .engine.twin import hourly_kwh
from .learning import advice
from .learning.rate_compare import SCOPE_HOME, SCOPE_HVAC, compare, hvac_hours
from .learning.twin_ledger import _watts_of

_LOGGER = logging.getLogger(__name__)

# The strip warning goes out once per expected run, and not for one that is
# about to start: there is nothing left to do about it.
STRIP_WARN_MIN_LEAD = timedelta(minutes=30)
# Whole-home hours needed before the meter is the basis of a plan comparison.
RATE_MIN_METER_HOURS = 24 * 14


class RatePlanError(ValueError):
    """A rate plan comparison that cannot be made, with the reason."""


class AdviceMixin:
    """Advice plumbing for the coordinator."""

    def _init_advice(self) -> None:
        # The plan the owner asked to compare with, as RatePlan.to_dict(); stored.
        self._rate_compare_plan: dict | None = None
        self._rate_compare_days: int = 365
        # The current plan's fixed monthly charge, given with the comparison.
        self._rate_current_fixed: float = 0.0
        self._rate_compare_cache: tuple[Any, dict | None] | None = None
        self._strip_outlook: dict | None = None
        self._strip_warned_for: str | None = None
        self._window_outlook: dict = {"on": False, "reason": "no_reading", "gap_f": None, "hours": 0, "until": None}
        self._twin_whatifs: dict | None = None

    # -- ranked changes ----------------------------------------------------

    def advice_payload(self, twin: dict | None) -> dict | None:
        """The changes that would save most, from a twin payload."""
        try:
            return advice.build(twin)
        except (ValueError, TypeError, AttributeError, KeyError, ZeroDivisionError):
            _LOGGER.warning("Advice could not be built", exc_info=True)
            return None

    # -- backup heat ahead, cooler outside ---------------------------------

    def _update_outlooks(self, now: datetime, thermo_state: Any, outdoor_temp: float | None, forecast: Any) -> None:
        """Refresh both outlooks from this cycle's readings and fire their events."""
        # Each on its own: one that fails must not silence the other.
        for name, update in (
            ("Backup heat", lambda: self._update_strip_outlook(now)),
            ("Cooler outside", lambda: self._update_window_outlook(now, thermo_state, outdoor_temp, forecast)),
        ):
            try:
                update()
            except (ValueError, TypeError, AttributeError, KeyError, IndexError):
                _LOGGER.warning("%s outlook failed", name, exc_info=True)

    def _update_strip_outlook(self, now: datetime) -> None:
        schedule = getattr(getattr(self, "strategic", None), "schedule", None)
        simulation = getattr(schedule, "simulation", None) or []
        aux_kw = getattr(self, "_aux_heat_kw", None)
        fit = getattr(self, "power_fit", None)
        if fit is not None and fit.strip_watts:
            aux_kw = fit.strip_watts / 1000.0
        rate = None
        try:
            rate = self.sensor_hub.read_electricity_rate()
        except (AttributeError, TypeError, ValueError):
            pass
        outlook = strip_outlook(simulation, now, aux_kw=aux_kw, rate=rate)
        self._strip_outlook = outlook
        if outlook is None:
            return
        outlook["basis"] = getattr(self, "_forecast_basis", "plan")
        start = datetime.fromisoformat(outlook["start"])
        key = dt_util.as_local(start).strftime("%Y-%m-%dT%p")
        if key == self._strip_warned_for or start - now < STRIP_WARN_MIN_LEAD:
            return
        self._strip_warned_for = key
        self._fire_event(EVENT_STRIP_HEAT_EXPECTED, dict(outlook))

    def _update_window_outlook(
        self, now: datetime, thermo_state: Any, outdoor_temp: float | None, forecast: Any
    ) -> None:
        mode = getattr(thermo_state, "hvac_mode", None)
        cooling_mode = mode in ("cool", "heat_cool", "auto")
        setpoint = getattr(thermo_state, "target_temp_high", None)
        if setpoint is None and mode == "cool":
            setpoint = getattr(thermo_state, "target_temp", None)
        humidity = None
        reader = getattr(self, "_twin_outdoor_humidity", None)
        if reader is not None:
            try:
                humidity = reader()
            except (AttributeError, TypeError, ValueError):
                humidity = None
        was_on = bool(self._window_outlook.get("on"))
        outlook = window_outlook(
            indoor=getattr(thermo_state, "indoor_temp", None),
            outdoor=outdoor_temp,
            cool_setpoint=setpoint,
            cooling_mode=cooling_mode,
            humidity=humidity,
            forecast=forecast or (),
            now=now,
            was_on=was_on,
        )
        self._window_outlook = outlook
        if outlook["on"] != was_on:
            self._fire_event(
                EVENT_COOLER_OUTSIDE,
                {"on": outlook["on"], **{k: outlook.get(k) for k in ("gap_f", "hours", "until", "dew_point_f")}},
            )

    def outlook_data(self) -> dict[str, Any]:
        """Both outlooks, for the entities and the panel."""
        return {
            "strip_outlook": self._strip_outlook,
            "window_outlook": self._window_outlook,
        }

    def cooler_outside_payload(self) -> dict | None:
        """How much recent cooling ran while it was cooler outside than in."""
        archive = getattr(self, "dashboard_archive", None)
        try:
            return cooler_outside_share(getattr(archive, "_hours", None) or [])
        except (ValueError, TypeError, IndexError):
            return None

    # -- rate plans --------------------------------------------------------

    def _rate_hours(self) -> tuple[str, dict[int, float], dict[int, float] | None] | None:
        """``(scope, hourly kWh, the heat pump's part)`` the comparison prices.

        The whole-home meter when it has enough hours; otherwise the heat
        pump's own energy from the twin's days.
        """
        store = getattr(self, "power_hours", None)
        fit = getattr(self, "power_fit", None)
        rated = float(getattr(self, "_power_default_watts", 3500.0) or 3500.0)
        aux_kw = getattr(self, "_aux_heat_kw", None)
        if store is not None and len(store.meter) >= RATE_MIN_METER_HOURS:
            hvac = hvac_hours(store, fit, rated, aux_kw * 1000.0 if aux_kw else None)
            return SCOPE_HOME, dict(store.meter), hvac
        ledger = getattr(self, "twin_ledger", None)
        if ledger is None:
            return None
        hours: dict[int, float] = {}
        for day, inputs in ledger.inputs.items():
            rec = ledger.records.get(day)
            if rec is None:
                continue
            start = int(inputs.start.timestamp())
            for h, kwh in enumerate(hourly_kwh(inputs.heat_min, inputs.cool_min, inputs.aux_min, _watts_of(rec))):
                hours[start + h * 3600] = kwh
        return (SCOPE_HVAC, hours, None) if hours else None

    def _current_rate_plan(self) -> RatePlan | None:
        plan = getattr(self, "_rate_plan", None)
        if plan is None:
            return None
        return RatePlan(base=plan.base, windows=plan.windows, fixed_monthly=self._rate_current_fixed, name="current")

    def compare_rate_plan(self, other: RatePlan, days: int = 365, now: datetime | None = None) -> dict | None:
        """Price the recorded hours under the configured plan and ``other``."""
        current = self._current_rate_plan()
        source = self._rate_hours()
        if current is None or source is None:
            return None
        scope, hours, hvac = source
        tz = getattr(getattr(self, "twin_ledger", None), "tz", None) or UTC
        return compare(hours, tz, current, other, hvac=hvac, scope=scope, days=days, now=now)

    async def async_compare_rate_plan(self, fields: dict[str, Any]) -> dict[str, Any]:
        """Compare with a plan given as the service's fields; keep it for the panel."""
        if self._current_rate_plan() is None:
            raise RatePlanError("set a flat electricity rate first (Configure, Data sources, Meter, price and carbon)")
        other = plan_from_fields(
            fields.get("base_rate"),
            peak_rate=fields.get("peak_rate"),
            peak_start=fields.get("peak_start"),
            peak_end=fields.get("peak_end"),
            peak_days=fields.get("peak_days"),
            offpeak_rate=fields.get("offpeak_rate"),
            offpeak_start=fields.get("offpeak_start"),
            offpeak_end=fields.get("offpeak_end"),
            fixed_monthly=fields.get("fixed_monthly"),
            name=str(fields.get("name") or "Other plan"),
        )
        if other is None:
            raise RatePlanError("the plan needs a base rate above zero")
        previous_fixed = self._rate_current_fixed
        current_fixed = fields.get("current_fixed_monthly")
        if current_fixed is not None:
            self._rate_current_fixed = max(0.0, float(current_fixed))
        days = int(fields.get("days") or 365)
        result = self.compare_rate_plan(other, days=days)
        if result is None:
            self._rate_current_fixed = previous_fixed
            raise RatePlanError("not enough hourly energy on record yet (two weeks are needed)")
        self._rate_compare_plan = other.to_dict()
        self._rate_compare_days = days
        self._rate_compare_cache = None
        await self._store_rate_compare()
        return result

    async def async_clear_rate_plan(self) -> dict[str, Any]:
        """Forget the plan being compared; the card leaves the panel."""
        had = self._rate_compare_plan is not None
        self._rate_compare_plan = None
        self._rate_compare_cache = None
        await self._store_rate_compare()
        return {"cleared": had}

    async def _store_rate_compare(self) -> None:
        persist = getattr(self, "_persist_state", None)
        if persist is None:
            return
        try:
            await persist()
        except Exception:  # noqa: BLE001 - the comparison itself is already made
            _LOGGER.warning("Could not store the rate plan to compare", exc_info=True)

    def rate_compare_state(self) -> dict | None:
        """What is stored: the plan to compare with, not the result."""
        if self._rate_compare_plan is None:
            return None
        return {
            "plan": self._rate_compare_plan,
            "days": self._rate_compare_days,
            "current_fixed_monthly": self._rate_current_fixed,
        }

    def restore_rate_compare(self, data: dict | None) -> None:
        if not isinstance(data, dict) or RatePlan.from_dict(data.get("plan")) is None:
            return
        self._rate_compare_plan = dict(data["plan"])
        self._rate_compare_days = int(data.get("days") or 365)
        self._rate_current_fixed = max(0.0, float(data.get("current_fixed_monthly") or 0.0))
        self._rate_compare_cache = None

    def rate_compare_payload(self) -> dict | None:
        """The stored comparison, recomputed when new hours have arrived."""
        other = RatePlan.from_dict(self._rate_compare_plan)
        if other is None:
            return None
        store = getattr(self, "power_hours", None)
        ledger = getattr(self, "twin_ledger", None)
        current = self._current_rate_plan()
        signature = (
            len(getattr(store, "meter", None) or ()),
            max(getattr(store, "meter", None) or (0,)),
            len(getattr(ledger, "inputs", None) or ()),
            repr(current),
            repr(other),
        )
        if self._rate_compare_cache is not None and self._rate_compare_cache[0] == signature:
            return self._rate_compare_cache[1]
        try:
            result = self.compare_rate_plan(other, days=self._rate_compare_days)
        except (ValueError, TypeError, AttributeError, KeyError, ZeroDivisionError):
            _LOGGER.warning("Rate plan comparison failed", exc_info=True)
            result = None
        self._rate_compare_cache = (signature, result)
        return result
