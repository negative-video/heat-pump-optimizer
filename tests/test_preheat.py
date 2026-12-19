"""Early start before a scheduled step ("smart recovery").

A thermostat running its own program starts ahead of a step toward comfort
while the setpoint it reports stays put. The simulated thermostat does the
same when asked to, and the twin learns from the day records whether the
real one does.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from custom_components.heatpump_optimizer.engine.data_types import ForecastPoint, ScheduleEntry
from custom_components.heatpump_optimizer.engine.performance_model import PerformanceModel
from custom_components.heatpump_optimizer.engine.thermal_simulator import ThermalSimulator
from custom_components.heatpump_optimizer.engine.twin import (
    DayInputs,
    comfort_steps,
    learn_preheat,
    preheat_evidence,
    run_continuous,
)
from custom_components.heatpump_optimizer.learning.twin_ledger import TwinLedger

T0 = datetime(2026, 1, 15, tzinfo=UTC)
STEP_AT = T0 + timedelta(hours=6, minutes=30)


def _model() -> PerformanceModel:
    return PerformanceModel.from_defaults()


def _forecast(outdoor: float = 30.0, hours: int = 13) -> list[ForecastPoint]:
    return [ForecastPoint(time=T0 + timedelta(hours=h), outdoor_temp=outdoor) for h in range(hours)]


def _heat_schedule(low: float = 59.0, high: float = 63.0, dual: bool = False) -> list[ScheduleEntry]:
    end = T0 + timedelta(hours=12)
    if dual:
        return [
            ScheduleEntry(T0, STEP_AT, low, "heat", target_temp_low=low, target_temp_high=75.0),
            ScheduleEntry(STEP_AT, end, high, "heat", target_temp_low=high, target_temp_high=75.0),
        ]
    return [ScheduleEntry(T0, STEP_AT, low, "heat"), ScheduleEntry(STEP_AT, end, high, "heat")]


def _first_run_above(points, floor: float):
    """Time of the first step the system runs with the house above ``floor``."""
    return next((p.time for p in points if p.hvac_running and p.indoor_temp > floor), None)


def _temp_at(points, when: datetime) -> float:
    return next(p.indoor_temp for p in points if p.time >= when)


class TestSimulatedThermostat:
    def test_off_by_default_waits_for_the_step(self):
        points = ThermalSimulator(_model()).simulate(60.0, _forecast(), _heat_schedule())
        assert _first_run_above(points, 59.6) >= STEP_AT

    def test_starts_early_and_arrives_by_the_step(self):
        model = _model()
        plain = ThermalSimulator(model).simulate(60.0, _forecast(), _heat_schedule())
        early = ThermalSimulator(model, preheat=True).simulate(60.0, _forecast(), _heat_schedule())
        started = _first_run_above(early, 59.6)
        assert started is not None and started < STEP_AT
        # The house is at the new setpoint, less the thermostat's own swing, when the step comes.
        assert _temp_at(early, STEP_AT) >= 63.0 - model.heat_differential
        assert _temp_at(early, STEP_AT) > _temp_at(plain, STEP_AT) + 1.0

    def test_colder_weather_starts_earlier(self):
        model = _model()
        mild = ThermalSimulator(model, preheat=True).simulate(60.0, _forecast(45.0), _heat_schedule())
        cold = ThermalSimulator(model, preheat=True).simulate(60.0, _forecast(15.0), _heat_schedule())
        assert _first_run_above(cold, 59.6) < _first_run_above(mild, 59.6)

    def test_starts_no_earlier_than_the_thermostat_is_seen_to(self):
        """Its own early starts set the limit: a slow cold morning then arrives short."""
        model = _model()
        free = ThermalSimulator(model, preheat=True).simulate(60.0, _forecast(15.0), _heat_schedule())
        model.reading = {"lead_min": 90}
        capped = ThermalSimulator(model, preheat=True).simulate(60.0, _forecast(15.0), _heat_schedule())
        assert STEP_AT - _first_run_above(free, 59.6) > timedelta(minutes=90)
        assert STEP_AT - _first_run_above(capped, 59.6) <= timedelta(minutes=90)
        assert _temp_at(capped, STEP_AT) < _temp_at(free, STEP_AT) - 0.5

    def test_dual_setpoint_schedule_starts_early_too(self):
        points = ThermalSimulator(_model(), preheat=True).simulate(60.0, _forecast(), _heat_schedule(dual=True))
        assert _first_run_above(points, 59.6) < STEP_AT

    def test_house_already_there_does_not_start(self):
        points = ThermalSimulator(_model(), preheat=True).simulate(66.0, _forecast(55.0), _heat_schedule())
        assert not any(p.hvac_running for p in points if p.time < STEP_AT)

    def test_no_strips_before_the_step(self):
        """An early start is the compressor's: strips are judged against the setpoint in force."""
        model = _model()
        model.aux_rule = {"runtime_min": 30.0, "lockout_f": 35.0}
        points = ThermalSimulator(model, preheat=True).simulate(60.0, _forecast(20.0), _heat_schedule())
        before = [p for p in points if p.time < STEP_AT]
        assert sum(p.hvac_running for p in before) * 5 > 60  # well past the strip rule's 30 minutes
        assert not any(p.aux_running for p in before if p.indoor_temp >= 59.0)

    def test_small_step_is_not_started_early(self):
        points = ThermalSimulator(_model(), preheat=True).simulate(60.4, _forecast(), _heat_schedule(60.0, 61.0))
        assert _first_run_above(points, 60.6) >= STEP_AT

    def test_cooling_starts_early(self):
        end = T0 + timedelta(hours=12)
        schedule = [ScheduleEntry(T0, STEP_AT, 80.0, "cool"), ScheduleEntry(STEP_AT, end, 74.0, "cool")]
        points = ThermalSimulator(_model(), preheat=True).simulate(78.0, _forecast(90.0), schedule)
        started = next((p.time for p in points if p.hvac_running and p.indoor_temp < 79.4), None)
        assert started is not None and started < STEP_AT

    def test_passive_run_is_untouched(self):
        model = _model()
        a = ThermalSimulator(model).simulate(60.0, _forecast(), _heat_schedule(), passive_only=True)
        b = ThermalSimulator(model, preheat=True).simulate(60.0, _forecast(), _heat_schedule(), passive_only=True)
        assert [p.indoor_temp for p in a] == [p.indoor_temp for p in b]


# ── Learning it from the day records ───────────────────────────────


def _day(day: str, heat_min: list[float], indoor: list[float], controlled: float = 0.0, setpoints=None) -> DayInputs:
    d = date.fromisoformat(day)
    return DayInputs(
        date=day,
        start_utc=datetime(d.year, d.month, d.day, tzinfo=UTC).isoformat(),
        hours=24,
        outdoor=[30.0] * 24,
        cloud=[None] * 24,
        sun_up=[None] * 24,
        indoor_start=indoor[0],
        indoor=indoor,
        setpoints=setpoints or [[0, "heat_cool", 59.0, 75.0], [390, "heat_cool", 63.0, 75.0]],
        plan=[],
        heat_min=heat_min,
        cool_min=[0.0] * 24,
        aux_min=[0.0] * 24,
        aux_runs=[],
        controlled=controlled,
        covered_min=1440.0,
    )


def _early_day(day: str, **kw) -> DayInputs:
    """Heat from 04:30 against a 59 setpoint, the house at 62 by the 06:30 step."""
    heat = [0.0] * 24
    heat[4], heat[5], heat[6] = 30.0, 60.0, 35.0
    indoor = [59.5] * 4 + [59.8, 60.8, 62.4] + [63.0] * 17
    return _day(day, heat, indoor, **kw)


def _late_day(day: str) -> DayInputs:
    """Idle until the 06:30 step, then a long run."""
    heat = [0.0] * 24
    heat[6], heat[7], heat[8] = 30.0, 60.0, 60.0
    indoor = [59.5] * 6 + [59.9, 61.0, 62.5] + [63.0] * 15
    return _day(day, heat, indoor)


def _holding_day(day: str) -> DayInputs:
    """Running before the step only to hold the old setpoint on a cold night."""
    heat = [0.0] * 24
    heat[4], heat[5], heat[6] = 40.0, 60.0, 60.0
    indoor = [58.5] * 6 + [58.7, 60.0, 61.5] + [63.0] * 15
    return _day(day, heat, indoor)


class TestEvidence:
    def test_comfort_steps_finds_heat_rises_and_cool_drops(self):
        rows = [[0, "heat_cool", 59.0, 80.0], [390, "heat_cool", 63.0, 74.0], [1320, "heat_cool", 59.0, 80.0]]
        assert comfort_steps(rows) == [(390.0, "heat", 59.0, 63.0), (390.0, "cool", 80.0, 74.0)]

    def test_ramp_of_small_rises_is_not_a_step(self):
        rows = [[0, "heat", 59.0, None]] + [[300 + 5 * i, "heat", 59.0 + 0.5 * (i + 1), None] for i in range(8)]
        assert comfort_steps(rows) == []

    def test_early_start_is_seen(self):
        assert preheat_evidence(_early_day("2026-01-10")) == [True]

    def test_idle_until_the_step_is_seen(self):
        assert preheat_evidence(_late_day("2026-01-10")) == [False]

    def test_holding_the_old_setpoint_says_nothing(self):
        assert preheat_evidence(_holding_day("2026-01-10")) == []

    def test_house_already_warm_says_nothing(self):
        assert preheat_evidence(_day("2026-01-10", [0.0] * 24, [65.0] * 24)) == []


class TestLearn:
    def test_needs_a_few_early_starts(self):
        assert not learn_preheat([_early_day("2026-01-10"), _early_day("2026-01-11")])
        assert learn_preheat([_early_day(f"2026-01-{10 + i}") for i in range(3)])

    def test_a_thermostat_that_waits_is_left_alone(self):
        assert not learn_preheat([_late_day(f"2026-01-{10 + i}") for i in range(10)])

    def test_recent_days_decide(self):
        old = [_late_day(f"2025-12-{10 + i}") for i in range(14)]
        new = [_early_day(f"2026-01-{10 + i}") for i in range(14)]
        assert learn_preheat(old + new)
        assert not learn_preheat(
            [_early_day(f"2025-12-{10 + i}") for i in range(14)] + [_late_day(f"2026-01-{10 + i}") for i in range(14)]
        )

    def test_days_the_optimizer_wrote_setpoints_do_not_count(self):
        assert not learn_preheat([_early_day(f"2026-01-{10 + i}", controlled=1.0) for i in range(5)])


# ── The twin ───────────────────────────────────────────────────────


class TestTwinRun:
    def test_replay_runs_earlier_with_the_early_start(self):
        day = _late_day("2026-01-15")
        plain = run_continuous(_model(), [day])[0]["results"]["replay"]
        early = run_continuous(_model(), [day], preheat=True)[0]["results"]["replay"]
        assert sum(early.heat_min_hourly[:6]) > sum(plain.heat_min_hourly[:6])
        assert early.indoor_hourly[6] > plain.indoor_hourly[6]

    def test_plan_arm_is_not_started_early(self):
        day = _late_day("2026-01-15")
        day.plan = [[0, "heat", 59.0, None], [390, "heat", 63.0, None]]
        plain = run_continuous(_model(), [day], arms=("replay", "plan"))[0]["results"]["plan"]
        early = run_continuous(_model(), [day], arms=("replay", "plan"), preheat=True)[0]["results"]["plan"]
        assert early.heat_min_hourly == plain.heat_min_hourly


class TestLedger:
    def test_learns_from_its_days(self):
        led = TwinLedger("UTC", 40.0, -80.0)
        assert led.preheat is False
        for i in range(4):
            d = _early_day(f"2026-01-{10 + i}")
            led.inputs[d.date] = d
        assert led.preheat is True

    def test_days_run_before_it_was_learned_are_run_again(self):
        led = TwinLedger("UTC", 40.0, -80.0)
        for i in range(4):
            d = _early_day(f"2026-01-{10 + i}")
            led.inputs[d.date] = d
            led.records[d.date] = {"date": d.date, "source": "live", "simulated": True, "arms": {}}
        assert led.pending_dates() == sorted(led.inputs)
        for rec in led.records.values():
            rec["preheat"] = True
            rec["rule"] = led._rule_signature()
        assert led.pending_dates() == []

    def test_imported_days_are_never_pending(self):
        led = TwinLedger("UTC", 40.0, -80.0)
        for i in range(4):
            d = _early_day(f"2026-01-{10 + i}")
            led.inputs[d.date] = d
            led.records[d.date] = {"date": d.date, "source": "import", "simulated": True, "arms": {}}
        assert led.pending_dates() == []
