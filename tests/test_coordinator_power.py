"""The coordinator side of the power fit, and what the fit changes downstream."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from custom_components.heatpump_optimizer.coordinator_power import PowerFitMixin
from custom_components.heatpump_optimizer.engine.performance_model import PerformanceModel
from custom_components.heatpump_optimizer.engine.twin import resolve_watts
from custom_components.heatpump_optimizer.learning.power_fit import BinValue, PowerFit
from custom_components.heatpump_optimizer.learning.twin_ledger import TwinLedger, fitted_watts
from custom_components.heatpump_optimizer.savings_tracker import SavingsTracker


def _fit(heat=(3600.0, 3500.0, 3400.0, 3300.0, 3300.0, 3300.0), cool=None, strip_kw=9.0):
    def bins(edges, values):
        bounds = [None, *edges, None]
        return [
            BinValue(
                bounds[i],
                bounds[i + 1],
                None if v is None else 10.0 * i + 10.0,
                0.0 if v is None else 50.0,
                None if v is None else v / 1000.0,
                0.1,
                None if v is None else "fitted",
            )
            for i, v in enumerate(values)
        ]

    return PowerFit(
        heat=bins((15.0, 25.0, 35.0, 45.0, 55.0), heat),
        cool=bins((75.0, 80.0, 85.0, 90.0), cool or (None,) * 5),
        strip_kw=strip_kw,
        strip_se=0.3,
        strip_hours=40.0,
        side={},
        hours=1000,
        days=60,
        r2=0.8,
        shifts={},
    )


# ── Watt resolution ──────────────────────────────────────────────────


class TestResolveWatts:
    def test_fit_beats_the_nameplate(self):
        w = resolve_watts(rated_heat=4500, rated_cool=3480, fitted_heat=3400.0, fitted_cool=2800.0)
        assert (w.heat, w.heat_source, w.cool, w.cool_source) == (3400.0, "fitted", 2800.0, "fitted")

    def test_a_real_power_sensor_beats_the_fit(self):
        w = resolve_watts(
            rated_heat=4500, rated_cool=3480, measured_heat_kwh=31.0, measured_heat_h=10.0, fitted_heat=3400.0
        )
        assert (w.heat, w.heat_source) == (3100.0, "measured")

    def test_fitted_strips_beat_the_configured_guess(self):
        w = resolve_watts(rated_heat=4500, rated_cool=3480, aux_kw_configured=12.5, fitted_aux=9000.0)
        assert (w.aux, w.aux_source) == (9000.0, "fitted")
        w = resolve_watts(rated_heat=4500, rated_cool=3480, aux_kw_configured=12.5)
        assert (w.aux, w.aux_source) == (12500.0, "configured")

    def test_day_is_weighted_by_when_it_ran(self):
        fit = _fit()
        inputs = SimpleNamespace(
            heat_min=[60.0, 0.0, 30.0], cool_min=[0.0] * 3, outdoor=[10.0, 50.0, 40.0], outdoor_mean=33.0
        )
        heat, cool, strip = fitted_watts(fit, inputs)
        assert heat == pytest.approx((60 * 3600 + 30 * 3300) / 90)
        assert cool is None and strip == 9000.0
        assert fitted_watts(None, inputs) == (None, None, None)

    def test_day_without_runtime_takes_the_draw_at_its_mean(self):
        inputs = SimpleNamespace(heat_min=[0.0] * 3, cool_min=[0.0] * 3, outdoor=[20.0] * 3, outdoor_mean=20.0)
        assert fitted_watts(_fit(), inputs)[0] == 3500.0

    def test_fit_round_trip(self):
        fit = _fit(cool=(2700.0, 2850.0, 3070.0, 3600.0, 4300.0))
        again = PowerFit.from_dict(fit.to_dict())
        assert again.to_dict() == fit.to_dict()
        assert again.watts("cool", 93.0) == 4300.0
        assert PowerFit.from_dict(None) is None and PowerFit.from_dict({"heat": [], "cool": []}) is None


# ── Re-pricing stored days ───────────────────────────────────────────


def _rec(heat_h=10.0, aux_h=1.0, out=30.0, metered=None):
    return {
        "actual": {"heat_h": heat_h, "cool_h": 0.0, "aux_h": aux_h, "out": out},
        "arms": {},
        "watts": {
            "heat": 4500.0,
            "cool": 3480.0,
            "aux": 12500.0,
            "heat_source": "measured",
            "cool_source": "rated",
            "aux_source": "configured",
        },
        "metered": metered or {},
    }


class TestReprice:
    def _ledger(self):
        ledger = TwinLedger("UTC")
        # Twelve days "measured" at 4500 W by a template pretending to be a power sensor.
        for d in range(1, 13):
            ledger.records[f"2026-01-{d:02d}"] = _rec(metered={"heat_wh": 45000.0, "heat_h": 10.0})
        return ledger

    def test_stored_sensor_sums_still_win_while_the_sensor_is_configured(self):
        ledger = self._ledger()
        ledger.reprice(rated_heat=4025, rated_cool=3500, aux_kw=9.0, power_fit=_fit(), use_metered=True)
        w = ledger.records["2026-01-12"]["watts"]
        assert (w["heat"], w["heat_source"]) == (4500.0, "measured")
        assert (w["aux"], w["aux_source"]) == (9000.0, "fitted")

    def test_without_a_sensor_the_fit_takes_over_history(self):
        ledger = self._ledger()
        changed = ledger.reprice(rated_heat=4025, rated_cool=3500, aux_kw=9.0, power_fit=_fit(), use_metered=False)
        assert changed == 12
        w = ledger.records["2026-01-03"]["watts"]
        assert (w["heat"], w["heat_source"]) == (3400.0, "fitted")  # 30 F day
        # Energy is runtime times these, so the day is re-priced: 10 h + 1 strip hour.
        from custom_components.heatpump_optimizer.learning.twin_ledger import actual_e

        assert actual_e(ledger.records["2026-01-03"]) == pytest.approx(10 * 3.4 + 9.0)

    def test_no_fit_and_no_sensor_is_the_nameplate(self):
        ledger = self._ledger()
        ledger.reprice(rated_heat=4025, rated_cool=3500, aux_kw=9.0, use_metered=False)
        w = ledger.records["2026-01-03"]["watts"]
        assert (w["heat"], w["heat_source"], w["aux_source"]) == (4025.0, "rated", "configured")

    def test_unchanged_days_are_not_counted(self):
        ledger = self._ledger()
        kwargs = dict(rated_heat=4025, rated_cool=3500, aux_kw=9.0, power_fit=_fit(), use_metered=False)
        ledger.reprice(**kwargs)
        assert ledger.reprice(**kwargs) == 0


# ── Strip heat in the lifetime meter ─────────────────────────────────


class TestStripTotal:
    def test_total_splits_into_compressor_and_strips(self):
        tracker = SavingsTracker()
        now = datetime(2026, 1, 12, 7, 0)
        tracker.record_interval(now, 60.0, 3400.0)
        tracker.record_interval(now, 60.0, 12400.0, aux_heat_active=True, hp_baseline_watts=3400.0)
        assert tracker.total_kwh == pytest.approx(15.8)
        assert tracker.total_aux_kwh == pytest.approx(9.0)
        assert tracker.total_compressor_kwh == pytest.approx(6.8)
        again = SavingsTracker.from_dict(tracker.to_dict())
        assert again.total_aux_kwh == pytest.approx(9.0)

    def test_older_state_has_no_strip_total(self):
        assert SavingsTracker.from_dict({"total_kwh": 100.0}).total_compressor_kwh == 100.0


# ── The mixin ────────────────────────────────────────────────────────


class _Coordinator(PowerFitMixin):
    def __init__(self, stat_id="dominion:meter"):
        self.hass = MagicMock()
        self.hass.config.time_zone = "UTC"

        async def _executor(fn, *args):
            return fn(*args)

        self.hass.async_add_executor_job = _executor
        self._whole_home_stat_id = stat_id
        self._aux_heat_type = "electric_strip"
        self._aux_signal_source = "duct"  # something is watching for strips
        self.sensor_hub = MagicMock()
        self.twin_ledger = MagicMock()
        self.twin_ledger.reprice.return_value = 3
        self._twin_summary_cache = "stale"
        self.appliance_manager = SimpleNamespace(
            get_active_appliances=lambda: [SimpleNamespace(config=SimpleNamespace(id="mini_split"))]
        )
        self.meter: dict[int, float] | None = {}
        self.reads: list[int] = []
        self._init_power_fit()
        self.saved = None

        async def _save(data):
            self.saved = data

        async def _load():
            return self.saved

        self._power_store = SimpleNamespace(async_save=_save, async_load=_load)

    def _twin_close_kwargs(self):
        return {"rated_heat": 4025.0}

    def _get_active_model(self):
        return None

    async def _async_read_meter(self, read_from, now):
        self.reads.append(read_from)
        return None if self.meter is None else {ts: v for ts, v in self.meter.items() if ts >= read_from}


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _house(c, days=30):
    """Feed ``days`` of cycles and the matching meter into the coordinator."""
    import random

    rng = random.Random(4)
    start = datetime(2026, 1, 5, tzinfo=UTC)
    thermo = SimpleNamespace(available=True, hvac_action="idle")
    for d in range(days):
        base = rng.uniform(0.8, 1.5)
        for h in range(24):
            t = start + timedelta(days=d, hours=h)
            heating = rng.random() < 0.5
            strips = heating and h in (6, 7) and d % 2 == 0
            thermo.hvac_action = "heating" if heating else "idle"
            for i in range(12):
                c._record_power_cycle(t + timedelta(minutes=5 * i + 4), thermo, strips, 30.0)
            mini = 1.2  # the side load is on all the time here, so it gets no term
            c.meter[int(t.timestamp())] = (
                base + mini + (3.4 if heating else 0.0) + (9.0 if strips else 0.0) + rng.gauss(0, 0.2)
            )
    return start + timedelta(days=days)


class TestMixin:
    def test_nothing_happens_without_a_meter(self):
        c = _Coordinator(stat_id=None)
        c._record_power_cycle(
            datetime(2026, 1, 5, tzinfo=UTC), SimpleNamespace(available=True, hvac_action="heating"), False, 30.0
        )
        _run(c._async_refresh_power_fit(datetime(2026, 1, 5, tzinfo=UTC)))
        assert c.power_hours.hours == {} and c.reads == [] and c.saved is None

    def test_learns_and_hands_the_fit_on(self):
        c = _Coordinator()
        end = _house(c)
        _run(c._async_refresh_power_fit(end))
        # First read: only days old enough to be final are used; the newest have not been seen twice.
        assert c.power_fit.days < 30
        c.twin_ledger.reprice.reset_mock()
        _run(c._async_refresh_power_fit(end + timedelta(hours=1)))
        fit = c.power_fit
        assert fit.days == 30
        assert fit.watts("heat", 30.0) == pytest.approx(3400.0, abs=250.0)
        assert fit.strip_kw == pytest.approx(9.0, abs=0.6)
        c.sensor_hub.set_power_fit.assert_called_with(fit)
        c.twin_ledger.reprice.assert_called_once()
        assert c.twin_ledger.reprice.call_args.kwargs["rated_heat"] == 4025.0
        assert c._twin_summary_cache is None
        assert c.saved["fit"]["strip_kw"] == pytest.approx(fit.strip_kw, abs=0.001)

    def test_meter_is_looked_at_once_an_hour(self):
        c = _Coordinator()
        now = datetime(2026, 1, 5, 12, tzinfo=UTC)
        _run(c._async_refresh_power_fit(now))
        _run(c._async_refresh_power_fit(now + timedelta(minutes=5)))
        _run(c._async_refresh_power_fit(now + timedelta(minutes=61)))
        assert len(c.reads) == 2

    def test_unreadable_meter_keeps_the_old_fit(self):
        c = _Coordinator()
        end = _house(c)
        _run(c._async_refresh_power_fit(end))
        _run(c._async_refresh_power_fit(end + timedelta(hours=1)))
        fit = c.power_fit
        c.meter = None
        _run(c._async_refresh_power_fit(end + timedelta(hours=2)))
        assert c.power_fit is fit

    def test_restart_restores_fit_and_hours(self):
        c = _Coordinator()
        end = _house(c)
        _run(c._async_refresh_power_fit(end))
        _run(c._async_refresh_power_fit(end + timedelta(hours=1)))
        fresh = _Coordinator()
        fresh.saved = c.saved
        _run(fresh._async_load_power_fit())
        assert fresh.power_fit.to_dict() == c.power_fit.to_dict()
        assert len(fresh.power_hours.hours) == len(c.power_hours.hours)
        fresh.sensor_hub.set_power_fit.assert_called_once()
        # Setup always re-prices once, so a changed option reaches history without waiting for a fit.
        fresh.twin_ledger.reprice.assert_called_once()

    def test_thermostat_unavailable_is_not_runtime(self):
        c = _Coordinator()
        t = datetime(2026, 1, 5, tzinfo=UTC)
        c._record_power_cycle(t, SimpleNamespace(available=False, hvac_action="heating"), False, 30.0)
        assert c.power_hours.hours[int(t.timestamp())][:3] == [0.0, 0.0, 0.0]
        assert c.power_hours.hours[int(t.timestamp())][5] == 0.0  # and the hour is not covered

    def test_plans_are_costed_with_the_fit(self):
        c = _Coordinator()
        model = PerformanceModel.from_defaults() if hasattr(PerformanceModel, "from_defaults") else None
        if model is None:
            pytest.skip("no default model constructor")
        flat = model.hvac_power_watts("heat", 20.0)
        assert c._apply_power_fit(model) is model and model.hvac_power_watts("heat", 20.0) == flat
        c.power_fit = _fit()
        c._apply_power_fit(model)
        assert model.hvac_power_watts("heat", 10.0) == pytest.approx(3600.0)
        assert model.hvac_power_watts("heat", 40.0) == pytest.approx(3300.0)
        assert model.hvac_power_watts("heat", 10.0, aux_active=True) == pytest.approx(3600.0 + 9000.0)
        assert c._apply_power_fit(None) is None

    def test_setup_reprices_history_even_with_nothing_stored(self):
        """A cleared power sensor or a new strip size must not wait a week for the first fit."""
        c = _Coordinator()
        _run(c._async_load_power_fit())
        c.twin_ledger.reprice.assert_called_once()
        assert c._twin_summary_cache is None

    def test_a_failed_reprice_does_not_stop_setup(self):
        c = _Coordinator()
        c.twin_ledger.reprice.side_effect = RuntimeError("boom")
        _run(c._async_load_power_fit())
        assert c._twin_summary_cache == "stale"

    def test_planner_gets_the_learned_strip_rule(self):
        c = _Coordinator()
        c._aux_heat_type = "electric_strip"
        model = PerformanceModel.from_defaults()
        c.twin_ledger = SimpleNamespace(fit=SimpleNamespace(aux_rule=lambda: None))
        assert not hasattr(c._apply_strip_rule(model), "aux_rule")  # not learned yet
        rule = {"runtime_min": 35.0, "lockout_f": 38.0}
        c.twin_ledger = SimpleNamespace(fit=SimpleNamespace(aux_rule=lambda: rule))
        assert c._apply_strip_rule(model).aux_rule == rule

    def test_no_strip_rule_for_a_gas_furnace(self):
        c = _Coordinator()
        c._aux_heat_type = "gas"
        c.twin_ledger = SimpleNamespace(fit=SimpleNamespace(aux_rule=lambda: {"runtime_min": 35.0, "lockout_f": 38.0}))
        assert not hasattr(c._apply_strip_rule(PerformanceModel.from_defaults()), "aux_rule")

    def test_unwatched_strips_are_estimated_from_the_meter(self):
        """No strip signal at all: the meter still shows the mornings strips ran."""
        c = _Coordinator()
        c._aux_heat_type = "electric_strip"
        c._aux_signal_source = "none"
        c._aux_heat_kw = 9.0
        import random

        rng = random.Random(7)
        start = datetime(2026, 1, 5, tzinfo=UTC)
        thermo = SimpleNamespace(available=True, hvac_action="idle")
        strip_days = set()
        for d in range(30):
            base = rng.uniform(0.8, 1.5)
            for h in range(24):
                t = start + timedelta(days=d, hours=h)
                night = h < 9
                heating = night or rng.random() < 0.3
                outdoor = 30.0 if night else 52.0  # mild afternoons give the compressor its curve
                strips = h == 7 and d % 3 == 0
                if strips:
                    strip_days.add(t.date().isoformat())
                thermo.hvac_action = "heating" if heating else "idle"
                for i in range(12):
                    # Strips really ran, but nothing reported them.
                    c._record_power_cycle(t + timedelta(minutes=5 * i + 4), thermo, False, outdoor)
                c.meter[int(t.timestamp())] = (
                    base + (3.4 if heating else 0.0) + (9.0 if strips else 0.0) + rng.gauss(0, 0.15)
                )
        end = start + timedelta(days=30)
        _run(c._async_refresh_power_fit(end))
        _run(c._async_refresh_power_fit(end + timedelta(hours=1)))
        found = {day for day, hours in c.strip_estimates.items() if hours > 0.5}
        assert found == strip_days
        assert all(abs(c.strip_estimates[day] - 1.0) < 0.25 for day in strip_days)
        assert c.saved["strip_estimates"] == c.strip_estimates
        assert c._power_fit_data()["strip_hours_estimated"]

    def test_data_for_entities(self):
        c = _Coordinator()
        data = c._power_fit_data(datetime(2026, 1, 5, tzinfo=UTC))
        assert data["power_fit"] is None and data["power_fit_meter"] == "dominion:meter"
        c.power_fit = _fit()
        assert c._power_fit_data()["power_fit"]["strip_kw"] == 9.0
