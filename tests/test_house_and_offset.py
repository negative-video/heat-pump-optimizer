"""H + b in the simulators, the twin and the Beestat import.

A simulated thermostat runs while H + b(t) is on the wrong side of its
setpoint; the physics runs on H. The twin keeps each day's hourly b, and an
import rebuilds H from the export's room sensor columns.
"""

from __future__ import annotations

import io
from datetime import UTC, date, datetime, timedelta

import pytest

from custom_components.heatpump_optimizer.engine.data_types import ForecastPoint, ScheduleEntry
from custom_components.heatpump_optimizer.engine.performance_model import PerformanceModel
from custom_components.heatpump_optimizer.engine.thermal_simulator import ThermalSimulator
from custom_components.heatpump_optimizer.engine.twin import DayInputs, parse_beestat_csv, run_scenario
from custom_components.heatpump_optimizer.learning.twin_ledger import TwinLedger

T0 = datetime(2026, 1, 15, 0, 0, tzinfo=UTC)


def _forecast(hours=6, outdoor=30.0):
    return [ForecastPoint(time=T0 + timedelta(hours=h), outdoor_temp=outdoor) for h in range(hours + 1)]


def _hold(setpoint, hours=6):
    return [
        ScheduleEntry(start_time=T0, end_time=T0 + timedelta(hours=hours), target_temp=setpoint, mode="heat")
    ]


class TestSimulatorOffset:
    def test_no_offset_is_unchanged(self):
        sim = ThermalSimulator(PerformanceModel.from_defaults())
        points = sim.simulate(64.0, _forecast(), _hold(66.0))
        assert points[0].indoor_temp == pytest.approx(64.0)
        assert points[0].house_temp == pytest.approx(64.0)

    def test_a_thermostat_reading_warm_starts_later_and_holds_the_house_lower(self):
        model = PerformanceModel.from_defaults()
        plain = ThermalSimulator(model).simulate(64.0, _forecast(), _hold(66.0))
        # This thermostat reads 2 F above the house: holding 66 on its display
        # holds the house near 64.
        warm = ThermalSimulator(model, offset=lambda _t: 2.0).simulate(64.0, _forecast(), _hold(66.0))
        assert warm[0].indoor_temp == pytest.approx(64.0)  # in on the thermostat's scale
        assert warm[0].house_temp == pytest.approx(62.0)
        assert warm[-1].house_temp < plain[-1].house_temp - 1.0
        # And both thermostats settle on their setpoint as they see it.
        assert abs(warm[-1].indoor_temp - 66.0) < 1.0
        assert abs(plain[-1].indoor_temp - 66.0) < 1.0


def _day(offset):
    hours = 24
    return DayInputs(
        date="2026-01-15",
        start_utc=T0.isoformat(),
        hours=hours,
        outdoor=[30.0] * hours,
        cloud=[None] * hours,
        sun_up=[None] * hours,
        indoor_start=62.0,
        indoor=[62.0] * hours,
        setpoints=[[0, "heat", 64.0, None]],
        plan=[],
        heat_min=[20.0] * hours,
        cool_min=[0.0] * hours,
        aux_min=[0.0] * hours,
        aux_runs=[],
        offset=offset,
    )


class TestTwinDayOffset:
    def test_offset_interpolates_between_hours(self):
        day = _day([0.0] * 12 + [2.0] * 12)
        at = day.offset_at()
        assert at(T0 + timedelta(hours=5, minutes=30)) == pytest.approx(0.0)
        assert at(T0 + timedelta(hours=12)) == pytest.approx(1.0)
        assert at(T0 + timedelta(hours=18)) == pytest.approx(2.0)

    def test_unknown_offset_is_zero(self):
        assert _day([None] * 24).offset_at()(T0) == 0.0

    def test_observed_indoor_adds_the_offset(self):
        assert _day([1.5] * 24).observed_indoor()[0] == pytest.approx(63.5)

    def test_a_warm_reading_thermostat_runs_less(self):
        model = PerformanceModel.from_defaults()
        sched = [[0, "heat", 64.0, None]]
        plain = run_scenario(model, _day([0.0] * 24), sched, 62.0)
        warm = run_scenario(model, _day([2.0] * 24), sched, 62.0)
        assert warm.heat_h < plain.heat_h
        # end_temp is H, carried to the next day as the house.
        assert warm.end_temp < plain.end_temp


HEADER = (
    'Timestamp,"Compressor 1","Compressor 2","Compressor Mode","Auxiliary Heat 1","Auxiliary Heat 2",Fan,'
    '"System Mode","Indoor Temperature","Outdoor Temperature",Climate,"Setpoint Cool","Setpoint Heat"'
)


def _export(rows_for, *, rooms=None, days=1):
    header = HEADER + "".join(f',"{name} - Temperature"' for name in rooms or [])
    lines = [header]
    start = datetime(2025, 1, 5)
    for i in range(288 * days):
        ts = (start + timedelta(minutes=5 * i)).strftime("%Y-%m-%d %H:%M:%S")
        lines.append(f'"{ts}",' + rows_for(i))
    return io.StringIO("\n".join(lines))


class TestBeestatImport:
    def test_room_columns_make_the_house_and_the_blend_the_offset(self):
        # Blended reading 66 by night (bedroom), 64 by day; rooms 64 and 63.
        def row(i):
            blended = 66.0 if i < 72 else 64.0
            return f"0,0,heat,0,0,0,heat,{blended},30.0,Home,74,64,64.0,63.0"

        [day] = parse_beestat_csv(_export(row, rooms=["Bedroom", "Office"]), "UTC")
        assert day.signal == "house"
        assert day.indoor[3] == pytest.approx(63.5)
        assert day.offset[3] == pytest.approx(2.5)
        assert day.offset[12] == pytest.approx(0.5)

    def test_without_room_columns_the_day_is_thermostat_only(self):
        [day] = parse_beestat_csv(_export(lambda i: "0,0,heat,0,0,0,heat,65.0,30.0,Home,74,64"), "UTC")
        assert day.signal == "thermostat"
        assert day.indoor[0] == pytest.approx(65.0)

    def test_second_stage_runtime_is_added(self):
        # 120 s stage 1 only plus 180 s stage 2 in each row: 5 full minutes.
        [day] = parse_beestat_csv(_export(lambda i: "120,180,heat,60,30,0,heat,65.0,20.0,Home,74,64"), "UTC")
        assert day.heat_min[0] == pytest.approx(60.0)
        assert day.aux_min[0] == pytest.approx(18.0)

    def test_emergency_heat_holds_the_heat_setpoint(self):
        [day] = parse_beestat_csv(_export(lambda i: "0,0,heat,300,0,0,auxiliary_heat,65.0,20.0,Home,74,64"), "UTC")
        assert day.setpoints[0][1] == "heat"
        assert day.setpoints[0][2] == pytest.approx(64.0)

    def test_celsius_export_is_converted(self):
        [day] = parse_beestat_csv(_export(lambda i: "0,0,heat,0,0,0,heat,18.0,0.0,Home,24,18,18.0"), "UTC")
        # Without the header for a room column the extra cell is ignored.
        assert day.indoor[0] == pytest.approx(64.4)
        assert day.outdoor[0] == pytest.approx(32.0)
        assert day.setpoints[0][2] == pytest.approx(64.4)


class TestLedgerReset:
    def test_version_one_ledger_starts_over(self):
        ledger = TwinLedger.from_dict({"version": 1, "records": {"2026-01-01": {"source": "live"}}}, "UTC")
        assert ledger.records == {}

    def test_current_version_is_kept(self):
        data = TwinLedger("UTC").to_dict()
        data["records"] = {"2026-01-01": {"source": "live"}}
        assert "2026-01-01" in TwinLedger.from_dict(data, "UTC").records

    def test_live_day_keeps_its_hourly_offset(self):
        ledger = TwinLedger("UTC")
        finished = None
        for i in range(288 + 1):
            res = ledger.record_cycle(
                T0 + timedelta(minutes=5 * i),
                indoor_temp=62.0,
                offset=1.25,
                outdoor_temp=30.0,
                hvac_mode="heat",
                target_temp=64.0,
                hvac_action="idle",
            )
            if res is not None:
                finished = res[0]
        assert finished is not None and finished.date == date(2026, 1, 15).isoformat()
        assert finished.offset[0] == pytest.approx(1.25)
        assert finished.indoor[0] == pytest.approx(62.0)
