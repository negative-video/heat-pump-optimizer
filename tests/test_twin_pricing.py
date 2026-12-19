"""The twin as the savings story: hourly prices, carbon, both degree directions, lifetime."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from custom_components.heatpump_optimizer.engine.twin import (
    DayInputs,
    Watts,
    hourly_kwh,
    setback_schedule,
    warmer_schedule,
    weighted_mean,
)
from custom_components.heatpump_optimizer.learning import twin_ledger as tl
from custom_components.heatpump_optimizer.learning.twin_ledger import TwinLedger
from tests.test_twin_ledger import _synthetic_inputs


class TestWeighting:
    def test_price_follows_the_hours_energy_was_used(self):
        # All the energy at the expensive hour: the weighted price is that hour's.
        assert weighted_mean([0.10, 0.40], [0.0, 2.0]) == pytest.approx(0.40)
        assert weighted_mean([0.10, 0.40], [1.0, 1.0]) == pytest.approx(0.25)

    def test_unknown_hours_take_the_known_mean(self):
        assert weighted_mean([None, 0.30], [1.0, 1.0]) == pytest.approx(0.30)
        assert weighted_mean([None, None], [1.0, 1.0]) is None

    def test_hourly_energy(self):
        watts = Watts(heat=3000.0, cool=2400.0, aux=10000.0)
        kwh = hourly_kwh([60.0, 30.0], [0.0, 0.0], [0.0, 30.0], watts)
        assert kwh == pytest.approx([3.0, 1.5 + 5.0])


def _day(setpoints, heat_h=10.0, cool_h=0.0):
    return DayInputs(
        date="2026-01-15",
        start_utc="2026-01-15T00:00:00+00:00",
        hours=24,
        outdoor=[30.0] * 24,
        cloud=[None] * 24,
        sun_up=[None] * 24,
        indoor_start=66.0,
        indoor=[66.0] * 24,
        setpoints=setpoints,
        plan=[],
        heat_min=[heat_h * 60 / 24] * 24,
        cool_min=[cool_h * 60 / 24] * 24,
        aux_min=[0.0] * 24,
        aux_runs=[],
    )


class TestShiftedSchedules:
    def test_comfort_and_setback_move_opposite_ways(self):
        day = _day([[0, "heat", 66.0, None]])
        assert warmer_schedule(day)[0][2] == pytest.approx(67.0)
        assert setback_schedule(day)[0][2] == pytest.approx(65.0)
        cool = _day([[0, "cool", None, 76.0]], heat_h=0.0, cool_h=5.0)
        assert warmer_schedule(cool)[0][3] == pytest.approx(75.0)
        assert setback_schedule(cool)[0][3] == pytest.approx(77.0)

    def test_one_degree_celsius(self):
        day = _day([[0, "heat", 66.0, None]])
        assert warmer_schedule(day, 1.8)[0][2] == pytest.approx(67.8)

    def test_auto_mode_keeps_its_gap(self):
        # heat 70 / cool 73: a degree more comfort would leave a 1 F gap.
        heating = _day([[0, "heat_cool", 70.0, 73.0]])
        row = warmer_schedule(heating)[0]
        assert row[2] == pytest.approx(71.0)  # the side that matters moves
        assert row[3] - row[2] >= 2.0
        cooling = _day([[0, "heat_cool", 70.0, 73.0]], heat_h=0.0, cool_h=5.0)
        row = warmer_schedule(cooling)[0]
        assert row[3] == pytest.approx(72.0)
        assert row[3] - row[2] >= 2.0


def _priced_ledger(n=45, price=None, co2=None):
    led = TwinLedger("UTC", 40.0, -80.0)
    days = _synthetic_inputs(n)
    if price is not None or co2 is not None:
        days = [replace(d, price=price or [None] * 24, co2=co2 or [None] * 24) for d in days]
    led.fit.add_days(days[:30])
    for d in days[30:]:
        led.close_day(d, rated_heat=3000, rated_cool=3000)
    return led


def _trust(monkeypatch):
    real = tl.accuracy

    def trusted(recs):
        out = real(recs)
        return {**out, "grade": "good", "gain": 1.0}

    monkeypatch.setattr(tl, "accuracy", trusted)


class TestPricedArms:
    def test_records_carry_hourly_weighted_prices(self):
        led = _priced_ledger(price=[0.10] * 12 + [0.30] * 12, co2=[400.0] * 24)
        rec = led.records[max(led.records)]
        assert rec["actual"]["price_w"] is not None
        assert 0.10 <= rec["arms"]["replay"]["price_w"] <= 0.30
        assert rec["arms"]["warmer"]["co2_w"] == pytest.approx(400.0)

    def test_deltas_in_money_and_carbon(self, monkeypatch):
        _trust(monkeypatch)
        led = _priced_ledger(price=[0.20] * 24, co2=[500.0] * 24)
        stats = led.arm_stats()
        ref = stats["reference"]
        # A flat price and intensity: money and grams are the kWh difference times them.
        assert ref["delta_cost"] == pytest.approx(ref["delta_kwh"] * 0.20, rel=1e-3)
        assert ref["delta_co2_g"] == pytest.approx(ref["delta_kwh"] * 500.0, rel=1e-3)

    def test_days_without_prices_use_the_fallback(self, monkeypatch):
        _trust(monkeypatch)
        led = _priced_ledger()
        stats = led.arm_stats(price=0.15, co2=None)
        ref = stats["reference"]
        assert ref["delta_cost"] == pytest.approx(ref["delta_kwh"] * 0.15, rel=1e-3)
        assert ref["delta_co2_g"] is None


class TestDegreeBothWays:
    def test_heating_season_signs(self, monkeypatch):
        _trust(monkeypatch)
        led = _priced_ledger(n=60, price=[0.20] * 24, co2=[450.0] * 24)
        out = sum(r["actual"]["out"] for r in led.window()) / len(led.window())
        deg = led.degree(out)
        assert deg["season"] == "heat"
        assert deg["up"]["today_kwh"] > 0  # a degree warmer costs
        assert deg["down"]["today_kwh"] > 0  # a degree cooler saves
        assert deg["up"]["today_cost"] == pytest.approx(deg["up"]["today_kwh"] * 0.20, rel=0.05)
        assert deg["down"]["today_co2_g"] > 0
        assert deg["today_kwh"] == deg["up"]["today_kwh"]  # the names the panel reads

    def test_payload_carries_both(self, monkeypatch):
        _trust(monkeypatch)
        led = _priced_ledger(n=60)
        now = datetime(2026, 3, 2, tzinfo=UTC)
        p = led.payload(now, rate=0.2, co2=400.0, today_outdoor=30.0)
        assert set(p["degree"]) >= {"up", "down"}
        assert p["lifetime"] is not None


class TestTypicalPerSeason:
    def test_kept_when_the_fresh_one_cannot_be_built(self):
        led = TwinLedger("UTC")
        days = _synthetic_inputs(20)
        for d in days:
            led.inputs[d.date] = d
        later = replace(days[-1], date="2026-06-01", controlled=1.0)
        typical = led._typical_for(days[-1])
        assert typical is not None and "heat" in led.typical
        # Months later nothing uncontrolled is recent: the kept one stands in.
        assert led._typical_for(later) == typical

    def test_survives_persistence(self):
        led = TwinLedger("UTC")
        led.typical = {"heat": {"weekday": [], "weekend": []}}
        led.degree_step = 1.8
        again = TwinLedger.from_dict(led.to_dict(), "UTC")
        assert again.typical == led.typical
        assert again.degree_step == 1.8


class TestLifetime:
    def test_none_until_trusted(self, monkeypatch):
        real = tl.accuracy
        monkeypatch.setattr(tl, "accuracy", lambda recs: {**real(recs), "grade": "poor"})
        assert _priced_ledger().lifetime() is None

    def test_sums_controlled_days(self, monkeypatch):
        _trust(monkeypatch)
        led = TwinLedger("UTC", 40.0, -80.0)
        days = _synthetic_inputs(60)
        led.fit.add_days(days[:30])
        for d in days[30:45]:
            led.close_day(d, rated_heat=3000, rated_cool=3000)  # builds the typical schedule
        for d in days[45:]:
            led.close_day(replace(d, controlled=1.0, price=[0.2] * 24), rated_heat=3000, rated_cool=3000)
        life = led.lifetime(price=0.2)
        assert life["days"] > 0
        assert life["since"] >= days[45].date
        assert life["cost"] == pytest.approx(life["kwh"] * 0.2, rel=1e-2)


def test_full_day_outdoor_mean_combines_past_and_forecast():
    from types import SimpleNamespace

    from custom_components.heatpump_optimizer.coordinator_twin import TwinMixin

    class _T(TwinMixin):
        pass

    t = _T()
    t.twin_ledger = TwinLedger("UTC")
    now = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)
    start = now.replace(hour=0)
    for i in range(int((now - start).total_seconds() // 300)):
        t.twin_ledger.record_cycle(
            start + timedelta(minutes=5 * i), indoor_temp=66.0, outdoor_temp=20.0, hvac_mode="heat"
        )
    forecast = [
        SimpleNamespace(time=now + timedelta(hours=h), outdoor_temp=40.0) for h in range(1, 24 - now.hour)
    ]
    t.strategic = SimpleNamespace(forecast_snapshot=forecast)
    mean = t._twin_today_outdoor()
    if now.hour in (0, 23):
        assert mean is not None
    else:
        assert 20.0 < mean < 40.0
