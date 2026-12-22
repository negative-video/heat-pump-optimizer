"""Tests for the advice features: rate plan comparison, ranked changes, what-ifs, outlooks."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from custom_components.heatpump_optimizer.engine import outlook
from custom_components.heatpump_optimizer.engine.rates import plan_from_fields
from custom_components.heatpump_optimizer.engine.twin import LATER_STEP_MINUTES, later_schedule
from custom_components.heatpump_optimizer.learning import advice, rate_compare
from custom_components.heatpump_optimizer.learning.twin_ledger import TwinLedger
from tests.test_twin_ledger import _synthetic_inputs

NY = ZoneInfo("America/New_York")


# ── Rate plan comparison ────────────────────────────────────────────


def _hours(days: int, kwh_by_local_hour, end=datetime(2026, 12, 1, 5, tzinfo=UTC)) -> dict[int, float]:
    """``days`` whole local days of hourly energy ending at local midnight Dec 1."""
    out = {}
    start = end - timedelta(days=days)
    for i in range(days * 24):
        t = start + timedelta(hours=i)
        out[int(t.timestamp())] = kwh_by_local_hour(t.astimezone(NY).hour)
    return out


FLAT = plan_from_fields(0.20, name="current")
TOU = plan_from_fields(
    0.10, peak_rate=0.40, peak_start="15:00", peak_end="18:00", peak_days="all", fixed_monthly=10, name="Time-of-use"
)
NOW = datetime(2026, 12, 1, 6, tzinfo=UTC)


class TestRateCompare:
    def test_even_usage_prices_each_window_by_its_hours(self):
        hours = _hours(30, lambda h: 1.0)
        out = rate_compare.compare(hours, NY, FLAT, TOU, now=NOW)
        assert out["days"] == 30 and out["kwh"] == 720.0
        assert out["current"]["total"] == pytest.approx(144.0)
        # 21 hours at 0.10 and 3 at 0.40 is 3.30 a day; the fixed charge is 10 a month.
        energy = 30 * 3.30
        assert out["other"]["energy_cost"] == pytest.approx(energy)
        assert out["other"]["fixed_cost"] == pytest.approx(10 * 30 / rate_compare.MONTH_DAYS, abs=0.01)
        assert out["difference"] == pytest.approx(out["other"]["total"] - 144.0, abs=0.01)
        assert out["difference"] < 0
        peak = next(w for w in out["other"]["windows"] if w["name"] == "peak")
        assert peak["share"] == pytest.approx(3 / 24, abs=0.001)
        assert peak["rate"] == 0.40

    def test_usage_in_the_peak_makes_the_plan_cost_more(self):
        hours = _hours(30, lambda h: 5.0 if 15 <= h < 18 else 0.2)
        out = rate_compare.compare(hours, NY, FLAT, TOU, now=NOW)
        assert out["difference"] > 0
        assert out["difference_pct"] > 0.3

    def test_a_year_is_only_claimed_with_a_year(self):
        short = rate_compare.compare(_hours(30, lambda h: 1.0), NY, FLAT, TOU, now=NOW)
        assert short["full_year"] is False and short["difference_per_year"] is None
        assert short["difference_per_month"] is not None
        long = rate_compare.compare(_hours(365, lambda h: 1.0), NY, FLAT, TOU, days=365, now=NOW)
        assert long["full_year"] is True
        assert long["difference_per_year"] == pytest.approx(long["difference"] / long["days"] * 365.25, abs=0.02)

    def test_half_days_and_too_few_days_do_not_count(self):
        hours = _hours(30, lambda h: 1.0)
        # Take the afternoon out of ten days: those days no longer count at all.
        for ts in list(hours):
            local = datetime.fromtimestamp(ts, UTC).astimezone(NY)
            if local.day <= 10 and local.hour >= 12:
                del hours[ts]
        out = rate_compare.compare(hours, NY, FLAT, TOU, now=NOW)
        assert out["days"] == 20
        assert rate_compare.compare(_hours(10, lambda h: 1.0), NY, FLAT, TOU, now=NOW) is None

    def test_the_heat_pumps_part_is_priced_on_its_own(self):
        hours = _hours(30, lambda h: 2.0)
        hvac = dict.fromkeys(hours, 0.5)
        out = rate_compare.compare(hours, NY, FLAT, TOU, hvac=hvac, now=NOW)
        assert out["current"]["hvac_cost"] == pytest.approx(30 * 24 * 0.5 * 0.20)
        assert out["other"]["hvac_cost"] == pytest.approx(30 * 0.5 * 3.30)
        # Heating and cooling alone has no part to split out.
        only = rate_compare.compare(hours, NY, FLAT, TOU, hvac=hvac, scope=rate_compare.SCOPE_HVAC, now=NOW)
        assert only["scope"] == "hvac" and only["current"]["hvac_cost"] is None

    def test_hvac_hours_from_the_runtime_record(self):
        fit = _fit()
        store = SimpleNamespace(
            hours={
                0: [0.5, 0.0, 0.0, 30.0, 1, 60.0, {}, 0.0, 0.0],
                3600: [1.0, 0.0, 0.5, 20.0, 1, 60.0, {}, 0.0, 0.0],
                7200: [0.0, 0.0, 0.0, 40.0, 1, 60.0, {}, 0.0, 0.0],
            },
            review={},
        )
        out = rate_compare.hvac_hours(store, fit)
        assert out == {0: 1.5, 3600: 8.0, 7200: 0.0}
        # Without a fit the rated draw stands in, and unknown strips add nothing.
        assert rate_compare.hvac_hours(store, None, 4000.0)[3600] == 4.0


# ── Ranked changes ──────────────────────────────────────────────────


def _twin(**over):
    twin = {
        "grade": "good",
        "gain": 1.02,
        "degree": {
            "season": "heat",
            "k": 1.0,
            "down": {"month_kwh": 54.0, "month_cost": 9.72, "month_share": 0.08, "month_source": "twin", "month_days": 30},
        },
        "setback": {
            "step_f": 1.0,
            "own_depth_f": 2.0,
            "comfort_f": 68.0,
            "days": 20,
            "hold_kwh": 30.0,
            "rows": [
                {"depth": 0, "saved_kwh": 0.0, "saved_cost": 0.0, "aux_h": 0.0, "late_h": 0.0},
                {"depth": 2, "saved_kwh": 1.0, "saved_cost": 0.18, "aux_h": 0.0, "late_h": 0.1},
                {"depth": 4, "saved_kwh": 3.0, "saved_cost": 0.54, "aux_h": 0.1, "late_h": 0.4},
                {"depth": 6, "saved_kwh": 2.0, "saved_cost": 0.36, "aux_h": 0.6, "late_h": 0.9},
            ],
        },
        "whatifs": {
            "days": 20,
            "base_kwh": 28.0,
            "rows": [
                {"key": "later", "saved_kwh": 0.9, "saved_cost": 0.16, "aux_h": -0.1, "short_h": 0.8, "minutes": 60},
                {"key": "no_early", "saved_kwh": 0.1, "saved_cost": 0.02, "aux_h": 0.0, "short_h": 0.3},
                {"key": "strips_lower", "saved_kwh": -0.4, "saved_cost": -0.07, "aux_h": -0.3, "short_h": 0.5, "from_f": 35.0, "to_f": 30.0},
            ],
        },
    }
    twin.update(over)
    return twin


class TestAdvice:
    def test_ranked_by_a_month_of_money(self):
        out = advice.build(_twin())
        assert out["unit"] == "cost"
        assert [i["key"] for i in out["items"]] == ["setback_deeper", "degree", "later"]
        deeper = out["items"][0]
        # Four degrees against the schedule's own two: 2 kWh a day more, 60 a month.
        assert deeper["depth"] == 4 and deeper["own_depth"] == 2.0
        assert deeper["saved_kwh"] == pytest.approx(60.0)
        assert deeper["saved_cost"] == pytest.approx(10.8)
        assert deeper["short_h"] == pytest.approx(0.3)
        later = out["items"][2]
        assert later["saved_cost"] == pytest.approx(4.8) and later["minutes"] == 60

    def test_smaller_than_the_twins_miss_is_too_small_to_tell(self):
        out = advice.build(_twin())
        # No early start saves 0.4% of the day; the twin misses the meter by 2%.
        assert [i["key"] for i in out["small"]] == ["no_early"]
        assert out["miss"] == pytest.approx(0.02)
        # A looser twin sets more aside.
        loose = advice.build(_twin(gain=1.15))
        assert "later" in [i["key"] for i in loose["small"]]

    def test_the_daily_error_sets_the_limit_when_the_average_is_lucky(self):
        """A twin that is spot on over the month but off by a sixth on single days."""
        out = advice.build(_twin(gain=1.0, daily_error=0.16))
        assert out["miss"] == pytest.approx(0.16 / 20**0.5, abs=1e-3)
        # Later saves 3.2%: under the 3.6% that twenty days can tell.
        assert "later" in [i["key"] for i in out["small"]]
        assert [i["key"] for i in out["items"]] == ["setback_deeper", "degree"]
        # More days tell more.
        assert advice.floor({"gain": 1.0, "daily_error": 0.16}, 80) < advice.floor({"gain": 1.0, "daily_error": 0.16}, 20)

    def test_a_lower_strip_lockout_waits_for_the_backup_heat_check(self):
        rows = [{"key": "strips_lower", "saved_kwh": 3.0, "saved_cost": 0.5, "aux_h": -0.3, "short_h": 0.5}]
        what = {"days": 20, "base_kwh": 28.0, "rows": rows}
        assert "strips_lower" in [i["key"] for i in advice.build(_twin(whatifs=what))["items"]]
        out = advice.build(_twin(whatifs=what, aux_check={"days": 5, "needed": 10}))
        assert "strips_lower" not in [i["key"] for i in out["items"]]
        assert out["small"][0]["key"] == "strips_lower" and out["small"][0]["unchecked"]

    def test_a_change_that_costs_is_not_advice(self):
        out = advice.build(_twin())
        assert [i["key"] for i in out["costs"]] == ["strips_lower"]
        assert all(i["saved_cost"] > 0 for i in out["items"])

    def test_no_money_means_kwh(self):
        twin = _twin()
        twin["degree"]["down"]["month_cost"] = None
        out = advice.build(twin)
        assert out["unit"] == "kwh"
        assert out["items"][0]["saved_kwh"] >= out["items"][-1]["saved_kwh"]

    def test_nothing_from_an_untrusted_twin(self):
        assert advice.build(None) is None
        assert advice.build(_twin(grade="poor")) is None
        assert advice.build({"grade": "good", "gain": 1.0}) is None

    def test_the_schedules_own_depth_is_not_suggested(self):
        twin = _twin()
        twin["setback"]["own_depth_f"] = 4.0
        assert "setback_deeper" not in [i["key"] for i in advice.build(twin)["items"]]

    def test_a_degree_the_meter_disagrees_with_is_left_out(self):
        twin = _twin()
        twin["degree"]["k"] = 3.0
        assert "degree" not in [i["key"] for i in advice.build(twin)["items"]]


# ── What-ifs in the twin ────────────────────────────────────────────


class TestLaterSchedule:
    def test_the_morning_step_moves_an_hour(self):
        day = _synthetic_inputs(1)[0]
        rows = later_schedule(day, UTC)
        assert rows == [[0, "heat", 62.0, None], [360 + LATER_STEP_MINUTES, "heat", 66.0, None], [1320, "heat", 62.0, None]]
        # The day's own rows are not touched.
        assert day.setpoints[1][0] == 360

    def test_nothing_to_move(self):
        day = _synthetic_inputs(1)[0]
        day.setpoints = [[0, "heat", 66.0, None]]
        assert later_schedule(day, UTC) is None
        # An evening step is not a morning warm-up.
        day.setpoints = [[0, "heat", 62.0, None], [1080, "heat", 66.0, None]]
        assert later_schedule(day, UTC) is None


class TestWhatIfs:
    def _ledger(self, n=40):
        led = TwinLedger("UTC", 40.0, -80.0)
        days = _synthetic_inputs(n)
        led.fit.add_days(days)
        for d in days:
            led.close_day(d, rated_heat=3000, rated_cool=3000)
        return led

    def test_each_change_is_run_against_the_days_as_they_were(self):
        led = self._ledger()
        before = json.dumps(led.to_dict(), sort_keys=True, default=str)
        out = led.what_ifs(price=0.2)
        assert out is not None and out["season"] == "heat"
        # The first day of the chain is a warm-up and does not count.
        assert out["days"] == 20
        assert out["base_cost"] == pytest.approx(out["base_kwh"] * 0.2, abs=0.01)
        # The thermostat is seen to start early here, so both changes are run.
        assert [r["key"] for r in out["rows"]] == ["later", "no_early"]
        later = out["rows"][0]
        assert later["minutes"] == 60
        assert later["days_changed"] == 20
        for row in out["rows"]:
            assert row["saved_kwh"] != 0
            assert row["saved_cost"] == pytest.approx(row["saved_kwh"] * 0.2, abs=0.002)
            # This house has no heat to spare: warming up later leaves it short for longer.
            assert row["short_h"] > 0
        # Reading the days changes nothing stored.
        assert json.dumps(led.to_dict(), sort_keys=True, default=str) == before

    def test_no_price_means_no_money(self):
        out = self._ledger().what_ifs()
        assert out["base_cost"] is None
        assert all(r["saved_cost"] is None for r in out["rows"])

    def test_nothing_until_the_twin_has_days(self):
        assert TwinLedger("UTC", 40.0, -80.0).what_ifs() is None

    def test_payload_carries_the_last_result(self):
        led = self._ledger()
        now = datetime(2026, 2, 10, tzinfo=UTC)
        assert led.payload(now)["whatifs"] is None
        led.whatifs = led.what_ifs(price=0.2)
        assert led.payload(now)["whatifs"]["rows"][0]["key"] == "later"
        assert "whatifs" not in led.to_dict()


# ── Backup heat ahead ───────────────────────────────────────────────


def _sim(start, steps, aux_at=(), outdoor=20.0, step_min=5):
    return [
        SimpleNamespace(time=start + timedelta(minutes=step_min * i), aux_running=i in aux_at, outdoor_temp=outdoor - i * 0.01)
        for i in range(steps)
    ]


class TestStripOutlook:
    T0 = datetime(2026, 12, 20, 2, tzinfo=UTC)

    def test_strips_in_the_forecast(self):
        sim = _sim(self.T0, 288, aux_at=range(100, 112))
        out = outlook.strip_outlook(sim, self.T0, aux_kw=10.0, rate=0.18)
        assert out["minutes"] == 60
        assert out["start"] == (self.T0 + timedelta(minutes=500)).isoformat()
        assert out["end"] == (self.T0 + timedelta(minutes=560)).isoformat()
        assert out["kwh"] == 10.0 and out["cost"] == 1.8
        assert out["lowest_outdoor"] == pytest.approx(18.9, abs=0.05)

    def test_a_few_minutes_is_not_a_warning(self):
        sim = _sim(self.T0, 288, aux_at=(100, 101))
        assert outlook.strip_outlook(sim, self.T0) is None
        assert outlook.strip_outlook([], self.T0) is None

    def test_unknown_size_or_price_leaves_the_figure_out(self):
        sim = _sim(self.T0, 288, aux_at=range(100, 112))
        out = outlook.strip_outlook(sim, self.T0)
        assert out["minutes"] == 60 and out["kwh"] is None and out["cost"] is None

    def test_only_the_next_day_counts(self):
        sim = _sim(self.T0, 600, aux_at=range(400, 420))  # 33 hours out
        assert outlook.strip_outlook(sim, self.T0) is None


# ── Cooler outside ──────────────────────────────────────────────────


def _fc(start, temps, wet=()):
    return [
        SimpleNamespace(time=start + timedelta(hours=i), outdoor_temp=t, precipitation=i in wet) for i, t in enumerate(temps)
    ]


class TestWindowOutlook:
    T0 = datetime(2026, 7, 10, 1, tzinfo=UTC)

    def _ask(self, **over):
        args = {
            "indoor": 76.0,
            "outdoor": 70.0,
            "cool_setpoint": 75.0,
            "cooling_mode": True,
            "humidity": 50.0,
            "forecast": _fc(self.T0, [70, 69, 68, 67, 72, 78]),
            "now": self.T0,
        }
        args.update(over)
        return outlook.window_outlook(**args)

    def test_on_when_cooler_and_dry_for_a_while(self):
        out = self._ask()
        assert out["on"] is True and out["reason"] == "cooler_outside"
        assert out["gap_f"] == 6.0
        # 69, 68, 67 and 72 are each cooler than the house by 1.5 F; 78 is not.
        assert out["hours"] == 4
        assert out["until"] == (self.T0 + timedelta(hours=5)).isoformat()

    def test_off_outside_cooling(self):
        assert self._ask(cooling_mode=False)["reason"] == "not_cooling"
        # A house well under its cooling setpoint has nothing to cool.
        assert self._ask(indoor=71.0, outdoor=60.0)["reason"] == "not_cooling"

    def test_off_when_humid_or_wet_or_brief(self):
        assert self._ask(humidity=90.0)["reason"] == "humid"
        assert self._ask(forecast=_fc(self.T0, [70, 69, 68], wet=(0,)))["reason"] == "rain"
        assert self._ask(forecast=_fc(self.T0, [70, 76, 78]))["reason"] == "brief"

    def test_holds_until_the_gap_closes(self):
        assert self._ask(outdoor=74.0)["reason"] == "not_cooler"
        assert self._ask(outdoor=74.0, was_on=True)["on"] is True
        assert self._ask(outdoor=75.0, was_on=True)["on"] is False

    def test_no_reading_no_answer(self):
        out = self._ask(outdoor=None)
        assert out["on"] is False and out["reason"] == "no_reading"

    def test_dew_point(self):
        assert outlook.dew_point_f(70.0, 50.0) == pytest.approx(50.5, abs=0.5)
        assert outlook.dew_point_f(70.0, None) is None


class TestCoolerOutsideShare:
    def _rows(self, n, indoor, outdoor, cool_min):
        start = datetime(2026, 7, 1)
        return [
            [(start + timedelta(hours=i)).strftime("%Y-%m-%dT%H"), indoor, outdoor, 0.0, cool_min, 0.0, None, 0.0]
            for i in range(n)
        ]

    def test_share_of_cooling_that_ran_while_cooler_outside(self):
        rows = self._rows(20, 75.0, 70.0, 30.0) + self._rows(60, 75.0, 90.0, 30.0)
        rows.sort(key=lambda r: r[0])
        out = outlook.cooler_outside_share(rows)
        # Rows share hours in this fixture; the share is by minutes either way.
        assert out["cooling_h"] == 40.0 and out["cooler_h"] == 10.0
        assert out["share"] == 0.25

    def test_nothing_without_enough_cooling(self):
        assert outlook.cooler_outside_share(self._rows(10, 75.0, 70.0, 30.0)) is None
        assert outlook.cooler_outside_share([]) is None
        assert outlook.cooler_outside_share(self._rows(200, 68.0, 30.0, 0.0)) is None


# ── The coordinator's side ──────────────────────────────────────────


def _mixin():
    import asyncio

    from custom_components.heatpump_optimizer.coordinator_advice import AdviceMixin, RatePlanError
    from custom_components.heatpump_optimizer.learning.power_store import PowerHourStore

    class Stub(AdviceMixin):
        def __init__(self):
            self.events = []
            self.saved = 0
            self.sensor_hub = SimpleNamespace(read_electricity_rate=lambda now=None: 0.2)
            self.strategic = SimpleNamespace(schedule=SimpleNamespace(simulation=[]))
            self._aux_heat_kw = 10.0
            self._power_default_watts = 3000.0
            self.power_fit = None
            self.power_hours = PowerHourStore("America/New_York")
            self.twin_ledger = TwinLedger("America/New_York", 40.0, -80.0)
            self.dashboard_archive = SimpleNamespace(_hours=[])
            self._rate_plan = FLAT
            self._forecast_basis = "thermostat"
            self._init_advice()

        def _fire_event(self, name, data=None):
            self.events.append((name, data))

        async def _persist_state(self):
            self.saved += 1

    return Stub(), RatePlanError, asyncio


def _fit(strip_kw=10.0):
    """The real fit, as a house with a whole-home meter has it: 3 kW at every temperature."""
    from tests import test_coordinator_power as power

    return power._fit(heat=(3000.0,) * 6, cool=(3000.0,) * 5, strip_kw=strip_kw)


class TestWithTheRealParts:
    """The objects the coordinator really passes, not stand-ins that could share a mistake."""

    T0 = datetime(2026, 12, 20, 1, tzinfo=UTC)

    def _thermostat(self, **over):
        import re
        from pathlib import Path

        state = dict(
            indoor_temp=64.0,
            outdoor_temp=None,
            humidity=40.0,
            hvac_mode="heat_cool",
            hvac_action="idle",
            target_temp=None,
            target_temp_high=75.0,
            target_temp_low=63.0,
            timestamp=self.T0,
            available=True,
        )
        # adapters/thermostat.py needs Home Assistant to import, so its fields are read from the source.
        source = Path(rate_compare.__file__).parent.parent / "adapters" / "thermostat.py"
        body = source.read_text().split("class ThermostatState:")[1].split("@property")[0]
        assert set(re.findall(r"^    (\w+): ", body, re.M)) == set(state)
        return SimpleNamespace(**{**state, **over})

    def _forecast(self, start, temps):
        from custom_components.heatpump_optimizer.engine.data_types import ForecastPoint

        return [ForecastPoint(time=start + timedelta(hours=i), outdoor_temp=float(t)) for i, t in enumerate(temps)]

    def _simulation(self, aux_at):
        from custom_components.heatpump_optimizer.engine.data_types import SimulationPoint

        return [
            SimulationPoint(
                time=self.T0 + timedelta(minutes=5 * i),
                indoor_temp=64.0,
                outdoor_temp=22.0,
                hvac_running=i in aux_at,
                cumulative_runtime_minutes=0.0,
                aux_running=i in aux_at,
            )
            for i in range(288)
        ]

    def test_both_alerts_with_a_fitted_power_draw(self):
        stub, _, _ = _mixin()
        stub.power_fit = _fit(strip_kw=9.0)
        stub.strategic.schedule.simulation = self._simulation(range(100, 112))
        stub._update_outlooks(self.T0, self._thermostat(), 40.0, self._forecast(self.T0, [40] * 24))
        # An hour of strips at the fitted 9 kW, not the assumed 10.
        assert stub._strip_outlook["kwh"] == 9.0
        assert [n for n, _ in stub.events] == ["heatpump_optimizer_strip_heat_expected"]
        assert stub._window_outlook["reason"] == "not_cooling" and stub._window_outlook["gap_f"] == 24.0

    def test_cooler_outside_in_summer(self):
        stub, _, _ = _mixin()
        stub.power_fit = _fit()
        warm = self._thermostat(indoor_temp=76.0, hvac_mode="cool", target_temp=75.0, target_temp_high=None)
        stub._update_outlooks(self.T0, warm, 68.0, self._forecast(self.T0, [68, 67, 66, 66, 70, 80]))
        assert stub._window_outlook["on"] is True

    def test_one_alert_failing_leaves_the_other(self):
        stub, _, _ = _mixin()
        stub.strategic.schedule.simulation = [object(), object()]
        stub._update_outlooks(self.T0, self._thermostat(), 40.0, self._forecast(self.T0, [40] * 24))
        assert stub._window_outlook["reason"] == "not_cooling"

    def test_rate_plans_with_a_meter_and_a_fitted_power_draw(self):
        stub, _, asyncio = _mixin()
        stub.power_fit = _fit()
        now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        for i in range(24 * 40, 0, -1):
            t = now - timedelta(hours=i)
            for m in range(0, 60, 5):
                stub.power_hours.record_cycle(
                    t + timedelta(minutes=m), 5.0, "heating" if m < 30 else "idle", False, 35.0
                )
            stub.power_hours.meter[int(t.timestamp())] = 2.5
        out = asyncio.run(stub.async_compare_rate_plan({"base_rate": 0.10}))
        assert out["scope"] == "home"
        # Half of every hour at 3 kW: 1.5 of the 2.5 kWh is the heat pump.
        assert out["other"]["hvac_cost"] == pytest.approx(out["other"]["energy_cost"] * 0.6, rel=0.01)


class TestAdviceMixin:
    def test_strip_warning_fires_once_per_run(self):
        stub, _, _ = _mixin()
        t0 = datetime(2026, 12, 20, 1, tzinfo=UTC)
        stub.strategic.schedule.simulation = _sim(t0, 288, aux_at=range(100, 112))
        stub._update_strip_outlook(t0)
        stub._update_strip_outlook(t0 + timedelta(minutes=5))
        assert [name for name, _ in stub.events] == ["heatpump_optimizer_strip_heat_expected"]
        data = stub.events[0][1]
        assert data["minutes"] == 60 and data["cost"] == 2.0 and data["basis"] == "thermostat"
        assert stub.outlook_data()["strip_outlook"]["minutes"] == 60
        # The forecast clears: the sensor goes off and nothing more is sent.
        stub.strategic.schedule.simulation = _sim(t0, 288)
        stub._update_strip_outlook(t0 + timedelta(minutes=10))
        assert stub._strip_outlook is None and len(stub.events) == 1

    def test_no_warning_for_strips_about_to_start(self):
        stub, _, _ = _mixin()
        t0 = datetime(2026, 12, 20, 1, tzinfo=UTC)
        stub.strategic.schedule.simulation = _sim(t0, 288, aux_at=range(2, 14))
        stub._update_strip_outlook(t0)
        assert stub._strip_outlook is not None and stub.events == []

    def test_cooler_outside_event_on_each_change(self):
        stub, _, _ = _mixin()
        t0 = datetime(2026, 7, 10, 1, tzinfo=UTC)
        thermo = SimpleNamespace(hvac_mode="cool", target_temp=75.0, target_temp_high=None, indoor_temp=76.0)
        fc = _fc(t0, [70, 69, 68, 67, 72, 78])
        stub._twin_outdoor_humidity = lambda: 50.0
        stub._update_window_outlook(t0, thermo, 70.0, fc)
        stub._update_window_outlook(t0, thermo, 70.0, fc)
        stub._update_window_outlook(t0, thermo, 76.0, fc)
        assert [(n, d["on"]) for n, d in stub.events] == [
            ("heatpump_optimizer_cooler_outside", True),
            ("heatpump_optimizer_cooler_outside", False),
        ]

    def test_rate_plan_is_compared_stored_and_cleared(self):
        stub, RatePlanError, asyncio = _mixin()
        fields = {"name": "Time-of-use", "base_rate": 0.10, "peak_rate": 0.40, "peak_start": "15:00", "peak_end": "18:00"}
        with pytest.raises(RatePlanError, match="two weeks"):
            asyncio.run(stub.async_compare_rate_plan(dict(fields)))
        assert stub.rate_compare_payload() is None and stub.saved == 0
        now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
        for i in range(24 * 40):
            stub.power_hours.meter[int((now - timedelta(hours=i + 1)).timestamp())] = 1.0
        out = asyncio.run(stub.async_compare_rate_plan({**fields, "fixed_monthly": 10, "current_fixed_monthly": 5}))
        assert out["scope"] == "home" and out["days"] >= 38
        assert out["other"]["name"] == "Time-of-use"
        assert out["current"]["fixed_cost"] > 0
        assert stub.saved == 1
        assert stub.rate_compare_payload()["difference"] == out["difference"]
        # What is stored is the plan, and it comes back after a restart.
        state = stub.rate_compare_state()
        fresh, _, _ = _mixin()
        fresh.power_hours.meter = dict(stub.power_hours.meter)
        fresh.restore_rate_compare(json.loads(json.dumps(state)))
        assert fresh.rate_compare_payload()["difference"] == out["difference"]
        assert asyncio.run(stub.async_clear_rate_plan()) == {"cleared": True}
        assert stub.rate_compare_payload() is None and stub.rate_compare_state() is None

    def test_no_flat_rate_no_comparison(self):
        stub, RatePlanError, asyncio = _mixin()
        stub._rate_plan = None
        with pytest.raises(RatePlanError, match="flat electricity rate"):
            asyncio.run(stub.async_compare_rate_plan({"base_rate": 0.1}))

    def test_without_a_meter_the_heat_pumps_hours_are_priced(self):
        stub, _, _ = _mixin()
        days = _synthetic_inputs(30)
        for d in days:
            stub.twin_ledger.inputs[d.date] = d
            stub.twin_ledger.records[d.date] = {"date": d.date}
        out = stub.compare_rate_plan(TOU, days=800, now=datetime(2026, 2, 5, tzinfo=UTC))
        assert out is not None and out["scope"] == "hvac"
        assert out["current"]["hvac_cost"] is None

    def test_advice_payload_never_raises(self):
        stub, _, _ = _mixin()
        assert stub.advice_payload(None) is None
        assert stub.advice_payload({"grade": "good", "gain": "x"}) is None
        assert stub.advice_payload(_twin())["items"][0]["key"] == "setback_deeper"
