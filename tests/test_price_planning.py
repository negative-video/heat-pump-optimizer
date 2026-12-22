"""Hourly electricity prices, and the planner's price gate.

A price that changes through the day is the one case where moving runtime
pays on its own: the kWh go up a little (stored heat leaks) and the bill goes
down. These tests pin three things: prices are read correctly from a
time-of-use plan or a price entity's forecast; one price for every hour
leaves the plan exactly as it was; and a shifted plan ships only when it
clearly costs less.
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta, timezone

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from tests.conftest import CC, load_module
from tests.test_schedule_planner_rework import (
    ForecastPoint,
    ScheduleOptimizer,
    SchedulePlanner,
    ThermalSimulator,
    make_model,
    planner_mod,
)

rates_mod = load_module(
    "custom_components.heatpump_optimizer.engine.rates",
    os.path.join(CC, "engine", "rates.py"),
)
RatePlan = rates_mod.RatePlan
RateWindow = rates_mod.RateWindow
plan_from_fields = rates_mod.plan_from_fields
price_forecast = rates_mod.price_forecast
hourly_rates = rates_mod.hourly_rates
rates_vary = rates_mod.rates_vary
parse_time = rates_mod.parse_time

EST = timezone(timedelta(hours=-5))
# A Wednesday.
NOW = datetime(2026, 1, 14, 5, 0, tzinfo=UTC)  # midnight EST


def local(hour: int, minute: int = 0, day: int = 14) -> datetime:
    return datetime(2026, 1, day, hour, minute, tzinfo=EST)


# ── Time-of-use plans ───────────────────────────────────────────────


class TestRatePlan:
    def test_parse_time(self):
        assert parse_time("17:00") == 17 * 60
        assert parse_time("06:30:00") == 6 * 60 + 30
        assert parse_time("") is None
        assert parse_time("25:00") is None
        assert parse_time(None) is None

    def test_window_and_base(self):
        plan = plan_from_fields(0.10, peak_rate=0.30, peak_start="17:00", peak_end="20:00")
        assert plan.rate_at(local(16, 59)) == 0.10
        assert plan.rate_at(local(17)) == 0.30
        assert plan.rate_at(local(19, 59)) == 0.30
        assert plan.rate_at(local(20)) == 0.10
        assert plan.varies

    def test_weekday_window_skips_the_weekend(self):
        plan = plan_from_fields(0.10, peak_rate=0.30, peak_start="17:00", peak_end="20:00", peak_days="weekdays")
        assert plan.rate_at(local(18, day=14)) == 0.30  # Wednesday
        assert plan.rate_at(local(18, day=17)) == 0.10  # Saturday

    def test_window_across_midnight(self):
        plan = plan_from_fields(0.15, offpeak_rate=0.05, offpeak_start="23:00", offpeak_end="06:00")
        assert plan.rate_at(local(23, 30)) == 0.05
        assert plan.rate_at(local(2)) == 0.05
        assert plan.rate_at(local(6)) == 0.15
        assert plan.rate_at(local(12)) == 0.15

    def test_overnight_weekday_window_belongs_to_the_day_it_opened(self):
        window = RateWindow(rate=0.3, start_min=22 * 60, end_min=2 * 60, days="weekdays")
        assert window.covers(local(23, day=16))  # Friday night
        assert window.covers(local(1, day=17))  # still Friday's window
        assert not window.covers(local(23, day=17))  # Saturday night
        assert not window.covers(local(1, day=19))  # Sunday's window, into Monday

    def test_peak_wins_over_offpeak_where_they_overlap(self):
        plan = plan_from_fields(
            0.10,
            peak_rate=0.30,
            peak_start="17:00",
            peak_end="20:00",
            offpeak_rate=0.05,
            offpeak_start="19:00",
            offpeak_end="07:00",
        )
        assert plan.rate_at(local(19, 30)) == 0.30

    def test_no_base_means_no_plan(self):
        assert plan_from_fields(None, peak_rate=0.3, peak_start="17:00", peak_end="20:00") is None
        assert plan_from_fields(0, peak_rate=0.3, peak_start="17:00", peak_end="20:00") is None

    def test_incomplete_window_is_left_out(self):
        plan = plan_from_fields(0.10, peak_rate=0.30, peak_start="17:00")
        assert plan is not None and not plan.windows and not plan.varies

    def test_round_trip(self):
        plan = plan_from_fields(
            0.10, peak_rate=0.30, peak_start="17:00", peak_end="20:00", peak_days="weekdays", fixed_monthly=12.5
        )
        again = RatePlan.from_dict(plan.to_dict())
        assert again == plan

    def test_from_dict_refuses_junk(self):
        assert RatePlan.from_dict(None) is None
        assert RatePlan.from_dict("[]") is None
        assert RatePlan.from_dict({"base": "x"}) is None
        plan = RatePlan.from_dict({"base": 0.1, "windows": [{"rate": "x"}, "nope", {"rate": 0.2, "start": "1:00"}]})
        assert plan is not None and plan.windows == ()


# ── A price entity's forecast ───────────────────────────────────────


class TestPriceForecast:
    def test_rows_with_start_and_value(self):
        attrs = {
            "raw_today": [
                {"start": (NOW + timedelta(hours=i)).isoformat(), "value": 0.10 + 0.01 * i} for i in range(24)
            ]
        }
        got = price_forecast(attrs, EST, now=NOW, state=0.10)
        assert len(got) == 24
        key = int(NOW.timestamp()) // 3600
        assert got[key] == pytest.approx(0.10)
        assert got[key + 5] == pytest.approx(0.15)

    def test_past_hours_are_dropped(self):
        attrs = {"prices": [{"start": (NOW + timedelta(hours=i - 6)).isoformat(), "price": 0.2} for i in range(12)]}
        got = price_forecast(attrs, EST, now=NOW)
        assert min(got) == int(NOW.timestamp()) // 3600
        assert len(got) == 6

    def test_half_hours_average_into_hours(self):
        attrs = {
            "rates": [
                {"start": NOW.isoformat(), "value_inc_vat": 0.10},
                {"start": (NOW + timedelta(minutes=30)).isoformat(), "value_inc_vat": 0.30},
            ]
        }
        got = price_forecast(attrs, EST, now=NOW)
        assert got[int(NOW.timestamp()) // 3600] == pytest.approx(0.20)

    def test_bare_today_and_tomorrow_lists(self):
        attrs = {"today": [float(h) for h in range(24)], "tomorrow": [100.0 + h for h in range(24)]}
        got = price_forecast(attrs, EST, now=NOW)
        key = int(NOW.timestamp()) // 3600
        assert got[key] == 0.0
        assert got[key + 23] == 23.0
        assert got[key + 24] == 100.0

    def test_series_in_cents_is_rescaled_to_the_state(self):
        attrs = {"forecast": [{"datetime": (NOW + timedelta(hours=i)).isoformat(), "value": 12.0 + i} for i in range(6)]}
        got = price_forecast(attrs, EST, now=NOW, state=0.12)
        key = int(NOW.timestamp()) // 3600
        assert got[key] == pytest.approx(0.12)
        assert got[key + 3] == pytest.approx(0.15)

    def test_series_that_disagrees_with_the_state_is_refused(self):
        attrs = {"forecast": [{"datetime": (NOW + timedelta(hours=i)).isoformat(), "value": 55.0} for i in range(6)]}
        assert price_forecast(attrs, EST, now=NOW, state=0.12) == {}

    def test_no_usable_attributes(self):
        assert price_forecast({}, EST, now=NOW) == {}
        assert price_forecast(None, EST, now=NOW) == {}
        assert price_forecast({"forecast": "soon"}, EST, now=NOW) == {}
        assert price_forecast({"today": [1, 2, 3]}, EST, now=NOW) == {}


class TestHourlyRates:
    HOURS = [NOW + timedelta(hours=i) for i in range(24)]

    def test_flat_plan(self):
        got = hourly_rates(self.HOURS, EST, plan=RatePlan(base=0.18), now=NOW)
        assert set(got.values()) == {0.18}
        assert not rates_vary(got.values())

    def test_time_of_use_plan(self):
        plan = plan_from_fields(0.10, peak_rate=0.30, peak_start="17:00", peak_end="20:00")
        got = hourly_rates(self.HOURS, EST, plan=plan, now=NOW)
        key = int(NOW.timestamp()) // 3600
        assert got[key + 16] == 0.10
        assert got[key + 17] == 0.30
        assert got[key + 20] == 0.10
        assert rates_vary(got.values())

    def test_entity_reading_covers_every_hour_without_a_plan(self):
        got = hourly_rates(self.HOURS, EST, current=0.22, now=NOW)
        assert set(got.values()) == {0.22}

    def test_entity_reading_is_now_and_the_plan_is_later(self):
        plan = plan_from_fields(0.10, peak_rate=0.30, peak_start="17:00", peak_end="20:00")
        got = hourly_rates(self.HOURS, EST, plan=plan, current=0.11, now=NOW)
        key = int(NOW.timestamp()) // 3600
        assert got[key] == 0.11
        assert got[key + 17] == 0.30

    def test_forecast_wins_where_it_reaches(self):
        key = int(NOW.timestamp()) // 3600
        got = hourly_rates(self.HOURS, EST, plan=RatePlan(base=0.18), forecast={key + 2: 0.5}, now=NOW)
        assert got[key + 2] == 0.5
        assert got[key + 3] == 0.18

    def test_no_price_at_all(self):
        assert hourly_rates(self.HOURS, EST, now=NOW) == {}

    def test_small_spread_does_not_vary(self):
        assert not rates_vary([0.100, 0.105, 0.102])
        assert rates_vary([0.10, 0.13])
        assert not rates_vary([0.1])
        assert not rates_vary([])


# ── The planner's price gate ────────────────────────────────────────

# A steady cold day: the compressor holds the floor alone, no strips.
COLD_DAY = [34] * 24
HOT_DAY = [88, 87, 86, 86, 85, 86, 88, 90, 92, 93, 94, 95, 96, 96, 96, 95, 94, 92, 90, 89, 88, 88, 88, 88]
START = datetime(2026, 1, 14, 0, 0, tzinfo=UTC)


def priced_forecast(temps, rate_of):
    return [
        ForecastPoint(time=START + timedelta(hours=i), outdoor_temp=float(t), electricity_rate=rate_of(i))
        for i, t in enumerate(temps)
    ]


def peak(i, lo=0.10, hi=0.40, start=8, end=12):
    return hi if start <= i < end else lo


class TestPriceGate:
    def planner(self, **kwargs):
        model = make_model()
        return SchedulePlanner(model, ThermalSimulator(model), **kwargs)

    def test_one_price_for_every_hour_changes_nothing(self):
        flat_price = priced_forecast(COLD_DAY, lambda i: 0.18)
        no_price = priced_forecast(COLD_DAY, lambda i: None)
        a = self.planner().plan(66.5, flat_price, (66.0, 70.0), "heat")
        b = self.planner().plan(66.5, no_price, (66.0, 70.0), "heat")
        assert a.gate_open is False and b.gate_open is False
        assert a.chosen.label == b.chosen.label == "flat"
        assert [e.target_temp for e in a.chosen.entries] == [e.target_temp for e in b.chosen.entries]
        assert a.priced is False and a.chosen.cost is None

    def test_expensive_block_opens_the_gate_and_preheats_before_it(self):
        forecast = priced_forecast(COLD_DAY, peak)
        result = self.planner().plan(66.5, forecast, (66.0, 70.0), "heat")
        assert result.priced
        assert result.gate_open
        assert "costs more from 08:00" in result.gate_reason
        chosen = result.chosen
        assert chosen.price_shift, chosen.label
        assert chosen.cost < result.flat.cost * (1 - planner_mod.PRICE_MIN_SAVING)
        # Storing heat costs energy: more kWh, less money.
        assert chosen.energy_kwh >= result.flat.energy_kwh
        raised = [e.start_time.hour for e in chosen.entries if e.target_temp > 66.0]
        assert raised and max(raised) < 8, raised
        assert all(e.target_temp <= 70.0 for e in chosen.entries)

    def test_precool_before_an_expensive_afternoon(self):
        forecast = priced_forecast(HOT_DAY, lambda i: peak(i, start=14, end=19))
        result = self.planner().plan(77.5, forecast, (74.0, 78.0), "cool")
        assert result.priced and result.gate_open
        chosen = result.chosen
        if chosen.price_shift:
            lowered = [e.start_time.hour for e in chosen.entries if e.target_temp < 78.0]
            assert lowered and max(lowered) < 14
            assert all(e.target_temp >= 74.0 for e in chosen.entries)
            assert chosen.cost < result.flat.cost
        else:
            assert chosen.label == "flat"

    def test_a_small_price_step_is_not_worth_shifting(self):
        forecast = priced_forecast(COLD_DAY, lambda i: peak(i, lo=0.100, hi=0.112))
        result = self.planner().plan(66.5, forecast, (66.0, 70.0), "heat")
        assert result.chosen.label == "flat"

    def test_price_shifting_off_ignores_prices(self):
        forecast = priced_forecast(COLD_DAY, peak)
        result = self.planner(price_shifting=False).plan(66.5, forecast, (66.0, 70.0), "heat")
        assert result.gate_open is False
        assert result.chosen.label == "flat"
        assert result.priced is False

    def test_block_already_under_way_has_nothing_to_shift_into(self):
        forecast = priced_forecast(COLD_DAY, lambda i: peak(i, start=0, end=4))
        result = self.planner().plan(66.5, forecast, (66.0, 70.0), "heat")
        assert result.chosen.label == "flat"

    def test_a_missing_hour_price_falls_back_to_energy(self):
        forecast = priced_forecast(COLD_DAY, lambda i: None if i == 5 else peak(i))
        result = self.planner().plan(66.5, forecast, (66.0, 70.0), "heat")
        assert result.priced is False
        assert result.chosen.label == "flat"

    def test_two_blocks_can_both_be_planned_for(self):
        def two(i):
            return 0.40 if (7 <= i < 10 or 17 <= i < 20) else 0.10

        forecast = priced_forecast(COLD_DAY, two)
        result = self.planner().plan(66.5, forecast, (66.0, 70.0), "heat")
        labels = [c.label for c in result.candidates]
        assert any("before 07:00" in label for label in labels)
        assert any("before 17:00" in label for label in labels)
        assert any("each expensive block" in label for label in labels)
        assert result.chosen.cost <= result.flat.cost

    def test_cost_matches_energy_times_price_on_a_flat_run(self):
        planner = self.planner()
        forecast = priced_forecast(COLD_DAY, peak)
        result = planner.plan(66.5, forecast, (66.0, 70.0), "heat")
        flat = result.flat
        lo, hi = 0.10 * flat.energy_kwh, 0.40 * flat.energy_kwh
        assert lo < flat.cost < hi

    def test_summary_carries_cost(self):
        forecast = priced_forecast(COLD_DAY, peak)
        summary = self.planner().plan(66.5, forecast, (66.0, 70.0), "heat").summary()
        assert summary["priced"] is True
        assert summary["flat_cost"] > summary["chosen_cost"] > 0
        assert all(row["cost"] is not None for row in summary["candidates"])
        # Ranked by cost: the chosen plan leads.
        assert summary["candidates"][0]["chosen"] is True


class TestOptimizerCost:
    def test_schedule_reports_both_costs(self):
        model = make_model()
        opt = ScheduleOptimizer(model, ThermalSimulator(model))
        schedule = opt.optimize_setpoints(66.5, priced_forecast(COLD_DAY, peak), (66.0, 70.0), "heat")
        assert schedule.baseline_cost is not None and schedule.optimized_cost is not None
        assert schedule.optimized_cost < schedule.baseline_cost
        assert schedule.planner["priced"] is True

    def test_flat_price_reports_no_cost(self):
        model = make_model()
        opt = ScheduleOptimizer(model, ThermalSimulator(model))
        schedule = opt.optimize_setpoints(66.5, priced_forecast(COLD_DAY, lambda i: 0.18), (66.0, 70.0), "heat")
        assert schedule.baseline_cost is None and schedule.optimized_cost is None
        assert schedule.plan_label == "flat"

    def test_switch_on_the_optimizer_turns_shifting_off(self):
        model = make_model()
        opt = ScheduleOptimizer(model, ThermalSimulator(model))
        opt.price_shifting = False
        schedule = opt.optimize_setpoints(66.5, priced_forecast(COLD_DAY, peak), (66.0, 70.0), "heat")
        assert schedule.plan_label == "flat"
