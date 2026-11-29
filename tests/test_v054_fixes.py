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
