"""v0.5.4: twin reference changes re-simulate stored days."""

from __future__ import annotations

import asyncio

from test_coordinator_twin import _Stub
from test_twin_ledger import _synthetic_inputs

from custom_components.heatpump_optimizer.learning.twin_ledger import TwinLedger


async def _exec(fn, *args):
    return fn(*args)


def _ledger():
    led = TwinLedger("UTC", 40.0, -80.0)
    days = _synthetic_inputs(40)
    led.fit.add_days(days[:30])
    for d in days[30:36]:
        led.close_day(d, rated_heat=3000, rated_cool=3000, ref_heat=72.0)
    return led, days


class TestResimulateReference:
    def test_days_without_inputs_are_flagged_and_unflagged(self):
        led, days = _ledger()
        gone = days[31].date
        del led.inputs[gone]
        led.resimulate_reference(None, 65.0, 72.0)
        assert led.records[gone]["stale_reference"] is True
        assert "stale_reference" not in led.records[days[33].date]
        # Going back to the reference the day was computed with clears the flag
        led.resimulate_reference(None, 72.0, 72.0)
        assert "stale_reference" not in led.records[gone]

    def test_savings_skip_stale_days(self):
        stub = _Stub(10.0)
        recs = stub.twin_ledger.records
        for day in sorted(recs)[:10]:
            recs[day]["stale_reference"] = True
        arms = stub.twin_ledger.arm_stats()
        assert arms["reference"]["days"] == 20
        assert arms["plan"]["days"] == 30


class TestStartupResimulation:
    def test_reference_change_reruns_live_days(self):
        stub = _Stub(10.0)
        led, days = _ledger()
        stub.twin_ledger = led
        stub.hass.async_add_executor_job = _exec
        before = led.records[days[33].date]["arms"]["reference"]["heat_h"]
        stub.entry.options = {"twin_reference_heat_f": 65}
        asyncio.run(stub.async_resimulate_twin_reference())
        rec = led.records[days[33].date]
        assert rec["ref"] == [65.0, 72.0]
        assert rec["arms"]["reference"]["heat_h"] < before

    def test_unchanged_reference_does_nothing(self):
        stub = _Stub(10.0)
        stub.hass.async_add_executor_job = None  # would raise if called
        asyncio.run(stub.async_resimulate_twin_reference())

    def test_imported_days_are_flagged(self):
        stub = _Stub(10.0)
        stub.hass.async_add_executor_job = _exec
        day = sorted(stub.twin_ledger.records)[0]
        stub.twin_ledger.records[day]["source"] = "import"
        stub.entry.options = {"twin_reference_heat_f": 65}
        asyncio.run(stub.async_resimulate_twin_reference())
        # The stub's days carry no inputs, so every one is left stale
        assert all(r.get("stale_reference") for r in stub.twin_ledger.records.values())
        assert stub.twin_ledger.arm_stats().get("reference") is None
        # Imported days never enter the savings window
        assert stub.twin_ledger.arm_stats()["plan"]["days"] == 29


class TestTodayReference:
    def test_today_uses_configured_reference(self):
        from datetime import UTC, datetime, timedelta

        led = TwinLedger("UTC", 40.0, -80.0)
        days = _synthetic_inputs(45)
        led.fit.add_days(days[:30])
        for d in days[30:45]:
            led.close_day(d, rated_heat=3000, rated_cool=3000)
        now = datetime.fromisoformat(days[-1].date).replace(tzinfo=UTC) + timedelta(days=1)
        for i in range(120):
            led.record_cycle(
                now + timedelta(minutes=5 * i),
                indoor_temp=62.0,
                outdoor_temp=30.0,
                hvac_mode="heat",
                target_temp=62.0,
                hvac_action="heating" if i % 3 == 0 else "idle",
            )
        at = now + timedelta(hours=9)
        warm = led.today(at, ref_heat=72.0)["record"]["arms"]["reference"]["heat_h"]
        cool = led.today(at, ref_heat=65.0)["record"]["arms"]["reference"]["heat_h"]
        assert cool < warm
        labels = {a["key"]: a for a in led.payload(at, ref_heat=65.0)["today"]["arms"]}
        assert labels["reference"]["label"] == "Holding 65 F"


def _closed_before_fit():
    """Six live days closed while the fit was empty, then a history import."""
    led = TwinLedger("UTC", 40.0, -80.0)
    days = _synthetic_inputs(40)
    for d in days[30:36]:
        led.close_day(d, rated_heat=3000, rated_cool=3000, watt_sums={"heat_h": 2.0, "heat_wh": 9000.0})
    led.fit.add_days(days[:30])
    return led, days


class TestSimulatePending:
    def test_stored_days_are_simulated_once_the_fit_is_ready(self):
        led, days = _closed_before_fit()
        assert not any(r["simulated"] for r in led.records.values())
        assert led.pending_dates() == [d.date for d in days[30:36]]
        fit_before = led.fit.to_dict()
        watts_before = {d: led.records[d]["watts"] for d in led.records}
        done = led.simulate_pending(None, 65.0, 72.0)
        assert done == [d.date for d in days[30:36]]
        assert all(led.records[d]["simulated"] for d in done)
        # The first day starts cold; the rest continue from it
        assert led.records[done[0]]["warmup"] is True
        assert led.records[done[1]]["warmup"] is False
        assert led.records[done[2]]["ref"] == [65.0, 72.0]
        # Closing already folded these days into the fit
        assert led.fit.to_dict() == fit_before
        # Watts and metered sums survive
        assert led.records[done[2]]["metered"] == {"heat_h": 2.0, "heat_wh": 9000.0}
        assert all(led.records[d]["watts"] == watts_before[d] for d in done)
        assert led.pending_dates() == []

    def test_imported_days_are_left_alone(self):
        led, days = _closed_before_fit()
        first = days[30].date
        led.records[first]["source"] = "import"
        assert first not in led.simulate_pending()

    def test_startup_runs_it(self):
        stub = _Stub(10.0)
        led, days = _closed_before_fit()
        stub.twin_ledger = led
        stub.hass.async_add_executor_job = _exec
        stub.entry.options = {"twin_reference_heat_f": 72}
        asyncio.run(stub.async_resimulate_twin_reference())
        assert all(led.records[d.date]["simulated"] for d in days[30:36])
