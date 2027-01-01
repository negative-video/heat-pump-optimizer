"""The simulated thermostat's strip heat, as a real one stages it.

Strips come in after the compressor has run a while, only when the house is
well short of the setpoint, and stay until it is nearly there. The
thermostat's own thresholds (no strips above, no compressor below) can be
entered and are judged on its own outdoor reading. Cold humid hours frost
the coil and the compressor heats more slowly through them.
"""

from __future__ import annotations

import io
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

from custom_components.heatpump_optimizer.config_flow_helpers import (
    threshold_for_form,
    threshold_from_form,
    uses_celsius,
)
from custom_components.heatpump_optimizer.coordinator_power import PowerFitMixin
from custom_components.heatpump_optimizer.coordinator_twin import TwinMixin
from custom_components.heatpump_optimizer.engine.data_types import ForecastPoint, ScheduleEntry
from custom_components.heatpump_optimizer.engine.performance_model import PerformanceModel
from custom_components.heatpump_optimizer.engine.thermal_simulator import ThermalSimulator
from custom_components.heatpump_optimizer.engine.twin import (
    DayInputs,
    HeatRunTracker,
    StageClock,
    build_forecast,
    parse_beestat_csv,
)
from custom_components.heatpump_optimizer.engine.twin_house import (
    AUX_DEFAULT_RUNTIME_MIN,
    AUX_START_GAP_F,
    FROST_MIN_HOURS,
    TwinFit,
    TwinHouseModel,
    frost_rows,
    learn_aux_rule,
    learn_frost,
    learn_reading,
    thermostat_rule,
)
from custom_components.heatpump_optimizer.learning.twin_ledger import TwinLedger

T0 = datetime(2026, 1, 15, tzinfo=UTC)

# heat +0.5 F/hr with the compressor, +3 more with strips, no drift.
SLOW = [0.5, 0.0, 0, 0, 3.0, 0.0, 0.0, 0, 0, 0, 0, 0]


def _model(beta=SLOW, **kw) -> TwinHouseModel:
    return TwinHouseModel(beta, 270, **kw)


def _forecast(outdoor=25.0, hours=7, humidity=None, night=None) -> list[ForecastPoint]:
    elev = None if night is None else (-10.0 if night else 10.0)
    return [
        ForecastPoint(time=T0 + timedelta(hours=h), outdoor_temp=outdoor, humidity=humidity, sun_elevation=elev)
        for h in range(hours)
    ]


def _hold(target=68.0, hours=6) -> list[ScheduleEntry]:
    return [ScheduleEntry(T0, T0 + timedelta(hours=hours), target, "heat")]


def _run(model, start=64.0, target=68.0, **fc):
    return ThermalSimulator(model).simulate(start, _forecast(**fc), _hold(target))


class TestGap:
    RULE = {"runtime_min": 30.0, "lockout_f": 32.0, "start_gap_f": 1.5}

    def test_strips_come_in_when_the_house_is_well_short(self):
        pts = _run(_model(aux_rule=self.RULE), start=64.0)
        aux = [p.aux_running for p in pts]
        assert aux[:6] == [False] * 6
        assert aux[6]

    def test_no_strips_when_the_house_is_nearly_there(self):
        """Half an hour of compressor and a degree to go: the compressor finishes alone."""
        pts = _run(_model(aux_rule=self.RULE), start=67.0)
        assert not any(p.aux_running for p in pts)
        assert any(p.hvac_running for p in pts[6:])

    def test_strips_stay_until_the_call_for_heat_ends(self):
        """No staging back down: once on, strips run to the setpoint."""
        pts = _run(_model(aux_rule=self.RULE), start=64.0)
        on = [i for i, p in enumerate(pts) if p.aux_running]
        assert on == list(range(on[0], on[-1] + 1))
        assert 68.0 - pts[on[-1]].indoor_temp < 0.3
        assert not pts[on[-1] + 1].aux_running

    def test_a_rule_without_the_gap_behaves_as_before(self):
        pts = _run(_model(aux_rule={"runtime_min": 30.0, "lockout_f": 32.0}), start=67.0)
        assert pts[6].aux_running

    def test_a_big_gap_still_brings_them_in_at_once(self):
        rule = dict(self.RULE, gap_f=3.0)
        pts = _run(_model(aux_rule=rule), start=64.0)
        assert pts[0].aux_running


class TestThermostatOutdoorReading:
    def test_cutoff_is_judged_on_what_the_thermostat_sees_at_night(self):
        """30 F on the sensor is 27 F to the thermostat after dark: under a 28 F cutoff."""
        rule = {"runtime_min": 30.0, "lockout_f": 28.0, "start_gap_f": 1.5, "night_offset_f": 3.0}
        assert any(p.aux_running for p in _run(_model(aux_rule=rule), outdoor=30.0, night=True))

    def test_no_offset_by_day(self):
        rule = {"runtime_min": 30.0, "lockout_f": 28.0, "start_gap_f": 1.5, "night_offset_f": 3.0}
        assert not any(p.aux_running for p in _run(_model(aux_rule=rule), outdoor=30.0, night=False))

    def test_no_offset_when_the_sun_is_unknown(self):
        rule = {"runtime_min": 30.0, "lockout_f": 28.0, "start_gap_f": 1.5, "night_offset_f": 3.0}
        assert not any(p.aux_running for p in _run(_model(aux_rule=rule), outdoor=30.0))


class TestStripsAlone:
    RULE = {"runtime_min": 30.0, "lockout_f": 28.0, "start_gap_f": 1.5, "comp_min_f": 15.0}

    def test_below_the_compressor_minimum_strips_heat_from_the_first_step(self):
        pts = _run(_model(aux_rule=self.RULE), outdoor=10.0)
        assert pts[0].aux_running and pts[0].hvac_running

    def test_the_house_warms_at_the_strips_own_rate(self):
        pts = _run(_model(aux_rule=self.RULE), outdoor=10.0)
        # 3 F/hr from the strips, none of the compressor's 0.5.
        assert abs((pts[12].indoor_temp - pts[0].indoor_temp) - 3.0) < 0.05

    def test_above_it_the_compressor_runs(self):
        pts = _run(_model(aux_rule=self.RULE), outdoor=20.0)
        assert pts[0].hvac_running and not pts[0].aux_running

    def test_only_a_compressor_minimum_keeps_the_usual_strip_staging(self):
        model = PerformanceModel.from_defaults()
        model.aux_rule = {"comp_min_f": 15.0}
        pts = ThermalSimulator(model).simulate(64.0, _forecast(outdoor=10.0), _hold())
        assert pts[0].aux_running

    def test_a_plain_model_gets_a_strips_only_rate(self):
        model = PerformanceModel.from_defaults()
        model.aux_rule = {"comp_min_f": 15.0}
        sim = ThermalSimulator(model)
        both = model.aux_heating_delta(10.0, 64.0)
        comp = model.heating_delta(10.0, 64.0)
        drift = model.passive_drift(10.0, 64.0, solar_condition=None)
        assert abs(sim._aux_only_delta(10.0, 64.0, None) - (drift + both - comp)) < 1e-9


class TestFrostInTheSimulator:
    FROST = {"lo": 28.0, "hi": 38.0, "rh": 75.0, "wet_f": -0.3, "dry_f": 0.1}

    def _rise(self, **fc) -> float:
        pts = _run(_model(frost=self.FROST), **fc)
        return pts[12].indoor_temp - pts[0].indoor_temp

    def test_a_humid_hour_in_the_band_heats_more_slowly(self):
        assert abs(self._rise(outdoor=32.0, humidity=85.0) - 0.2) < 0.02

    def test_a_dry_hour_in_the_band_heats_a_little_faster(self):
        assert abs(self._rise(outdoor=32.0, humidity=50.0) - 0.6) < 0.02

    def test_outside_the_band_nothing_changes(self):
        assert abs(self._rise(outdoor=45.0, humidity=85.0) - 0.5) < 0.02

    def test_without_humidity_nothing_changes(self):
        assert abs(self._rise(outdoor=32.0) - 0.5) < 0.02


class TestThermostatReading:
    """The thermostat's own start band, and what moving air does to its reading during a run."""

    RULE = {"runtime_min": 30.0, "lockout_f": 32.0, "start_gap_f": 1.5}
    # Compressor holds the house level, strips add 3 F/hr, idle loses 1 F/hr.
    LEVEL = [1.0, 0.0, 0, 0, 3.0, 0.0, -1.0, 0, 0, 0, 0, 0]

    def test_starts_at_its_own_gap_and_stops_at_the_setpoint(self):
        model = _model(self.LEVEL, reading={"on_f": 1.0, "off_f": 0.0})
        pts = _run(model, start=67.5, outdoor=45.0)
        first = next(p for p in pts if p.hvac_running)
        assert 68.0 - first.indoor_temp >= 1.0
        plain = _run(_model(self.LEVEL), start=67.5, outdoor=45.0)
        assert plain[0].hvac_running is False and plain[1].hvac_running  # the symmetric half degree

    def test_stops_at_the_setpoint_not_above_it(self):
        model = _model(reading={"on_f": 1.0, "off_f": 0.0})
        pts = _run(model, start=66.0, outdoor=45.0, hours=9)
        assert max(p.indoor_temp for p in pts) <= 68.05

    def test_a_house_one_degree_short_gets_strips_once_the_reading_dips(self):
        """Level with the compressor and a degree short: the dip is what makes it 1.5."""
        dip = {"heat": {"f": [-0.6, 0.0]}}
        sagging = _model(self.LEVEL, aux_rule=self.RULE, reading={"on_f": 1.0, "off_f": 0.0}, air=dip)
        level = _model(self.LEVEL, aux_rule=self.RULE, reading={"on_f": 1.0, "off_f": 0.0})
        assert any(p.aux_running for p in _run(sagging, start=66.9))
        assert not any(p.aux_running for p in _run(level, start=66.9))

    def test_the_forecast_shows_the_dip_and_the_house_does_not(self):
        model = _model(self.LEVEL, reading={"on_f": 1.0, "off_f": 0.0}, air={"heat": {"f": [-0.6, 0.0]}})
        running = [p for p in _run(model, start=66.9, outdoor=45.0) if p.hvac_running][:9]
        assert running[0].indoor_temp == 66.9 and running[-1].indoor_temp < 66.4
        assert all(abs(p.house_temp - 66.9) < 0.01 for p in running)

    def test_no_reading_learned_changes_nothing(self):
        a = _run(_model(aux_rule=self.RULE), start=64.0)
        b = _run(_model(aux_rule=self.RULE, reading=None), start=64.0)
        assert [(p.indoor_temp, p.aux_running) for p in a] == [(p.indoor_temp, p.aux_running) for p in b]


class TestStripRelease:
    RULE = {"runtime_min": 30.0, "lockout_f": 32.0, "start_gap_f": 1.5}

    def test_a_thermostat_seen_to_stage_down_lets_strips_go_early(self):
        held = _run(_model(aux_rule=self.RULE), start=64.0)
        staged = _run(_model(aux_rule=self.RULE, reading={"release_f": 1.0}), start=64.0)
        assert sum(p.aux_running for p in staged) < sum(p.aux_running for p in held)
        last = max(i for i, p in enumerate(staged) if p.aux_running)
        assert 68.0 - staged[last].indoor_temp > 1.0 and staged[last + 1].hvac_running


class TestAsksOnce:
    """A thermostat that decides on strips as its count ends, and not again until the count starts over.

    One house's 20 months: seven strip starts in ten came 30 minutes after
    the compressor started. Past that, a house 1.5 F short at 20 to 33 F
    outside went hours on the compressor alone, unless the setpoint rose. The
    twin brought strips in the moment the gap was reached, and ran 13% too many.
    """

    ONCE = {"runtime_min": 30.0, "lockout_f": 32.0, "start_gap_f": 1.5, "once": True}
    ANY_TIME = {"runtime_min": 30.0, "lockout_f": 32.0, "start_gap_f": 1.5}
    # The compressor alone loses half a degree an hour; strips add 3.
    LOSING = [0.5, 0.0, 0, 0, 3.0, 0.0, -1.0, 0, 0, 0, 0, 0]
    LEVEL = [1.0, 0.0, 0, 0, 3.0, 0.0, -1.0, 0, 0, 0, 0, 0]

    def test_a_house_that_falls_behind_later_in_the_run_gets_no_strips(self):
        """A degree short at the mark, 1.5 short an hour on: asked once, the answer stays no."""
        assert not any(p.aux_running for p in _run(_model(self.LOSING, aux_rule=self.ONCE), start=67.2))
        late = _run(_model(self.LOSING, aux_rule=self.ANY_TIME), start=67.2)
        first = next(i for i, p in enumerate(late) if p.aux_running)
        assert first * 5 > 60  # a thermostat that keeps asking brings them in once the gap is there

    def test_a_house_well_short_at_the_mark_gets_them_then(self):
        pts = _run(_model(self.LOSING, aux_rule=self.ONCE), start=66.0)
        assert next(i for i, p in enumerate(pts) if p.aux_running) * 5 == 30

    def test_a_raised_setpoint_after_a_long_run_brings_them_at_once(self):
        """The morning step after an early start.

        The same house: with the compressor 45 minutes or more into a run when
        the setpoint rose, 18 of 19 strip starts came in that 5-minute row, and
        none 30 minutes after it. On two live mornings the forecast had them
        half an hour late and half as long.
        """
        schedule = [
            ScheduleEntry(T0, T0 + timedelta(hours=2), 66.0, "heat"),
            ScheduleEntry(T0 + timedelta(hours=2), T0 + timedelta(hours=6), 70.0, "heat"),
        ]
        pts = ThermalSimulator(_model(self.LEVEL, aux_rule=self.ONCE)).simulate(65.2, _forecast(), schedule)
        assert pts[0].hvac_running and not any(p.aux_running for p in pts[:24])
        assert next(i for i, p in enumerate(pts) if p.aux_running) * 5 == 120  # at the step

    def test_a_raised_setpoint_early_in_a_run_waits_for_the_runtime(self):
        """Ten minutes of compressor behind it: strips 30 minutes after the compressor started."""
        sim = ThermalSimulator(_model(self.LOSING, aux_rule=self.ONCE))
        schedule = [
            ScheduleEntry(T0, T0 + timedelta(minutes=10), 66.0, "heat"),
            ScheduleEntry(T0 + timedelta(minutes=10), T0 + timedelta(hours=6), 70.0, "heat"),
        ]
        pts = sim.simulate(65.5, _forecast(), schedule, initial_hvac_on=True, initial_mode="heat")
        assert all(p.hvac_running for p in pts[:6])
        assert next(i for i, p in enumerate(pts) if p.aux_running) * 5 == 30

    def test_a_raised_setpoint_with_the_house_close_brings_none(self):
        """A long run and a step that leaves the house 1.3 F short: asked, and the answer is no."""
        schedule = [
            ScheduleEntry(T0, T0 + timedelta(hours=2), 66.0, "heat"),
            ScheduleEntry(T0 + timedelta(hours=2), T0 + timedelta(hours=6), 66.5, "heat"),
        ]
        pts = ThermalSimulator(_model(self.LEVEL, aux_rule=self.ONCE)).simulate(65.2, _forecast(), schedule)
        assert not any(p.aux_running for p in pts)

    def test_a_run_already_under_way_keeps_its_count(self):
        sim = ThermalSimulator(_model(self.LOSING, aux_rule=self.ONCE))
        start = dict(initial_hvac_on=True, initial_mode="heat", initial_run_minutes=90.0)
        fresh = sim.simulate(66.0, _forecast(), _hold(), **start, initial_staged_minutes=20.0)
        assert next(i for i, p in enumerate(fresh) if p.aux_running) * 5 == 10
        asked = sim.simulate(66.0, _forecast(), _hold(), **start, initial_staged_minutes=90.0)
        assert not any(p.aux_running for p in asked)

    def test_strips_already_running_stay_on(self):
        """A forecast begun with strips on: asked and answered, they run until the call ends."""
        sim = ThermalSimulator(_model(self.LOSING, aux_rule=self.ONCE))
        start = dict(initial_hvac_on=True, initial_mode="heat", initial_run_minutes=90.0, initial_staged_minutes=90.0)
        pts = sim.simulate(66.0, _forecast(), _hold(), **start, initial_strips_on=True)
        assert pts[0].aux_running and max(p.indoor_temp for p in pts) >= 68.0

    def test_in_the_deep_cold_it_asks_again(self):
        rule = {**self.ONCE, "again_f": 15.0, "again_gap_f": 1.0}
        cold = _run(_model(self.LOSING, aux_rule=rule), start=67.2, outdoor=10.0)
        first = next(i for i, p in enumerate(cold) if p.aux_running)
        assert first * 5 > 30 and 68.0 - cold[first].indoor_temp < 1.5  # for less than at the mark
        assert not any(p.aux_running for p in _run(_model(self.LOSING, aux_rule=rule), start=67.2, outdoor=25.0))

    def test_no_count_learned_changes_nothing(self):
        a = _run(_model(self.LOSING, aux_rule=self.ANY_TIME), start=67.2)
        b = _run(_model(self.LOSING, aux_rule={**self.ANY_TIME, "once": False}), start=67.2)
        assert [p.aux_running for p in a] == [p.aux_running for p in b]


class TestStageClock:
    def _feed(self, samples):
        clock = StageClock()
        return [clock.note(5.0, heating=h, aux=a, heat_sp=sp) for h, a, sp in samples]

    def test_counts_from_the_compressor_start(self):
        assert self._feed([(False, False, 68.0)] + [(True, False, 68.0)] * 4) == [0.0, 0.0, 5.0, 10.0, 15.0]

    def test_a_raised_setpoint_starts_it_over(self):
        seen = self._feed([(True, False, 64.0)] * 3 + [(True, False, 68.0)] * 2 + [(True, False, 67.0)])
        assert seen == [0.0, 5.0, 10.0, 0.0, 5.0, 10.0]  # a lowered one does not

    def test_strips_stopping_ahead_of_the_compressor_start_it_over(self):
        seen = self._feed([(True, False, 68.0)] * 2 + [(True, True, 68.0)] * 2 + [(True, False, 68.0)] * 2)
        assert seen == [0.0, 5.0, 10.0, 15.0, 0.0, 5.0]

    def test_an_export_keeps_the_count_with_each_strip_run(self):
        """Compressor from 05:00, setpoint raised at 06:00, strips 30 minutes after that."""
        lines = [HEADER]
        t = datetime.fromisoformat("2026-01-15")
        for i in range(288):
            ts = (t + timedelta(minutes=5 * i)).strftime("%Y-%m-%d %H:%M:%S")
            on, aux = 60 <= i < 90, 78 <= i < 90
            lines.append(
                f'"{ts}",{300 if on else 0},0,{"heat" if on else "off"},{300 if aux else 0},0,0,0,off,heat,'
                f"62,50,20,70,,Home,74,{64 if i < 72 else 68}"
            )
        run = parse_beestat_csv(io.StringIO("\n".join(lines)), UTC)[0].aux_runs[0]
        assert run[3] == 90.0 and run[5] == 30.0  # 90 minutes of compressor, 30 on the count
        fit = TwinFit(40.0, -80.0)
        fit.add_day(parse_beestat_csv(io.StringIO("\n".join(lines)), UTC)[0])
        assert fit.aux_starts == [[90.0, 20.0, None, 30.0, "2026-01-15"]]

    def test_a_live_day_keeps_it_too(self):
        led = TwinLedger("UTC", 40.0, -80.0)
        for i in range(20):
            led.record_cycle(
                T0 + timedelta(minutes=5 * i),
                indoor_temp=62.0,
                outdoor_temp=20.0,
                hvac_mode="heat",
                target_temp=64.0 if i < 6 else 68.0,
                hvac_action="heating",
                aux_active=i >= 12,
            )
        run = led._open.finish().aux_runs[0]
        assert run[3] == 60.0 and run[5] == 30.0
        assert TwinLedger.from_dict(led.to_dict(), "UTC").staged_minutes == led.staged_minutes > 0
        assert led.strips_running and TwinLedger.from_dict(led.to_dict(), "UTC").strips_running


class TestRuleAsksOnce:
    def _starts(self, counts, outdoor=20.0):
        return [[c, outdoor, None, c] for c in counts]

    def test_starts_at_the_mark_make_a_thermostat_that_asks_once(self):
        rule = learn_aux_rule(self._starts([30.0] * 18 + [35.0, 120.0]))
        assert rule["once"] is True and rule["runtime_min"] == 30.0 and "again_f" not in rule

    def test_starts_all_through_the_run_make_one_that_keeps_asking(self):
        assert learn_aux_rule(self._starts([30.0, 45.0, 60.0, 90.0, 120.0] * 4))["once"] is False

    def test_the_count_is_taken_from_what_restarted_it(self):
        """Strips 30 minutes after a raised setpoint, hours into the compressor's run."""
        rule = learn_aux_rule([[240.0, 20.0, None, 30.0]] * 20)
        assert rule["runtime_min"] == 30.0 and rule["once"] is True

    def test_starts_recorded_without_a_count_say_nothing_of_it(self):
        assert "once" not in learn_aux_rule([[30.0, 20.0, None]] * 20)
        assert "once" not in learn_aux_rule([[30.0, 20.0, None, None]] * 20)

    def test_late_starts_in_the_deep_cold_are_where_it_asks_again(self):
        starts = self._starts([30.0] * 30) + self._starts([90.0] * 6, outdoor=8.0)
        rule = learn_aux_rule(starts)
        assert rule["once"] is True and rule["again_f"] == 8.0 and rule["again_gap_f"] <= rule["start_gap_f"]


class TestRunTracker:
    def _feed(self, samples, setpoint=68.0):
        t = HeatRunTracker()
        for sample in samples:
            heating, aux, reading = sample[:3]
            sp = sample[3] if len(sample) > 3 else setpoint
            t.note(5.0, heating=heating, aux=aux, reading=reading, setpoint=sp, outdoor=30.0)
        return t

    IDLE = [(False, False, 67.5)] * 3

    def test_a_start_after_a_rest_gives_its_gap_and_fall(self):
        run = [(True, False, r) for r in (67.0, 66.8, 66.5, 66.4, 66.6, 66.9, 67.2)]
        assert self._feed(self.IDLE + run).finish()["starts"] == [[1.0, 0.6, 30.0]]

    def test_a_start_without_a_rest_is_not_a_start(self):
        samples = [(False, False, 67.5), (True, False, 67.0), (True, False, 66.8)]
        assert "starts" not in self._feed(samples).finish()

    def test_a_short_look_keeps_the_gap_only(self):
        samples = self.IDLE + [(True, False, 67.0), (True, False, 66.5), (False, False, 66.6)]
        assert self._feed(samples).finish()["starts"] == [[1.0, None, 30.0]]

    def test_strips_end_the_look(self):
        samples = self.IDLE + [(True, False, 67.0)] + [(True, False, 66.5)] * 3 + [(True, True, 65.0)]
        assert self._feed(samples).finish()["starts"] == [[1.0, 0.5, 30.0]]

    def test_a_stop_gives_where_the_reading_was_and_how_fast_it_moved(self):
        samples = self.IDLE + [(True, False, 67.0), (True, False, 67.3), (True, False, 67.6), (False, False, 67.9)]
        assert self._feed(samples).finish()["stops"] == [[0.4, 0.3]]

    def test_a_stop_right_after_strips_is_not_a_compressor_stop(self):
        samples = self.IDLE + [(True, False, 66.0), (True, True, 66.5), (True, False, 67.6), (False, False, 67.9)]
        assert "stops" not in self._feed(samples).finish()

    def test_strips_that_end_with_the_call_did_not_stage_down(self):
        samples = self.IDLE + [(True, False, 66.0), (True, True, 66.5), (True, True, 67.6), (False, False, 68.0)]
        assert self._feed(samples).finish()["strips"] == [[0.4, 0]]

    def test_strips_that_end_ahead_of_the_compressor_staged_down(self):
        run = [(True, False, 66.0), (True, True, 66.5), (True, True, 67.0)] + [(True, False, 67.2)] * 4
        assert self._feed(self.IDLE + run).finish()["strips"] == [[1.0, 1]]

    def test_survives_a_restart_mid_run(self):
        samples = self.IDLE + [(True, False, 67.0), (True, False, 66.8)]
        t = HeatRunTracker.from_dict(self._feed(samples).to_dict())
        for r in (66.5, 66.4, 66.6):
            t.note(5.0, heating=True, aux=False, reading=r, setpoint=68.0, outdoor=30.0)
        assert t.finish()["starts"] == [[1.0, 0.6, 30.0]]

    def test_beestat_days_carry_their_runs(self):
        lines = [HEADER]
        t = datetime.fromisoformat("2026-01-15")
        for i in range(288):
            ts = (t + timedelta(minutes=5 * i)).strftime("%Y-%m-%d %H:%M:%S")
            on = 60 <= i < 70
            temp = 59.0 if not on else 58.6
            lines.append(
                f'"{ts}",{300 if on else 0},0,{"heat" if on else "off"},0,0,0,0,off,heat,{temp},50,30,70,,Home,74,60'
            )
        d = parse_beestat_csv(io.StringIO("\n".join(lines)), UTC)[0]
        assert {k: d.heat_runs[k] for k in ("starts", "stops")} == {"starts": [[1.4, 0.0, 30.0]], "stops": [[1.4, 0.0]]}
        assert d.heat_runs["air_heat"] == [[0.0, 30.0, 0.0, 0.0, 0.0, 0.0, 0.0]]  # flat at 58.6 from the first sample
        assert DayInputs.from_dict(d.to_dict()).heat_runs == d.heat_runs

    def test_live_days_carry_their_runs(self):
        led = TwinLedger("UTC", 40.0, -80.0)
        for i in range(12):
            on = i >= 4
            led.record_cycle(
                T0 + timedelta(minutes=5 * i),
                indoor_temp=67.0 if not on else 66.5,
                outdoor_temp=30.0,
                hvac_mode="heat",
                target_temp=68.0,
                hvac_action="heating" if on else "idle",
            )
        back = TwinLedger.from_dict(led.to_dict(), "UTC")
        assert back._open.finish().heat_runs == {"starts": [[1.5, 0.0, 30.0]]}
        assert led._open.finish().heat_runs == {"starts": [[1.5, 0.0, 30.0]]}


STARTS = [[1.0, 0.6, 30.0]] * 25


class TestLearnedReading:
    def test_nothing_seen_nothing_learned(self):
        assert learn_reading(None) is None
        assert learn_reading({"starts": STARTS[:19], "strips": [[0.4, 0]] * 7}) is None

    def test_start_and_fall_from_the_usual_run(self):
        rows = [[0.9, 0.2, 40.0]] * 10 + [[1.0, 0.6, 30.0]] * 11 + [[1.1, 1.4, 20.0]] * 10 + [[5.0, 3.0, 20.0]] * 30
        got = learn_reading({"starts": rows})
        assert got == {"on_f": 1.0, "off_f": 0.0, "runs": 31}

    def test_kept_in_range(self):
        got = learn_reading({"starts": [[2.9, 2.5, 30.0]] * 25})
        assert got["on_f"] == 2.0

    def test_stop_point_from_the_last_sample_of_its_runs(self):
        """0.4 short and gaining 0.3 a sample: it stopped about 0.2 short."""
        got = learn_reading({"starts": STARTS, "stops": [[0.4, 0.3]] * 25})
        assert got["off_f"] == -0.2
        assert learn_reading({"starts": STARTS, "stops": [[0.4, 0.3]] * 19})["off_f"] == 0.0

    def test_a_thermostat_that_overshoots_stops_above_the_setpoint(self):
        assert learn_reading({"starts": STARTS, "stops": [[-0.5, 0.2]] * 25})["off_f"] == 0.6

    def test_stop_stays_above_the_start(self):
        got = learn_reading({"starts": [[0.4, 0.1, 30.0]] * 25, "stops": [[0.6, 0.0]] * 25})
        assert got["on_f"] == 0.4 and got["off_f"] == -0.2

    def test_early_start_minutes_stored_by_older_versions_are_ignored(self):
        assert learn_reading({"leads": [[60]] * 30}) is None

    def test_strips_held_to_the_end_set_no_release(self):
        assert learn_reading({"strips": [[0.4, 0]] * 9 + [[1.0, 1]] * 3}) is None

    def test_strips_that_usually_stage_down_set_the_release(self):
        got = learn_reading({"strips": [[0.4, 0]] * 3 + [[0.8, 1], [1.0, 1], [1.2, 1]] * 2})
        assert got == {"release_f": 1.0}

    def test_the_fit_keeps_runs_once_per_day_and_through_a_round_trip(self):
        fit = TwinFit(40.0, -80.0)
        day = _frost_day("2026-01-10", 85.0, 0.2)
        day.heat_runs = {"starts": STARTS}
        assert fit.note_runs(day) is True and fit.note_runs(day) is False
        assert fit.reading() == {"on_f": 1.0, "off_f": 0.0, "runs": 25}
        back = TwinFit.from_dict(fit.to_dict())
        assert back.reading() == fit.reading() and back.note_runs(day) is False

    def test_a_day_the_fit_already_holds_still_gives_its_runs(self):
        fit = TwinFit(40.0, -80.0)
        fit.add_day(_frost_day("2026-01-10", 85.0, 0.2))
        again = _frost_day("2026-01-10", 85.0, 0.2)
        again.heat_runs = {"starts": STARTS}
        fit.add_day(again)
        assert len(fit.heat_runs["starts"]) == 25 and fit.dates == ["2026-01-10"]

    def test_only_the_newest_rows_of_each_kind_are_kept(self):
        fit = TwinFit(40.0, -80.0)
        for i in range(30):
            day = _frost_day(f"2026-01-{i + 1:02d}", 85.0, 0.2)
            day.heat_runs = {"starts": STARTS}
            fit.note_runs(day)
        assert len(fit.heat_runs["starts"]) == 600
        assert fit.heat_runs["starts"][0][0] == "2026-01-07"


class TestCelsiusOptions:
    AUX, COMP, NIGHT = (
        "thermostat_aux_max_outdoor_f",
        "thermostat_comp_min_outdoor_f",
        "thermostat_outdoor_night_offset_f",
    )

    def _hass(self, unit):
        return SimpleNamespace(config=SimpleNamespace(units=SimpleNamespace(temperature_unit=unit)))

    def test_unit_follows_home_assistant(self):
        assert uses_celsius(self._hass("°C")) and not uses_celsius(self._hass("°F"))
        assert not uses_celsius(SimpleNamespace())

    def test_fahrenheit_passes_through(self):
        assert threshold_from_form(self.AUX, 28, False) == 28.0
        assert threshold_for_form(self.AUX, 28.0, False) == 28.0

    def test_celsius_is_stored_in_fahrenheit(self):
        assert threshold_from_form(self.AUX, -2, True) == 28.4
        assert threshold_from_form(self.COMP, -10, True) == 14.0

    def test_the_night_offset_is_a_difference(self):
        assert threshold_from_form(self.NIGHT, 1.5, True) == 2.7
        assert threshold_for_form(self.NIGHT, 2.7, True) == 1.5

    def test_what_was_entered_comes_back(self):
        for key, entered in ((self.AUX, -2.0), (self.COMP, -9.5), (self.NIGHT, 1.7)):
            assert threshold_for_form(key, threshold_from_form(key, entered, True), True) == entered

    def test_blank_stays_blank(self):
        assert threshold_for_form(self.AUX, None, True) is None
        assert threshold_from_form(self.AUX, "", True) is None


class TestLearnedRule:
    def test_default_gap_until_starts_record_one(self):
        rule = learn_aux_rule([[30.0, 25.0]] * 12)
        assert rule["start_gap_f"] == AUX_START_GAP_F

    def test_gap_comes_from_the_starts_that_had_runtime(self):
        starts = [[30.0, 25.0, 2.0 + 0.1 * i] for i in range(12)]
        assert learn_aux_rule(starts)["start_gap_f"] == 2.1

    def test_gap_is_kept_in_range(self):
        assert learn_aux_rule([[30.0, 25.0, 0.1]] * 12)["start_gap_f"] == 0.5


class TestThermostatRule:
    LEARNED = {"runtime_min": 28.0, "lockout_f": 32.7, "start_gap_f": 1.5}

    def test_nothing_set_leaves_the_learned_rule(self):
        assert thermostat_rule(self.LEARNED, {}) is self.LEARNED
        assert thermostat_rule(None, None) is None

    def test_the_set_cutoff_replaces_the_learned_one(self):
        rule = thermostat_rule(self.LEARNED, {"aux_max_outdoor_f": 28})
        assert rule["lockout_f"] == 28.0 and rule["runtime_min"] == 28.0
        assert self.LEARNED["lockout_f"] == 32.7  # not edited in place

    def test_a_cutoff_alone_is_a_rule_before_any_start_is_seen(self):
        rule = thermostat_rule(None, {"aux_max_outdoor_f": 28})
        assert rule == {"lockout_f": 28.0, "runtime_min": AUX_DEFAULT_RUNTIME_MIN, "start_gap_f": AUX_START_GAP_F}

    def test_compressor_minimum_and_offset(self):
        rule = thermostat_rule(self.LEARNED, {"comp_min_outdoor_f": 15, "outdoor_night_offset_f": 3})
        assert rule["comp_min_f"] == 15.0 and rule["night_offset_f"] == 3.0 and rule["lockout_f"] == 32.7

    def test_offset_alone_changes_nothing(self):
        assert thermostat_rule(self.LEARNED, {"outdoor_night_offset_f": 3}) is self.LEARNED


# ── Frost, learned ─────────────────────────────────────────────────


def _frost_day(day: str, humidity: float, rise: float, outdoor: float = 32.0) -> DayInputs:
    """Compressor running every hour; the house gains ``rise`` each hour."""
    d = date.fromisoformat(day)
    tops = [60.0 + rise * h for h in range(24)]
    return DayInputs(
        date=day,
        start_utc=datetime(d.year, d.month, d.day, tzinfo=UTC).isoformat(),
        hours=24,
        outdoor=[outdoor] * 24,
        cloud=[None] * 24,
        sun_up=[None] * 24,
        indoor_start=60.0,
        indoor=[t + rise / 2 for t in tops],
        setpoints=[[0, "heat", 75.0, None]],
        plan=[],
        heat_min=[60.0] * 24,
        cool_min=[0.0] * 24,
        aux_min=[0.0] * 24,
        aux_runs=[],
        covered_min=1440.0,
        indoor_top=tops,
        humidity=[humidity] * 24,
    )


class TestFrostLearning:
    def test_rows_are_compressor_only_hours_in_the_band(self):
        d = _frost_day("2026-01-10", 85.0, 0.2)
        assert len(frost_rows(d)) == 23  # the last hour has no end point
        assert len(frost_rows(d, next_top=65.0)) == 24
        d.aux_min[3] = 10.0
        d.heat_min[4] = 20.0
        d.outdoor[5] = 45.0
        d.humidity[6] = None
        assert len(frost_rows(d)) == 19

    def test_no_humidity_no_rows(self):
        d = _frost_day("2026-01-10", 85.0, 0.2)
        d.humidity = []
        assert frost_rows(d) == []

    def test_humid_hours_that_heat_slower_give_a_frost_term(self):
        rows = frost_rows(_frost_day("2026-01-10", 85.0, 0.2)) + frost_rows(_frost_day("2026-01-11", 50.0, 0.6))
        frost = learn_frost(rows)
        # 0.4 F/hr slower when humid, split evenly: the band keeps its mean.
        assert abs(frost["wet_f"] + 0.2) < 0.01 and abs(frost["dry_f"] - 0.2) < 0.01
        assert frost["hours"] == [23, 23]

    def test_needs_both_kinds_of_hour(self):
        assert learn_frost(frost_rows(_frost_day("2026-01-10", 85.0, 0.2))) is None
        few = frost_rows(_frost_day("2026-01-11", 50.0, 0.6))[: FROST_MIN_HOURS - 1]
        assert learn_frost(frost_rows(_frost_day("2026-01-10", 85.0, 0.2)) + few) is None

    def test_no_term_when_humid_hours_heat_as_well(self):
        rows = frost_rows(_frost_day("2026-01-10", 85.0, 0.6)) + frost_rows(_frost_day("2026-01-11", 50.0, 0.6))
        assert learn_frost(rows) is None

    def test_an_unbelievable_effect_is_capped(self):
        rows = frost_rows(_frost_day("2026-01-10", 85.0, -3.0)) + frost_rows(_frost_day("2026-01-11", 50.0, 0.6))
        frost = learn_frost(rows)
        assert abs(frost["wet_f"] - frost["dry_f"] + 1.0) < 0.01


class TestFrostInTheFit:
    def test_days_are_taken_once_and_survive_a_round_trip(self):
        fit = TwinFit(40.0, -80.0)
        wet, dry = _frost_day("2026-01-10", 85.0, 0.2), _frost_day("2026-01-12", 50.0, 0.6)
        assert fit.note_frost_days([wet, dry]) == 2
        assert fit.note_frost_days([wet, dry]) == 0
        assert len(fit.frost_hours) == 46
        back = TwinFit.from_dict(fit.to_dict())
        assert back.frost() == fit.frost() and back.frost() is not None
        assert back.note_frost(wet) is False

    def test_a_day_the_fit_already_holds_still_gives_its_hours(self):
        """An export imported before humidity was kept, then imported again."""
        fit = TwinFit(40.0, -80.0)
        old = _frost_day("2026-01-10", 85.0, 0.2)
        old.humidity = []
        fit.add_day(old)
        assert fit.frost_hours == []
        fit.add_day(_frost_day("2026-01-10", 85.0, 0.2))
        assert len(fit.frost_hours) == 23
        assert fit.dates == ["2026-01-10"]

    def test_each_fold_learns_from_its_own_days(self):
        fit = TwinFit(40.0, -80.0)
        days = [
            _frost_day(f"2026-01-{10 + i}", 85.0 if i % 4 < 2 else 50.0, 0.2 if i % 4 < 2 else 0.6) for i in range(8)
        ]
        fit.note_frost_days(days)
        assert fit.frost(0) is not None and fit.frost(1) is not None
        assert fit.frost(0)["hours"][0] < fit.frost()["hours"][0]

    def test_thermostat_days_are_left_out(self):
        fit = TwinFit(40.0, -80.0)
        d = _frost_day("2026-01-10", 85.0, 0.2)
        d.signal = "thermostat"
        assert fit.note_frost(d) is False


# ── Humidity in the day record ─────────────────────────────────────


HEADER = (
    'Timestamp,"Compressor 1","Compressor 2","Compressor Mode","Auxiliary Heat 1","Auxiliary Heat 2",Fan,'
    'Accessory,"Accessory Type","System Mode","Indoor Temperature","Indoor Humidity","Outdoor Temperature",'
    '"Outdoor Humidity",Event,Climate,"Setpoint Cool","Setpoint Heat"'
)


class TestHumidityInputs:
    def test_round_trip_and_older_records(self):
        d = _frost_day("2026-01-10", 85.0, 0.2)
        assert DayInputs.from_dict(d.to_dict()).humidity == [85.0] * 24
        data = d.to_dict()
        del data["humidity"]
        assert DayInputs.from_dict(data).humidity == []

    def test_forecast_points_carry_it(self):
        assert build_forecast(_frost_day("2026-01-10", 85.0, 0.2))[3].humidity == 85.0
        d = _frost_day("2026-01-10", 85.0, 0.2)
        d.humidity = []
        assert build_forecast(d)[3].humidity is None

    def test_beestat_import_reads_outdoor_humidity(self):
        lines = [HEADER]
        t = datetime.fromisoformat("2026-01-15")
        for i in range(288):
            ts = (t + timedelta(minutes=5 * i)).strftime("%Y-%m-%d %H:%M:%S")
            lines.append(f'"{ts}",0,0,off,0,0,0,0,off,auto,62,50,30,{70 + i // 144},,Home,74,60')
        d = parse_beestat_csv(io.StringIO("\n".join(lines)), UTC)[0]
        assert d.humidity[0] == 70.0 and d.humidity[23] == 71.0

    def test_live_day_records_it(self):
        led = TwinLedger("UTC", 40.0, -80.0)
        for i in range(12):
            led.record_cycle(
                T0 + timedelta(minutes=5 * i),
                indoor_temp=62.0,
                outdoor_temp=30.0,
                hvac_mode="heat",
                target_temp=62.0,
                outdoor_humidity=80.0 + i,
            )
        day = led._open.finish()
        assert day.humidity[0] == 85.5 and day.humidity[1] is None

    def test_live_day_without_a_sensor_has_none(self):
        led = TwinLedger("UTC", 40.0, -80.0)
        led.record_cycle(T0, indoor_temp=62.0, outdoor_temp=30.0, hvac_mode="heat", target_temp=62.0)
        assert led._open.finish().humidity == []


# ── The ledger ─────────────────────────────────────────────────────


class TestLedger:
    SETTINGS = {"aux_max_outdoor_f": 28.0, "comp_min_outdoor_f": 15.0, "outdoor_night_offset_f": 3.0}

    def _ledger(self) -> TwinLedger:
        led = TwinLedger("UTC", 40.0, -80.0)
        d = _frost_day("2026-01-10", 85.0, 0.2)
        led.inputs[d.date] = d
        led.records[d.date] = {
            "date": d.date,
            "source": "live",
            "simulated": True,
            "arms": {},
            "preheat": led.preheat,
            "rule": led._rule_signature(),
        }
        return led

    def test_changed_settings_run_stored_days_again(self):
        led = self._ledger()
        assert led.pending_dates() == []
        led.thermostat = dict(self.SETTINGS)
        assert led.pending_dates() == ["2026-01-10"]

    def test_a_newly_learned_reading_runs_stored_days_again(self):
        led = self._ledger()
        day = _frost_day("2026-01-11", 85.0, 0.2)
        day.heat_runs = {"starts": STARTS}
        led.fit.note_runs(day)
        assert led.pending_dates() == ["2026-01-10"]

    def test_days_from_before_the_rule_changed_run_again(self):
        led = self._ledger()
        del led.records["2026-01-10"]["rule"]
        assert led.pending_dates() == ["2026-01-10"]

    def test_an_imported_day_keeps_the_learned_rule(self):
        led = self._ledger()
        led.thermostat = dict(self.SETTINGS)
        live = led.inputs["2026-01-10"]
        assert led._thermostat_for(live) == self.SETTINGS
        live.source = "import"
        assert led._thermostat_for(live) is None

    def test_settings_survive_a_round_trip_and_a_working_copy(self):
        led = self._ledger()
        led.thermostat = dict(self.SETTINGS)
        assert TwinLedger.from_dict(led.to_dict(), "UTC").thermostat == self.SETTINGS
        other = TwinLedger("UTC")
        other.adopt_era(led)
        assert other.thermostat == self.SETTINGS

    def test_import_takes_frost_hours_from_days_it_already_has(self):
        led = TwinLedger("UTC", 40.0, -80.0)
        day = _frost_day("2026-01-10", 85.0, 0.2)
        day.source = "import"
        led.records[day.date] = {"date": day.date, "source": "import", "simulated": False, "arms": {}}
        counts = led.add_imported([day])
        assert counts["merged"] == 0 and len(led.fit.frost_hours) == 23


# ── The coordinator side ───────────────────────────────────────────


class _Twin(TwinMixin):
    def __init__(self, options: dict):
        self.entry = SimpleNamespace(options=options)


class _Power(PowerFitMixin, TwinMixin):
    def __init__(self, options: dict, fit):
        self.entry = SimpleNamespace(options=options)
        self._aux_heat_type = "electric_strip"
        self.twin_ledger = SimpleNamespace(fit=fit)


class TestCoordinator:
    def test_reads_the_thresholds_that_are_set(self):
        twin = _Twin(
            {
                "thermostat_aux_max_outdoor_f": 28,
                "thermostat_comp_min_outdoor_f": "-5",
                "thermostat_outdoor_night_offset_f": None,
            }
        )
        assert twin._twin_thermostat() == {"aux_max_outdoor_f": 28.0, "comp_min_outdoor_f": -5.0}
        assert _Twin({})._twin_thermostat() == {}
        assert _Twin({"thermostat_aux_max_outdoor_f": "bad"})._twin_thermostat() == {}

    def test_outdoor_humidity_only_when_fresh(self):
        twin = _Twin({})
        twin.sensor_hub = SimpleNamespace(
            read_outdoor_humidity=lambda forecast_snapshot=None: SimpleNamespace(value=81.0, stale=False)
        )
        assert twin._twin_outdoor_humidity() == 81.0
        twin.sensor_hub = SimpleNamespace(
            read_outdoor_humidity=lambda forecast_snapshot=None: SimpleNamespace(value=81.0, stale=True)
        )
        assert twin._twin_outdoor_humidity() is None
        twin.sensor_hub = SimpleNamespace(read_outdoor_humidity=lambda forecast_snapshot=None: None)
        assert twin._twin_outdoor_humidity() is None

    def test_planner_model_gets_the_set_thresholds_and_the_frost_term(self):
        fit = TwinFit(40.0, -80.0)
        fit.note_frost_days([_frost_day("2026-01-10", 85.0, 0.2), _frost_day("2026-01-11", 50.0, 0.6)])
        c = _Power({"thermostat_aux_max_outdoor_f": 28, "thermostat_comp_min_outdoor_f": 15}, fit)
        model = c._apply_strip_rule(PerformanceModel.from_defaults())
        assert model.aux_rule["lockout_f"] == 28.0 and model.aux_rule["comp_min_f"] == 15.0
        assert model.frost["wet_f"] < 0
        assert not hasattr(model, "reading")
        day = _frost_day("2026-01-12", 85.0, 0.2)
        day.heat_runs = {"starts": STARTS}
        fit.note_runs(day)
        assert c._apply_strip_rule(PerformanceModel.from_defaults()).reading["on_f"] == 1.0

    def test_nothing_learned_and_nothing_set_leaves_the_model_alone(self):
        c = _Power({}, TwinFit(40.0, -80.0))
        model = c._apply_strip_rule(PerformanceModel.from_defaults())
        assert not hasattr(model, "aux_rule") and not hasattr(model, "frost") and not hasattr(model, "reading")


# ── The panel shows the thermostat's setting, where one is entered ──


def test_the_panel_shows_the_thermostat_setting_over_the_learned_threshold():
    from custom_components.heatpump_optimizer.coordinator_dashboard import DashboardMixin

    class _Dash(DashboardMixin):
        def __init__(self, settings):
            self._settings = settings

        def _twin_thermostat(self):
            return self._settings

    learned = {"aux_heat_threshold_f": 30.6, "aux_heat_threshold_learned": True}
    shown = _Dash({"aux_max_outdoor_f": 28.0})._aux_threshold_shown(learned)
    assert shown == {"aux_threshold": 28.0, "aux_threshold_learned": True, "aux_threshold_source": "thermostat"}
    # Entered before anything is learned, it still shows.
    assert _Dash({"aux_max_outdoor_f": 28.0})._aux_threshold_shown({})["aux_threshold_learned"] is True
    shown = _Dash({})._aux_threshold_shown(learned)
    assert shown == {"aux_threshold": 30.6, "aux_threshold_learned": True, "aux_threshold_source": "learned"}
