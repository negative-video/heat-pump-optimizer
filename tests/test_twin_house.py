"""Tests for the twin house model (TWIN_STATS_SPEC 3.5, 3.6; Phase 1b)."""

from __future__ import annotations

import copy
import json
import math
import random
from datetime import UTC, date, datetime, timedelta
from typing import ClassVar

import pytest

from custom_components.heatpump_optimizer.engine.data_types import ForecastPoint, ScheduleEntry
from custom_components.heatpump_optimizer.engine.performance_model import PerformanceModel
from custom_components.heatpump_optimizer.engine.thermal_simulator import ThermalSimulator
from custom_components.heatpump_optimizer.engine.twin import DayInputs, run_continuous, run_scenario
from custom_components.heatpump_optimizer.engine.twin_house import (
    N_COEF,
    RECENT_MIN_DAYS,
    STORED_PULL_MIN_DAYS,
    RHYTHM_CAP_F,
    STORED_PULLS,
    TWIN_AUX_MIN_STARTS,
    TWIN_FIT_HALF_LIFE_DAYS,
    TWIN_FIT_MIN_DAYS,
    WALL_AZIMUTHS,
    Sums,
    TwinFit,
    TwinHouseModel,
    fit_rows,
    fold_of,
    follow,
    learn_aux_rule,
    solve,
    sun_position,
    sun_series,
    told_day,
)
from custom_components.heatpump_optimizer.learning.twin_ledger import TwinLedger

LAT, LON = 40.0, -80.0

# heat, heat*Tout, cool, cool*Tout, aux, k, const, roof, wall, roof_lag2, wall_lag2, all_lag8, stored heat,
# the moved air, which these days have none of (tests/test_moving_air.py), and what the blower adds to the
# stored heat's pull
TRUE_BETA = [0.4, 0.035, -6.0, 0.04, 3.0, 0.05, 0.5, 0.0, 1.2, 0.0, 0.0, 0.8, 0.06, 0.0, 0.0, 0.0, 0.0, 0.0]


def _blank_day(day: str, outdoor: list[float], **kw) -> DayInputs:
    start = datetime.fromisoformat(day).replace(tzinfo=UTC)
    n = len(outdoor)
    base = {
        "date": day,
        "start_utc": start.isoformat(),
        "hours": n,
        "outdoor": outdoor,
        "cloud": [None] * n,
        "sun_up": [None] * n,
        "indoor_start": 70.0,
        "indoor": [70.0] * n,
        "setpoints": [[0, "heat", 68.0, None]],
        "plan": [],
        "heat_min": [0.0] * n,
        "cool_min": [0.0] * n,
        "aux_min": [0.0] * n,
        "aux_runs": [],
        "covered_min": 1440.0,
        "indoor_top": [70.0] * n,
    }
    base.update(kw)
    return DayInputs(**base)


def _x(d: DayInputs, h: int, sun: list[tuple], kept: float) -> list[float]:
    seg = sun[h * 12 : (h + 1) * 12]
    sm = [sum(t[j] for t in seg) / 12 for j in range(5)]
    fh, fc, fa = d.heat_min[h] / 60, d.cool_min[h] / 60, d.aux_min[h] / 60
    tout = d.outdoor[h]
    blowing = min(fh + fc, 1.0)
    return [fh, fh * tout, fc, fc * tout, fa, tout - d.indoor[h], 1.0, *sm, kept, 0.0, 0.0, 0.0, 0.0, blowing * kept]


def _synthetic_days(n_days: int, beta: list[float], wall_az: int, first: str = "2026-06-01", seed: int = 7):
    """Days whose hourly indoor changes are exactly ``x . beta``."""
    rng = random.Random(seed)
    days: list[DayInputs] = []
    top = stored = 72.0
    prev = None
    d0 = date.fromisoformat(first)
    for k in range(n_days):
        day = (d0 + timedelta(days=k)).isoformat()
        outdoor = [75 + 12 * rng.random() + 8 * ((h - 6) % 24 > 8) for h in range(24)]
        cool = [rng.choice([0.0, 15.0, 30.0, 45.0, 60.0]) for _ in range(24)]
        heat = [0.0] * 24
        aux = [0.0] * 24
        if k % 3 == 0:  # some heating days so every column varies
            heat = [rng.choice([0.0, 20.0, 40.0]) for _ in range(24)]
            aux = [v / 2 if rng.random() < 0.3 else 0.0 for v in heat]
            cool = [0.0] * 24
        d = _blank_day(day, outdoor, heat_min=heat, cool_min=cool, aux_min=aux)
        sun = sun_series(d, prev, LAT, LON, wall_az)
        tops = [top]
        d.stored_start = stored
        for h in range(24):
            d.indoor[h] = tops[h] + rng.uniform(-0.5, 0.5)
            before, stored = stored, follow(stored, (d.indoor[h],))
            x = _x(d, h, sun, (before + stored) / 2 - d.indoor[h])
            tops.append(tops[h] + sum(a * b for a, b in zip(x, beta, strict=True)))
        d.indoor_top = tops[:24]
        d.indoor_start = tops[0]
        top = tops[24]
        days.append(d)
        prev = d
    return days


class TestSolve:
    def test_fit_recovers_parameters(self):
        rng = random.Random(1)
        s = Sums()
        for _ in range(2000):
            x = [rng.random(), rng.random() * 40, rng.random(), rng.random() * 90, rng.random()]
            x += [rng.uniform(-40, 30), 1.0] + [rng.random() for _ in range(N_COEF - 7)]
            s.add(x, sum(a * b for a, b in zip(x, TRUE_BETA, strict=True)))
        beta = s.solve()
        for got, want in zip(beta, TRUE_BETA, strict=True):
            assert got == pytest.approx(want, rel=0.01, abs=1e-3)
        assert s.rss(beta) == pytest.approx(0.0, abs=1e-6)

    def test_singular_returns_none(self):
        assert solve([[0.0] * N_COEF for _ in range(N_COEF)], [0.0] * N_COEF) is None
        assert Sums().solve() is None

    def test_batches_equal_one_fit(self):
        rng = random.Random(2)
        rows = [([rng.random() for _ in range(N_COEF)], rng.random()) for _ in range(300)]
        one, two = Sums(), Sums()
        for x, y in rows:
            one.add(x, y)
        a, b = Sums(), Sums()
        for x, y in rows[:120]:
            a.add(x, y)
        for x, y in rows[120:]:
            b.add(x, y)
        two = a.plus(b)
        assert two.solve() == pytest.approx(one.solve())

    def test_round_trip(self):
        s = Sums()
        s.add([float(i) for i in range(N_COEF)], 2.0, 0.5)
        back = Sums.from_dict(s.to_dict())
        assert back.full() == s.full()
        assert back.xty == s.xty
        assert back.yty == s.yty and back.n == s.n


class TestSunPosition:
    def test_equinox_noon_and_midnight(self):
        # Solar noon at longitude 0 on the March equinox is about 12:07 UTC.
        elev, az = sun_position(datetime(2026, 3, 20, 12, 7, tzinfo=UTC), 40.0, 0.0)
        assert elev == pytest.approx(50.0, abs=1.0)
        assert az == pytest.approx(180.0, abs=1.0)
        assert sun_position(datetime(2026, 3, 20, 0, 7, tzinfo=UTC), 40.0, 0.0)[0] < 0

    def test_west_wall_lit_in_afternoon_only(self):
        d = _blank_day("2026-06-21", [80.0] * 24)
        sun = sun_series(d, None, LAT, LON, 270)
        local_noon_step = 17 * 12  # 12:00 at -80 lon is about 17:20 UTC
        assert sun[local_noon_step - 36][1] == 0.0  # morning: wall in shade
        assert sun[local_noon_step + 48][1] > 0.2  # late afternoon: lit


class TestSunSeries:
    def test_length_and_identical_per_call(self):
        d = _blank_day("2026-06-21", [80.0] * 24)
        a = sun_series(d, None, LAT, LON, 270)
        assert len(a) == 24 * 12 + 1
        assert a == sun_series(d, None, LAT, LON, 270)

    def test_continuous_across_days(self):
        d1 = _blank_day("2026-06-21", [80.0] * 24)
        d2 = _blank_day("2026-06-22", [80.0] * 24)
        s1 = sun_series(d1, None, LAT, LON, 270)
        s2 = sun_series(d2, d1, LAT, LON, 270)
        for a, b in zip(s1[-1], s2[0], strict=True):
            assert a == pytest.approx(b, abs=1e-3)

    def test_cloud_dims_the_sun(self):
        clear = _blank_day("2026-06-21", [80.0] * 24)
        cloudy = _blank_day("2026-06-21", [80.0] * 24, cloud=[1.0] * 24)
        a = sun_series(clear, None, LAT, LON, 270)
        b = sun_series(cloudy, None, LAT, LON, 270)
        assert sum(s[0] for s in b) < 0.3 * sum(s[0] for s in a)

    def test_arms_share_the_series_but_not_state(self):
        days = _synthetic_days(2, TRUE_BETA, 270)
        model = TwinHouseModel(TRUE_BETA, 270)
        sun = sun_series(days[1], days[0], LAT, LON, 270)
        a = model.with_sun(sun, days[1].start)
        b = model.with_sun(sun, days[1].start)
        a.begin_step(days[1].start + timedelta(hours=18))
        assert a._sun != b._sun
        assert model._series is None


class TestTwinFit:
    def test_wall_azimuth_and_coefficients(self):
        days = _synthetic_days(40, TRUE_BETA, 270)
        fit = TwinFit(LAT, LON)
        fit.add_days(days)
        assert fit.wall_az == 270
        beta = fit.coefficients()
        for got, want in zip(beta, TRUE_BETA, strict=True):
            assert got == pytest.approx(want, rel=0.02, abs=0.02)

    def test_duplicate_date_counted_once(self):
        days = _synthetic_days(3, TRUE_BETA, 270)
        fit = TwinFit(LAT, LON)
        fit.add_days(days)
        n = fit.sums[0][270].n + fit.sums[1][270].n
        assert fit.add_day(days[1]) is False
        assert fit.sums[0][270].n + fit.sums[1][270].n == n

    def test_half_life_decay(self):
        days = _synthetic_days(1, TRUE_BETA, 270)
        fit = TwinFit(LAT, LON)
        fit.add_day(days[0])
        f = fold_of(days[0].date)
        n0 = fit.sums[f][270].n
        later = DayInputs.from_dict(days[0].to_dict())
        later.date = (date.fromisoformat(days[0].date) + timedelta(days=int(TWIN_FIT_HALF_LIFE_DAYS))).isoformat()
        later.start_utc = datetime.fromisoformat(later.date).replace(tzinfo=UTC).isoformat()
        assert fold_of(later.date) != f
        fit.add_day(later)
        assert fit.sums[f][270].n == pytest.approx(n0 * 0.5, rel=1e-9)
        assert fit.days[f] == pytest.approx(0.5)

    def test_older_day_added_at_decayed_weight(self):
        days = _synthetic_days(2, TRUE_BETA, 270)
        fit = TwinFit(LAT, LON)
        fit.add_day(days[1])
        fit.add_day(days[0])
        f = fold_of(days[0].date)
        rows = len(fit_rows(days[0], sun_series(days[0], None, LAT, LON, 270), days[1].indoor_top[0]))
        assert fit.sums[f][270].n == pytest.approx((rows - 1) * 0.5 ** (1 / TWIN_FIT_HALF_LIFE_DAYS), rel=0.05)

    def test_fold_models_and_minimum_data(self):
        days = _synthetic_days(40, TRUE_BETA, 270)
        fit = TwinFit(LAT, LON)
        fit.add_days(days[:10])
        assert fit.model_for(days[11]) is None  # fewer than 14 days per fold
        fit.add_days(days[10:])
        day = days[20]
        model = fit.model_for(day)
        assert model is not None
        assert model.beta == fit.coefficients(1 - fold_of(day.date))
        assert model.beta != fit.coefficients(fold_of(day.date))

    def test_unseen_mode_not_simulated(self):
        days = [d for d in _synthetic_days(60, TRUE_BETA, 270) if d.heat_h == 0]  # cooling only
        fit = TwinFit(LAT, LON)
        fit.add_days(days)
        cold = _blank_day("2026-12-01", [20.0] * 24, heat_min=[30.0] * 24)
        assert fit.model_for(cold) is None
        assert fit.model_for(days[-1]) is not None

    def test_persistence(self):
        days = _synthetic_days(30, TRUE_BETA, 270)
        fit = TwinFit(LAT, LON)
        fit.add_days(days)
        back = TwinFit.from_dict(fit.to_dict())
        assert back.coefficients() == pytest.approx(fit.coefficients())
        assert back.wall_az == fit.wall_az
        assert back.dates == fit.dates
        empty = TwinFit.from_dict({}, lat=LAT, lon=LON)
        assert empty.coefficients() is None
        assert empty.summary()["coefficients"] is None

    def test_run_continuous_with_fold_models(self):
        days = _synthetic_days(40, TRUE_BETA, 270)
        fit = TwinFit(LAT, LON)
        fit.add_days(days)
        recs = run_continuous(None, days, arms=("replay", "warmer"), model_for=fit.model_for, sun_for=fit.sun_for)
        assert all(r["simulated"] for r in recs)
        assert recs[0]["warmup"] and not recs[1]["warmup"]
        recs = run_continuous(None, days, model_for=lambda d: None)
        assert not any(r["simulated"] for r in recs)

    def test_aux_starts_collected(self):
        d = _blank_day("2026-01-10", [20.0] * 24, aux_runs=[[300, 330, 18.0, 30.0], [400, 410, 25.0]])
        fit = TwinFit(LAT, LON)
        fit.add_day(d)
        # Rows recorded before the gap was kept have none.
        assert fit.aux_starts == [[30.0, 18.0, None, None, "2026-01-10"]]

    def test_a_history_imported_again_brings_the_count_to_starts_held_without_one(self):
        """An updated home held 218 starts with no count, imported its history, and still had none."""
        ledger = TwinLedger("UTC", LAT, LON)
        ledger.fit.aux_starts = [[30.0, 18.0, None]] * 12  # as an earlier version kept them
        first = [
            _blank_day(f"2026-01-{d:02d}", [20.0] * 24, aux_runs=[[300, 330, 18.0, 240.0, None, 30.0]])
            for d in range(1, 9)
        ]
        second = [
            _blank_day(f"2026-02-{d:02d}", [20.0] * 24, aux_runs=[[300, 330, 18.0, 30.0, None, 30.0]])
            for d in range(1, 9)
        ]
        ledger.add_imported(first)
        ledger.add_imported(second)  # a second file adds to the first, and a file read twice adds nothing
        ledger.add_imported(first)
        starts = ledger.fit.aux_starts
        assert len(starts) == 16 and all(s[3] == 30.0 for s in starts)
        assert learn_aux_rule(starts)["once"] is True

    def test_an_import_with_no_counts_leaves_the_starts_alone(self):
        fit = TwinFit(LAT, LON)
        fit.aux_starts = [[30.0, 18.0, None]] * 3
        assert fit.renew_strip_starts([_blank_day("2026-01-10", [20.0] * 24, aux_runs=[[300, 330, 18.0, 30.0]])]) == 3

    def test_aux_starts_keep_the_setpoint_gap(self):
        d = _blank_day("2026-01-10", [20.0] * 24, aux_runs=[[300, 330, 18.0, 2.0, 3.5]])
        fit = TwinFit(LAT, LON)
        fit.add_day(d)
        assert fit.aux_starts == [[2.0, 18.0, 3.5, None, "2026-01-10"]]


def _noisy(days: list[DayInputs], source: str, seed: int = 3, spread: float = 0.15) -> list[DayInputs]:
    """The same days with sensor noise at the top of each hour."""
    rng = random.Random(seed)
    for d in days:
        d.source = source
        d.indoor_top = [t + rng.gauss(0, spread) for t in d.indoor_top]
    return days


class TestRecentDays:
    """The house's own recent days outweigh the rest when that predicts better."""

    # The same house read by sensors that cool faster.
    OTHER = [*TRUE_BETA[:5], 0.08, 0.2, *TRUE_BETA[7:]]

    _built: ClassVar[dict] = {}

    def _fit(self, recent_beta, n_recent=24):
        """A fit of 120 imported days and ``n_recent`` own ones, built once and copied."""
        key = (tuple(recent_beta), n_recent)
        if key not in self._built:
            old = _noisy(_synthetic_days(120, TRUE_BETA, 270, first="2026-06-01"), "import")
            new = _noisy(_synthetic_days(n_recent, recent_beta, 270, first="2026-10-01", seed=11), "live", seed=5)
            fit = TwinFit(LAT, LON)
            fit.add_days(old)
            fit.add_days(new)
            fit._cache.clear()
            self._built[key] = (fit, old, new)
        return copy.deepcopy(self._built[key])

    def test_other_sensors_make_the_older_days_count_for_less(self):
        fit, _old, new = self._fit(self.OTHER)
        assert fit.older_weight == 1.0  # nothing handed over yet
        plain = fit.coefficients()
        fit.use_recent(new)
        assert fit.older_weight < 1.0
        k = 5
        assert abs(fit.coefficients()[k] - self.OTHER[k]) < 0.5 * abs(plain[k] - self.OTHER[k])
        assert fit.summary()["older_weight"] == fit.older_weight

    def test_same_sensors_leave_every_day_alike(self):
        fit, _old, new = self._fit(TRUE_BETA)
        plain = fit.coefficients()
        fit.use_recent(new)
        assert fit.older_weight == 1.0
        assert fit.coefficients() == plain

    def test_a_few_days_are_not_enough(self):
        fit, _old, new = self._fit(self.OTHER, n_recent=2 * RECENT_MIN_DAYS - 2)
        fit.use_recent(new)
        assert fit.older_weight == 1.0

    def test_imported_days_keep_the_model_of_their_own_sensors(self):
        fit, old, new = self._fit(self.OTHER)
        fit.use_recent([*old, *new])  # imports are left out of the recent days
        assert fit.older_weight < 1.0
        day = old[-1]
        fold = 1 - fold_of(day.date)
        assert fit.model_for(day).beta == fit.coefficients(fold, recent=False)
        day = new[-1]
        fold = 1 - fold_of(day.date)
        assert fit.model_for(day).beta == fit.coefficients(fold)
        assert fit.coefficients(fold) != fit.coefficients(fold, recent=False)

    def test_a_day_is_never_judged_by_a_model_that_saw_it(self):
        fit, _old, new = self._fit(self.OTHER)
        fit.use_recent(new)
        day = new[-1]
        before = fit.model_for(day).beta
        changed = [DayInputs.from_dict(d.to_dict()) for d in new]
        changed[-1].indoor_top = [t + 5 * h for h, t in enumerate(changed[-1].indoor_top)]
        own, _w = fit._recent_fit()
        fit.use_recent(changed)
        again, _w = fit._recent_fit()
        fold = fold_of(day.date)
        assert again[fold].xty != own[fold].xty
        assert again[1 - fold].n == own[1 - fold].n
        # This day's model is made from the other fold's sums, and those did not move.
        assert again[1 - fold].xtx == own[1 - fold].xtx
        assert before is not None

    def test_a_frozen_fit_keeps_its_weighting(self):
        fit, _old, new = self._fit(self.OTHER)
        fit.use_recent(new)
        back = TwinFit.from_dict(json.loads(json.dumps(fit.to_dict())))
        assert back.older_weight == fit.older_weight
        assert back.coefficients() == pytest.approx(fit.coefficients())
        # One stored before this existed weighs every day alike.
        data = fit.to_dict()
        del data["recent"]
        assert TwinFit.from_dict(data).older_weight == 1.0

    def test_the_ledger_hands_over_its_days_and_runs_them_again(self):
        fit, _old, new = self._fit(self.OTHER)
        led = TwinLedger(UTC, LAT, LON)
        led.fit = fit
        led.inputs = {d.date: d for d in new}
        plain = led._rule_signature()
        led.share_recent()
        assert fit.older_weight < 1.0
        assert led._rule_signature() != plain
        back = TwinLedger.from_dict(led.to_dict(), UTC)
        assert back.fit.older_weight == fit.older_weight
        # Days from before a checkpoint belong to the other house.
        led.era_start = "2027-01-01"
        led.share_recent()
        assert fit.older_weight == 1.0


def _lived_in(
    n_days: int,
    pull: float = 0.25,
    dip: float = 0.0,
    first: str = "2026-01-05",
    blown: float = 0.0,
    evening: float = 0.0,
) -> list[DayInputs]:
    """Winter days of a house under a thermostat with a night setback, made five minutes at a time.

    Walls and floors pull on the air with ``pull``, and with ``blown`` more
    while the blower runs. In its last two weeks the people in it add ``evening``
    F an hour from 01:00 to 04:00 UTC, the evening where the house is and after its sun has set. While heat runs, the
    reading sits ``dip`` from the house, which these days keep no record of:
    what a real thermostat does to a fit that no made-up hourly day shows.
    """
    air = walls = 66.0
    on, moved = False, 0.0
    days = []
    for k in range(n_days):
        outdoor, indoor, tops, heat = [], [], [], []
        for h in range(24):
            readings, ran = [], 0
            tout = 38 + 10 * math.sin(2 * math.pi * (h - 9) / 24) + 8 * math.sin(2 * math.pi * (k + h / 24) / 9)
            setpoint = 69.0 if 6 <= h < 22 else 63.0
            for _ in range(12):
                moved += ((dip if on else 0.0) - moved) * (1 - math.exp(-5 / 15))
                reading = air + moved
                readings.append(reading)
                on = reading < setpoint - 0.5 or (on and reading < setpoint + 0.5)
                ran += on
                rate = 1.8 * on + 0.05 * (tout - air) + 0.4 + (pull + blown * on) * (walls - air)
                rate += evening * (1 <= h < 4 and k >= n_days - 14)
                walls += (air - walls) / 12 / 12
                air += rate / 12
            outdoor.append(tout)
            indoor.append(sum(readings) / 12)
            tops.append(readings[0])
            heat.append(5.0 * ran)
        day = (date.fromisoformat(first) + timedelta(days=k)).isoformat()
        days.append(_blank_day(day, outdoor, indoor=indoor, indoor_top=tops, indoor_start=tops[0], heat_min=heat))
    return days


def _linked(days: list[DayInputs]):
    """Each day with the one before it and the next day's first reading."""
    for i, d in enumerate(days):
        yield d, (days[i - 1] if i else None), (days[i + 1].indoor_top[0] if i + 1 < len(days) else None)


class TestStoredPull:
    """How hard the stored heat pulls on the air is taken from whole days, not from two-hour changes.

    On 20 months of a real house the fit put it at 0.02 and 0.08 on the two
    halves of the days; followed through whole days, 0.2 missed a day ahead by
    a quarter less (docs/dev/house-physics.md).
    """

    _built: ClassVar[dict] = {}

    def _fit(self, dip: float, n_days: int = 60, **house):
        key = (dip, n_days, *sorted(house.items()))
        if key not in self._built:
            days = _lived_in(n_days, dip=dip, **house)
            fit = TwinFit(LAT, LON)
            fit.add_days(days)
            fit._cache.clear()
            self._built[key] = (fit, days)
        return copy.deepcopy(self._built[key])

    def _missed(self, fit: TwinFit, days: list[DayInputs], pull) -> float:
        """Mean squared miss over ``days``, each followed by the half of the fit that never saw it."""
        total = n = 0
        for d, prev, next_top in _linked(days):
            beta = fit._solve(1 - fold_of(d.date), True, [0.0] * 4, pull=pull)
            missed = told_day(beta, d, fit.sun_for(d, prev), prev, next_top)
            total, n = total + missed[0], n + missed[1]
        return total / n

    def test_the_fit_takes_a_pull_it_is_given(self):
        days = _synthetic_days(40, TRUE_BETA, 270)
        sums = Sums()
        prev = None
        for d in days:
            for x, y in fit_rows(d, sun_series(d, prev, LAT, LON, 270)):
                sums.add(x, y)
            prev = d
        given = sums.solve(stored=(TRUE_BETA[12], 0.0))
        assert given[12] == TRUE_BETA[12]
        for got, want in zip(given, TRUE_BETA, strict=True):
            assert got == pytest.approx(want, rel=0.02, abs=0.02)
        # Given a wrong one, the rest bends to make up for it.
        assert abs(sums.solve(stored=(0.5, 0.0))[5] - TRUE_BETA[5]) > 0.005

    def test_a_day_followed_with_the_true_house_stays_on_it(self):
        fit, days = self._fit(0.0)
        assert math.sqrt(self._missed(fit, days, None)) < 0.1
        assert math.sqrt(self._missed(fit, days, (0.05, 0.0))) > 0.3

    def test_a_house_the_fit_sees_right_keeps_its_pull(self):
        fit, _days = self._fit(0.0)
        assert fit.coefficients()[12] == pytest.approx(0.25, abs=0.01)

    def test_whole_days_outvote_the_two_hour_fit(self):
        fit, days = self._fit(-0.8)
        own = fit._solve(None, True, [0.0] * 4, pull=None)[12]
        assert own < 0.12  # the reading's dip in each run hides most of the pull from it
        chosen = fit.stored_pull()
        assert chosen in STORED_PULLS and chosen[0] > own
        assert fit.coefficients()[12] == chosen[0] and fit.coefficients()[17] == chosen[1]
        assert fit.summary()["stored_pull"] == chosen
        assert self._missed(fit, days, chosen) < 0.9 * self._missed(fit, days, None)

    def test_each_half_is_judged_on_its_own_days(self):
        """A day is graded by the other half's fit, so what that fit uses must not have come from the day."""
        fit, days = self._fit(-0.8)
        chosen = [fit.stored_pull(0), fit.stored_pull(1)]
        # The other half's days now say: keep the fit's.
        fit.pull_missed[1] = [[1.0, *[9.0] * len(STORED_PULLS)] for _ in fit.pull_missed[1]]
        assert fit.stored_pull(0) == chosen[0]
        assert fit.stored_pull(1) is None
        d = next(d for d in days if fold_of(d.date) == 1)
        assert fit.model_for(d).beta[12] == chosen[0][0]

    def test_the_blower_adds_to_the_pull(self):
        """Moving air trades heat with the walls faster than still air.

        One pull for both made the real house's forecasts 3 to 9% worse an
        hour and three hours ahead on heating days: too much pull while it
        coasted, too little while it ran (docs/dev/house-physics.md).
        """
        fit, days = self._fit(0.0, pull=0.1, blown=0.3)
        still, more = fit.stored_pull()
        assert still == pytest.approx(0.1, abs=0.051) and more >= 0.2
        one = min(self._missed(fit, days, pull) for pull in STORED_PULLS if pull[1] == 0.0)
        assert self._missed(fit, days, (still, more)) < 0.8 * one
        model = fit.model_for(days[-1]).with_sun(None, days[-1].start, stored=70.0)
        blown = model.heating_delta(40.0, 66.0) - model.passive_drift(40.0, 66.0) - model._forcing(40.0)[0]
        assert blown == pytest.approx(more * 4.0)
        assert model.aux_only_delta(40.0, 66.0) - model.passive_drift(40.0, 66.0) - model._strips() == pytest.approx(
            more * 4.0
        )

    def test_a_short_forecast_counts_as_much_as_a_long_one(self):
        """Misses grow with the hours followed, so summed as they are the whole day decides alone.

        On the real house that chose a pull that served a day ahead and made
        the first three hours 8 to 10% worse while nothing ran.
        """
        fit = TwinFit(LAT, LON)
        fit.pull_days = [STORED_PULL_MIN_DAYS, STORED_PULL_MIN_DAYS]
        day_ahead, soon = 1 + STORED_PULLS.index((0.2, 0.0)), 1 + STORED_PULLS.index((0.1, 0.1))
        for half in fit.pull_missed:
            for n, own in enumerate((100.0, 40.0, 10.0)):  # the whole day, six hours, two
                half[n] = [own] * len(half[n])
            half[0][day_ahead], half[0][soon] = 70.0, 72.0
            half[-1][day_ahead], half[-1][soon] = 11.0, 9.5  # summed as they are, the day ahead still wins
        assert fit.stored_pull() == (0.1, 0.1)

    def test_a_house_whose_blower_adds_nothing_is_given_nothing(self):
        fit, _days = self._fit(-0.8)
        assert fit.stored_pull()[1] == 0.0

    def test_a_few_days_do_not_outvote_the_fit(self):
        fit, days = self._fit(-0.8)
        few = TwinFit(LAT, LON)
        few.sums, few.days = fit.sums, fit.days
        few.note_pulls(days[: 2 * STORED_PULL_MIN_DAYS - 2])
        assert few.stored_pull() is None
        assert few.coefficients()[12] < 0.12

    def test_a_day_is_followed_once(self):
        fit, days = self._fit(-0.8)
        before = copy.deepcopy(fit.pull_missed)
        assert fit.note_pulls(days) == 0
        fit.use_recent(days)
        assert fit.pull_missed == before and fit.pull_days == [30, 30]

    def test_kept_across_a_restart(self):
        fit, _days = self._fit(-0.8)
        again = TwinFit.from_dict(json.loads(json.dumps(fit.to_dict())))
        assert again.stored_pull() == fit.stored_pull()
        assert again.coefficients() == pytest.approx(fit.coefficients())
        assert again.pull_dates == fit.pull_dates

    def test_an_updated_home_starts_from_the_days_it_holds(self):
        """A fit kept by a version that never followed its days through learns from those the ledger still has."""
        fit, days = self._fit(-0.8)
        kept = json.loads(json.dumps(fit.to_dict()))
        del kept["pull"]
        old = TwinFit.from_dict(kept)
        assert old.stored_pull() is None and old.pull_days == [0, 0]
        old.use_recent(days[-40:])
        assert old.pull_days == [20, 20]
        assert old.stored_pull() == fit.stored_pull()

    def test_what_was_kept_for_other_pulls_is_dropped(self):
        fit, _days = self._fit(-0.8)
        kept = json.loads(json.dumps(fit.to_dict()))
        other = copy.deepcopy(kept)
        other["pull"]["tried"] = [0.1, 0.9]
        assert TwinFit.from_dict(other).pull_days == [0, 0]
        kept["pull"]["stretches"] = [None, 6]
        assert TwinFit.from_dict(kept).pull_days == [0, 0]


class TestDailyRhythm:
    """What the house lately does beyond the fit at each hour of the day rides on the forecast.

    On the real house a day followed from midnight ran 0.3 F warm by morning
    and 0.4 F cold by evening, whatever the stored heat's pull. The leftover
    of the last weeks at the same hour took 3 to 5% off forecasts 3 to 24 h
    ahead and centred the lean (docs/dev/house-physics.md).
    """

    _built: ClassVar[dict] = {}

    def _fit(self, **house):
        key = tuple(sorted(house.items()))
        if key not in self._built:
            days = _lived_in(40, **house)
            fit = TwinFit(LAT, LON)
            fit.add_days(days)
            fit._cache.clear()
            self._built[key] = (fit, days)
        return copy.deepcopy(self._built[key])

    def test_an_evening_habit_is_learned_at_its_hours(self):
        fit, _days = self._fit(evening=0.6)
        rhythm = fit.daily_rhythm()
        # Two of its six weeks, each hour shares with its neighbours, and the fit's sun of eight hours
        # before explains some: a part of the 0.6, at the right hours.
        assert rhythm[2] > 0.15 and min(rhythm[1:4]) > 0.05
        assert max(abs(v) for v in rhythm[6:23]) < 0.1
        assert fit.summary()["daily_rhythm"][2] == pytest.approx(rhythm[2], abs=1e-3)

    def test_a_house_with_no_habits_has_next_to_none(self):
        fit, _days = self._fit()
        assert max(abs(v) for v in fit.daily_rhythm() or [0.0]) < 0.05

    def test_the_forecast_carries_it_and_the_twin_does_not(self):
        fit, days = self._fit(evening=0.6)
        now = days[-1].start + timedelta(days=1)
        live = fit.live_model(PerformanceModel.from_defaults(), now, 66.0)
        house = live.begin_run(now, 66.0, _cold_forecast(now, 40.0))
        house.begin_step(now + timedelta(hours=2))
        evening = house.passive_drift(40.0, 66.0)
        house.rhythm = None
        house.begin_step(now + timedelta(hours=2))
        assert evening - house.passive_drift(40.0, 66.0) == pytest.approx(fit.daily_rhythm()[2])
        assert fit.model_for(days[-1]).rhythm is None

    def test_a_few_days_are_not_a_habit(self):
        fit, days = self._fit(evening=0.6)
        few = TwinFit(LAT, LON)
        few.sums, few.days = fit.sums, fit.days
        few.note_pulls(days[:4])
        assert few.daily_rhythm() is None

    def test_it_is_capped(self):
        fit, _days = self._fit(evening=0.6)
        fit.rhythm[2][0] = 100.0
        assert max(fit.daily_rhythm()) == RHYTHM_CAP_F

    def test_it_fades_when_the_house_is_no_longer_followed(self):
        fit, days = self._fit(evening=0.6)
        last = date.fromisoformat(days[-1].date)
        assert fit.daily_rhythm(last + timedelta(days=3)) is not None
        assert fit.daily_rhythm(last + timedelta(days=60)) is None

    def test_days_in_any_order_give_the_same(self):
        fit, days = self._fit(evening=0.6)
        other = TwinFit(LAT, LON)
        other.sums, other.days = fit.sums, fit.days
        other.note_pulls(days[20:])
        other.note_pulls(days)
        again = TwinFit(LAT, LON)
        again.sums, again.days = fit.sums, fit.days
        again.note_pulls(days)
        assert other.daily_rhythm() == pytest.approx(again.daily_rhythm(), abs=0.02)

    def test_kept_across_a_restart_and_learned_again_by_an_updated_home(self):
        fit, days = self._fit(evening=0.6)
        kept = json.loads(json.dumps(fit.to_dict()))
        assert TwinFit.from_dict(kept).daily_rhythm() == pytest.approx(fit.daily_rhythm())
        del kept["pull"]["rhythm"]  # followed its days before their leftover was kept
        old = TwinFit.from_dict(kept)
        assert old.daily_rhythm() is None
        old.use_recent(days)
        assert old.daily_rhythm() == pytest.approx(fit.daily_rhythm(), abs=0.02)


class TestAuxRule:
    def test_learned_from_starts(self):
        starts = [[30.0, 10.0 + i] for i in range(20)] + [[180.0, 31.0]]
        rule = learn_aux_rule(starts)
        assert rule["runtime_min"] == 30.0
        assert rule["lockout_f"] == pytest.approx(29.0)  # index int(0.99 * 20) of 21 sorted values

    def test_gap_rule_needs_enough_quick_starts(self):
        """Strips that came on at once were brought in by the gap to the setpoint."""
        slow = [[35.0, 20.0 + i % 5, 1.0] for i in range(12)]
        quick = [[0.0, 22.0, gap] for gap in (3.0, 3.5, 4.0, 4.0, 5.0, 6.0)]
        rule = learn_aux_rule(slow + quick)
        assert rule["gap_f"] == 3.0
        assert rule["runtime_min"] == 35.0  # the quick starts do not drag the runtime down
        assert "gap_f" not in learn_aux_rule(slow + quick[:3])

    def test_old_rows_without_a_gap_still_learn_the_runtime(self):
        rule = learn_aux_rule([[30.0, 10.0 + i] for i in range(20)])
        assert rule["runtime_min"] == 30.0 and "gap_f" not in rule

    def test_too_few_starts(self):
        assert learn_aux_rule([[30.0, 20.0]] * (TWIN_AUX_MIN_STARTS - 1)) is None


def _cold_forecast(start: datetime, outdoor: float) -> list[ForecastPoint]:
    return [ForecastPoint(time=start + timedelta(minutes=30 + 60 * h), outdoor_temp=outdoor) for h in range(4)]


class TestSimulatorHooks:
    START = datetime(2026, 1, 10, tzinfo=UTC)

    def _run(self, model, outdoor=20.0, start_temp=60.0, target=68.0, hours=3):
        sched = [
            ScheduleEntry(
                start_time=self.START, end_time=self.START + timedelta(hours=hours), target_temp=target, mode="heat"
            )
        ]
        return ThermalSimulator(model).simulate(start_temp, _cold_forecast(self.START, outdoor), sched)

    def test_begin_step_once_per_step(self):
        calls = []

        class Counting(TwinHouseModel):
            def begin_step(self, time):
                calls.append(time)

        pts = self._run(Counting(TRUE_BETA, 270))
        assert calls == [p.time for p in pts]

    def test_rates_are_read_at_the_reading_they_were_fitted_on(self):
        """The fit takes its indoor temperature from the sensors, blown air and all.

        Read at the house without it, each cooling run leaked and drew on the
        walls as if 1.7 F warmer than the fit had seen it, and cooling days
        came out a third of a degree cold once the stored heat pulled its weight.
        """
        read_at, followed = [], []

        class Watching(TwinHouseModel):
            def cooling_delta(self, outdoor_temp, indoor_temp=None):
                read_at.append(indoor_temp)
                return super().cooling_delta(outdoor_temp, indoor_temp)

            def end_step(self, indoor):
                followed.append(indoor)
                super().end_step(indoor)

        beta = [0, 0, -3.0, 0, 0, 0.05, 0.2, 0, 0, 0, 0, 0, 0.2]
        model = Watching(beta, 270, air={"cool": {"f": [-1.0, -0.5], "runs": 20}})
        sched = [
            ScheduleEntry(
                start_time=self.START, end_time=self.START + timedelta(hours=2), target_temp=60.0, mode="cool"
            )
        ]
        pts = ThermalSimulator(model).simulate(76.0, _cold_forecast(self.START, 90.0), sched)
        assert all(p.hvac_running for p in pts)
        assert pts[-1].house_temp - pts[-1].indoor_temp > 1.2  # the draught has the reading well under the house
        assert read_at == pytest.approx([p.indoor_temp for p in pts], abs=0.006)
        assert followed[:-1] == pytest.approx([p.indoor_temp for p in pts[1:]], abs=0.006)

    def test_runtime_aux_engages_at_r_minutes(self):
        slow = [0.1, 0.0, 0, 0, 0.5, 0.0, 0.0, 0, 0, 0, 0, 0]  # +0.1 F/hr heat, +0.6 with aux
        model = TwinHouseModel(slow, 270, aux_rule={"runtime_min": 30, "lockout_f": 32.0})
        pts = self._run(model)
        aux = [p.aux_running for p in pts]
        assert aux[:6] == [False] * 6
        assert all(aux[6:])

    def test_no_aux_above_lockout(self):
        slow = [0.1, 0.0, 0, 0, 0.5, 0.0, 0.0, 0, 0, 0, 0, 0]
        model = TwinHouseModel(slow, 270, aux_rule={"runtime_min": 30, "lockout_f": 32.0})
        assert not any(p.aux_running for p in self._run(model, outdoor=40.0))

    def test_aux_drops_at_target(self):
        fast = [1.0, 0.0, 0, 0, 20.0, 0.0, 0.0, 0, 0, 0, 0, 0]  # strips reach target fast
        model = TwinHouseModel(fast, 270, aux_rule={"runtime_min": 30, "lockout_f": 32.0})
        pts = self._run(model, start_temp=66.0)
        for p in pts:
            if p.aux_running:
                assert p.indoor_temp < 68.0
        assert any(p.aux_running for p in pts)
        assert any(p.hvac_running and not p.aux_running and p.indoor_temp >= 68.0 for p in pts)

    def test_performance_model_unchanged(self):
        model = PerformanceModel.from_defaults()
        pts = self._run(model)
        assert not hasattr(model, "aux_rule")
        assert len(pts) == 37

    def test_mock_models_ignore_hooks(self):
        from unittest.mock import MagicMock

        mock = MagicMock()
        mock.heat_differential = 1.0
        mock.cool_differential = 1.0
        mock.heat_balance_point = 25.0
        mock.heating_delta.return_value = 1.0
        mock.passive_drift.return_value = -0.5
        mock.aux_heating_delta.return_value = 1.0
        pts = self._run(mock)
        assert pts  # a MagicMock aux_rule is not a dict, so the droop rule runs


class TestRunScenarioWithSun:
    def test_sun_changes_drift_only_when_given(self):
        d = _blank_day("2026-06-21", [85.0] * 24, setpoints=[[0, "off", None, None]], indoor_start=75.0)
        model = TwinHouseModel(TRUE_BETA, 270)
        dark = run_scenario(model, d, d.setpoints, 75.0, None)
        lit = run_scenario(model, d, d.setpoints, 75.0, sun_series(d, None, LAT, LON, 270))
        assert lit.end_temp > dark.end_temp

    def test_every_azimuth_fitted(self):
        fit = TwinFit(LAT, LON)
        assert set(fit.sums[0]) == set(WALL_AZIMUTHS)
        assert TWIN_FIT_MIN_DAYS == 14
