"""The one house model: stored heat, and the same fit behind the forecast, the plan and the twin."""

from __future__ import annotations

import io
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from custom_components.heatpump_optimizer.engine.data_types import ForecastPoint, ScheduleEntry
from custom_components.heatpump_optimizer.engine.performance_model import PerformanceModel
from custom_components.heatpump_optimizer.engine.thermal_simulator import ThermalSimulator
from custom_components.heatpump_optimizer.engine.twin import DayInputs, parse_beestat_csv
from custom_components.heatpump_optimizer.engine.twin_house import (
    N_COEF,
    N_COEF_BEFORE_STORED,
    HouseModel,
    TwinFit,
    carry_stored,
    fit_rows,
    physical,
    stored_at_start,
    sun_series,
)
from custom_components.heatpump_optimizer.learning.twin_ledger import TwinLedger
from tests.test_twin_house import LAT, LON, TRUE_BETA, _blank_day, _synthetic_days

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tools.physical_checks import scenario_failures  # noqa: E402

STORED = 12
NOW = datetime(2026, 7, 11, 15, 2, tzinfo=UTC)


@pytest.fixture(scope="module")
def days():
    return _synthetic_days(40, TRUE_BETA, 270)


@pytest.fixture(scope="module")
def fit(days):
    out = TwinFit(LAT, LON)
    out.add_days(days)
    return out


def _live(fit, stored=70.0, base=None) -> HouseModel:
    model = fit.live_model(base or PerformanceModel.from_defaults(), NOW, stored)
    assert isinstance(model, HouseModel)
    return model


def _forecast(outdoor=40.0, hours=24, cloud=0.5):
    return [
        ForecastPoint(time=NOW + timedelta(hours=h), outdoor_temp=outdoor, cloud_cover=cloud) for h in range(hours + 1)
    ]


def _off(model, start=70.0, **kw):
    hold = [ScheduleEntry(NOW, NOW + timedelta(hours=24), 70.0, "off")]
    return [p.indoor_temp for p in ThermalSimulator(model).simulate(start, _forecast(**kw), hold)]


class TestStoredHeat:
    def test_it_is_carried_over_more_than_a_day(self):
        """Started again from the day before's mean, it was half a degree out after a cold snap."""
        cold = [_blank_day(f"2026-01-0{d}", [20.0] * 24, indoor=[t] * 24) for d, t in ((1, 70.0), (2, 60.0), (3, 60.0))]
        carry_stored(cold)
        assert [d.stored_start for d in cold] == [70.0, 70.0, pytest.approx(61.35, abs=0.02)]
        assert DayInputs.from_dict(cold[2].to_dict()).stored_start == cold[2].stored_start

    def test_without_the_day_before_it_is_the_days_own_mean(self):
        day = _blank_day("2026-01-05", [20.0] * 24, indoor=[66.0] * 12 + [68.0] * 12)
        assert stored_at_start(day) == 67.0
        assert stored_at_start(day, _blank_day("2026-01-03", [20.0] * 24)) == 67.0

    def test_the_hours_across_midnight_count(self, days):
        """Left out, the hours after an evening setback counted half and the fit came out too warm."""
        day, prev = days[5], days[4]
        sun = sun_series(day, prev, LAT, LON, 270, hour_before=True)
        assert len(fit_rows(day, sun, None, prev)) == 23  # 23 to 1, 0 to 2, ... 21 to 23
        for x, y in fit_rows(day, sun, None, prev):
            assert y == pytest.approx(sum(a * b for a, b in zip(x, TRUE_BETA, strict=True)), abs=1e-3)

    def test_a_cold_house_warmed_quickly_falls_back(self, fit):
        warm, cold = _off(_live(fit, stored=70.0)), _off(_live(fit, stored=60.0))
        assert cold[12 * 3] < warm[12 * 3] - 0.5


class TestOneRunAtATime:
    def test_runs_do_not_share_their_state(self, fit):
        model = _live(fit)
        first = _off(model)
        _off(model, start=60.0, outdoor=0.0)
        assert _off(model) == first

    def test_a_simulation_leaves_the_model_as_it_was(self, fit):
        model = _live(fit)
        before = model.passive_drift(40.0, 65.0)
        _off(model)
        assert model.passive_drift(40.0, 65.0) == before


class TestLiveModel:
    def test_it_is_the_twins_own_fit(self, fit):
        assert _live(fit).beta == fit.coefficients()

    def test_not_before_there_are_days_enough(self, days):
        young = TwinFit(LAT, LON)
        young.add_days(days[:10])
        assert young.live_model(PerformanceModel.from_defaults(), NOW, 70.0) is None

    def test_what_the_house_has_not_done_comes_from_the_tables(self):
        summer = [d for d in _synthetic_days(60, TRUE_BETA, 270) if d.heat_h == 0]
        fit = TwinFit(LAT, LON)
        fit.add_days(summer)
        base = PerformanceModel.from_defaults()
        model = _live(fit, base=base)
        assert model.gross_hvac_rate("heat", 30.0) == pytest.approx(base.gross_hvac_rate("heat", 30.0))
        assert model.gross_hvac_rate("cool", 90.0) == pytest.approx(-6.0 + 0.04 * 90, abs=0.1)

    def test_power_and_differentials_are_the_base_models(self, fit):
        base = PerformanceModel.from_defaults()
        base.set_power_table("heat", {20.0: 4000.0, 50.0: 3000.0})
        model = _live(fit, base=base)
        assert model.hvac_power_watts("heat", 20.0) == base.hvac_power_watts("heat", 20.0)
        assert model.heat_differential == base.heat_differential

    def test_free_running_is_where_the_drift_is_zero(self, fit):
        model = _live(fit)
        settle = model.free_running_outdoor(70.0)
        assert model.passive_drift(settle, 70.0) == pytest.approx(0.0, abs=1e-6)

    def test_no_runaway_in_any_weather(self):
        """A fit once ran the forecast up to 95 F. This is a house of ordinary size and sun."""
        beta = [0.8, 0.04, -1.5, -0.01, 2.4, 0.05, 0.15, 0.5, 0.3, -0.5, -0.2, 0.3, 0.06, -0.3, 0.6, -0.9, -0.8]
        model = HouseModel(
            beta,
            270,
            PerformanceModel.from_defaults(),
            now=datetime(2026, 1, 1, 5, tzinfo=UTC),
            stored=65.0,
            location=(LAT, LON),
            air={"heat": {"f": [-0.3, 0.6]}},
        )
        assert scenario_failures(model) == []

    @pytest.mark.parametrize(("i", "value"), [(5, -0.02), (0, -9.0), (2, 9.0), (4, -1.0)])
    def test_a_fit_against_physics_is_refused(self, i, value):
        beta = list(TRUE_BETA)
        usual = {"heat": 35.0, "cool": 85.0, "aux": 25.0}
        assert physical(beta, usual)
        beta[i] = value
        assert not physical(beta, usual)


def _before_stored(fit: TwinFit, n: int = N_COEF_BEFORE_STORED) -> dict:
    """The fit as 0.15.4 stored it: twelve columns. As 0.16.1 did, with ``n`` 17."""
    data = json.loads(json.dumps(fit.to_dict()))
    data.pop("before_stored_heat")
    for fold in data["sums"]:
        for s in fold.values():
            rows, k = [], 0
            for i in range(N_COEF):
                rows.append(s["xtx"][k : k + N_COEF - i])
                k += N_COEF - i
            s["xtx"] = [v for i in range(n) for v in rows[i][: n - i]]
            s["xty"] = s["xty"][:n]
    return data


class TestFromAnOlderVersion:
    def test_what_was_learned_still_counts(self, fit):
        old = TwinFit.from_dict(_before_stored(fit))
        assert old.before_stored_heat and old.days == fit.days
        beta = old.coefficients()
        assert beta[STORED] == pytest.approx(0.0, abs=1e-6)
        assert beta[5] == pytest.approx(TRUE_BETA[5], abs=0.05)
        assert old.live_model(PerformanceModel.from_defaults(), NOW, 70.0) is not None
        assert TwinFit.from_dict(json.loads(json.dumps(old.to_dict()))).before_stored_heat

    def test_sums_from_before_the_blower_had_a_part_are_learned_again(self, fit):
        """0.16.1 kept seventeen columns: the days it summed do not say what the blower adds."""
        old = TwinFit.from_dict(_before_stored(fit, 17))
        assert old.before_stored_heat and old.days == fit.days
        assert old.coefficients()[5] == pytest.approx(TRUE_BETA[5], abs=0.05)

    def _ledger(self, fit, kept) -> dict:
        led = TwinLedger("UTC", LAT, LON)
        led.fit = fit
        led.inputs = {d.date: d for d in kept}
        data = json.loads(json.dumps(led.to_dict()))
        data["fit"] = _before_stored(fit)
        for day in data["inputs"].values():
            for key in ("stored_start", "air_top"):
                day.pop(key, None)
        return data

    def test_days_still_held_teach_it_the_stored_heat(self, fit, days):
        back = TwinLedger.from_dict(self._ledger(fit, days), "UTC")
        assert not back.fit.before_stored_heat
        assert back.fit.coefficients()[STORED] == pytest.approx(TRUE_BETA[STORED], abs=0.02)
        assert back.fit.dates == fit.dates

    def test_a_few_days_do_not_replace_a_long_history(self, fit, days):
        back = TwinLedger.from_dict(self._ledger(fit, days[-6:]), "UTC")
        assert back.fit.before_stored_heat and sum(back.fit.days) == pytest.approx(sum(fit.days))

    def test_the_export_imported_again_does(self, fit, days):
        back = TwinLedger.from_dict(self._ledger(fit, days[-6:]), "UTC")
        again = [DayInputs.from_dict({**d.to_dict(), "source": "import"}) for d in days]
        back.add_imported(again)
        assert not back.fit.before_stored_heat
        assert back.fit.coefficients(None, recent=False)[STORED] == pytest.approx(TRUE_BETA[STORED], abs=0.02)

    @pytest.mark.parametrize("order", [(0, 1), (1, 0)])
    def test_a_history_in_two_files_is_kept_whole(self, fit, days, order):
        """0.16.0 let the first file replace everything and skipped the second:
        its days were on record already. A real house lost half its history."""
        again = [DayInputs.from_dict({**d.to_dict(), "source": "import"}) for d in days]
        files = [again[:24], again[24:]]
        data = self._ledger(fit, [])
        data["records"] = {d.date: {"date": d.date, "source": "import", "arms": {}} for d in days}
        led = TwinLedger.from_dict(data, "UTC")
        for i in order:
            led.add_imported(files[i])
            led = TwinLedger.from_dict(json.loads(json.dumps(led.to_dict())), "UTC")
        assert not led.fit.before_stored_heat and not led.fit.owed
        assert led.fit.days == pytest.approx(fit.days)
        for mode in ("heat", "cool"):
            for fold in (0, 1):
                assert led.fit.mode_hours(fold, mode) == pytest.approx(fit.mode_hours(fold, mode), rel=0.02)
        assert led.fit.coefficients(None, recent=False)[STORED] == pytest.approx(TRUE_BETA[STORED], abs=0.02)

    def test_a_winter_alone_does_not_cost_the_cooling(self, fit, days):
        """More than half the days, none of the summer."""
        winter = []
        for d in days[:30]:
            day = {**d.to_dict(), "source": "import", "cool_min": [0.0] * d.hours}
            winter.append(DayInputs.from_dict(day))
        led = TwinLedger.from_dict(self._ledger(fit, []), "UTC")
        led.add_imported(winter)
        assert led.fit.before_stored_heat
        assert led.fit.days == pytest.approx(fit.days)
        assert led.fit.mode_hours(0, "cool") == pytest.approx(fit.mode_hours(0, "cool"))


class TestLedger:
    def _ledger(self, fit, minutes=95):
        led = TwinLedger("UTC", LAT, LON)
        led.fit = fit
        for i in range(minutes // 5):
            led.record_cycle(
                NOW + timedelta(minutes=5 * i),
                indoor_temp=68.0,
                outdoor_temp=30.0,
                hvac_mode="heat",
                target_temp=68.0,
                hvac_action="heating" if i >= 10 else "idle",
                cloud=1.0,
            )
        return led

    def test_asking_for_the_model_does_not_end_the_run_being_followed(self, fit):
        """It is asked for every cycle; each time ended the run, and no run was ever learned from."""
        led = self._ledger(fit)
        before = json.dumps(led._open.to_dict(), default=str)
        assert led.live_model(PerformanceModel.from_defaults()) is not None
        assert json.dumps(led._open.to_dict(), default=str) == before

    def test_the_air_a_run_moved_is_kept_through_a_restart(self, fit):
        led = self._ledger(fit)
        assert led.air.units["heat"][0] > 0.9
        back = TwinLedger.from_dict(json.loads(json.dumps(led.to_dict())), "UTC")
        assert back.air.units["heat"] == pytest.approx(led.air.units["heat"], abs=0.001)

    def test_nothing_recorded_no_model(self, fit):
        led = TwinLedger("UTC", LAT, LON)
        led.fit = fit
        assert led.live_model(PerformanceModel.from_defaults()) is None


class TestTooColdForTheCompressor:
    """The strips heat alone. Counted as compressor heat too, strips came out under half as strong."""

    def test_none_of_those_hours_heat_is_the_compressors(self):
        day = _blank_day("2026-01-05", [10.0] * 24)
        day.heat_min, day.aux_min = [60.0] * 24, [60.0] * 24
        day.indoor_top = day.indoor_top or [70.0] * 24
        sun = sun_series(day, None, LAT, LON, 270)
        assert {x[0] for x, _ in fit_rows(day, sun)} == {1.0}
        day.alone_min = [60.0] * 24
        rows = fit_rows(DayInputs.from_dict(day.to_dict()), sun)
        assert rows and {(x[0], x[1], x[4]) for x, _ in rows} == {(0.0, 0.0, 1.0)}

    def _live(self, outdoor, thermostat, sun=None):
        led = TwinLedger("UTC", LAT, LON)
        led.thermostat = thermostat
        for i in range(24):
            led.record_cycle(
                NOW + timedelta(minutes=5 * i),
                indoor_temp=66.0,
                outdoor_temp=outdoor,
                hvac_mode="heat",
                target_temp=68.0,
                hvac_action="heating",
                aux_active=True,
                sun_elevation=sun,
            )
        return sum(led._open.finish().alone_min)

    def test_live_days_go_by_the_thermostats_own_limit(self):
        limit = {"comp_min_outdoor_f": 15.0, "outdoor_night_offset_f": 3.0}
        assert self._live(12.0, limit) == 120.0
        assert self._live(16.0, limit) == 0.0
        assert self._live(16.0, limit, sun=-10.0) == 120.0  # it reads lower after dark
        assert self._live(12.0, {}) == 0.0

    def test_an_export_says_so_itself(self):
        head = (
            "Timestamp,Compressor 1,Compressor 2,Compressor Mode,Auxiliary Heat 1,Auxiliary Heat 2,Fan,System Mode,"
            "Indoor Temperature,Outdoor Temperature,Setpoint Cool,Setpoint Heat,Hall - Temperature"
        )
        rows = [
            f"2026-01-15 {i // 12:02d}:{i % 12 * 5:02d}:00,{0 if i < 12 else 300},0,{'off' if i < 12 else 'heat'},"
            f"300,0,300,heat,66,10,76,68,66"
            for i in range(288)
        ]
        day = parse_beestat_csv(io.StringIO("\n".join([head, *rows])), UTC)[0]
        assert day.heat_min[:2] == [60.0, 60.0] and day.alone_min[:2] == [60.0, 0.0]
