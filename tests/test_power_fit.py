"""The whole-home-meter power fit recovers a house it was built from."""

from __future__ import annotations

import os
import random
from datetime import date, timedelta

from conftest import CC, load_module

pf = load_module(
    "custom_components.heatpump_optimizer.learning.power_fit",
    os.path.join(CC, "learning", "power_fit.py"),
)
HourRow = pf.HourRow
fit_power = pf.fit_power

STRIP_KW = 9.0


def heat_kw(outdoor: float) -> float:
    """The house's true compressor draw: flat when mild, a little more when cold."""
    return 3.3 + 0.01 * max(0.0, 45.0 - outdoor)


def cool_kw(outdoor: float) -> float:
    return 2.7 + 0.05 * max(0.0, outdoor - 75.0)


def make_house(
    days: int = 60,
    season: str = "winter",
    seed: int = 1,
    integer_kwh: bool = False,
    stamped_early: bool = False,
    dryer: bool = False,
    mini_split_kw: float = 0.0,
    strip_signal: bool = True,
) -> list:
    """Hourly rows for a synthetic house with a known heat pump."""
    rng = random.Random(seed)
    start = date(2026, 1, 5) if season == "winter" else date(2026, 7, 6)
    rows = []
    kwh_by_ts = {}
    for d in range(days):
        day = (start + timedelta(days=d)).isoformat()
        base = rng.uniform(0.6, 1.6)  # whatever is plugged in that day
        cold = rng.uniform(12.0, 48.0) if season == "winter" else rng.uniform(70.0, 82.0)
        mini_on = rng.random() < 0.4
        for h in range(24):
            ts = (d * 24 + h) * 3600
            outdoor = cold + (6.0 if 11 <= h <= 17 else 0.0) + rng.uniform(-1.5, 1.5)
            routine = {6: 0.8, 7: 1.5, 8: 0.9, 18: 1.2, 19: 1.0}.get(h, 0.0)  # mornings and dinner
            heat_h = cool_h = aux_h = 0.0
            if season == "winter":
                heat_h = min(1.0, max(0.0, (62.0 - outdoor) / 40.0) + rng.uniform(-0.1, 0.1))
                heat_h = max(0.0, heat_h)
                # Strips come in on the morning recovery of the colder days.
                if h in (6, 7) and cold < 30.0:
                    heat_h = 1.0
                    aux_h = rng.choice([0.5, 1.0])
            else:
                cool_h = min(1.0, max(0.0, (outdoor - 68.0) / 22.0 + rng.uniform(-0.1, 0.1)))
            side = {}
            other = 0.0
            if mini_split_kw and mini_on and 9 <= h <= 20:
                side["mini_split"] = 1.0
                other += mini_split_kw
            if dryer and rng.random() < 0.02:
                other += 5.0
            kwh = (
                base
                + routine
                + heat_h * heat_kw(outdoor)
                + cool_h * cool_kw(outdoor)
                + aux_h * STRIP_KW
                + other
                + rng.gauss(0.0, 0.25)
            )
            kwh = max(0.0, kwh)
            if integer_kwh:
                kwh = float(round(kwh))
            kwh_by_ts[ts] = kwh
            rows.append(HourRow(ts, day, h, None, heat_h, cool_h, aux_h if strip_signal else 0.0, outdoor, side))
    for r in rows:
        # A meter stamped an hour early files each hour's energy under the hour before.
        r.kwh = kwh_by_ts.get(r.ts + 3600) if stamped_early else kwh_by_ts[r.ts]
    return rows


def _heat(fit, outdoor):
    return fit.watts("heat", outdoor) / 1000.0


class TestRecovery:
    def test_winter_house(self):
        fit = fit_power(make_house())
        assert fit is not None
        assert abs(fit.strip_kw - STRIP_KW) < 0.5
        for outdoor in (20.0, 30.0, 40.0):
            assert abs(_heat(fit, outdoor) - heat_kw(outdoor)) < 0.35
        assert fit.r2 > 0.8
        assert all(shift == 0 for shift in fit.shifts.values())

    def test_summer_house(self):
        fit = fit_power(make_house(season="summer"))
        assert fit is not None
        assert fit.strip_kw is None
        assert abs(fit.watts("cool", 72.0) / 1000.0 - cool_kw(72.0)) < 0.35
        assert abs(fit.watts("cool", 82.0) / 1000.0 - cool_kw(82.0)) < 0.35
        assert fit.watts("heat", 30.0) is None

    def test_whole_kwh_meter(self):
        """A meter that reports whole kWh still gives the answer, with wider error."""
        fit = fit_power(make_house(days=90, integer_kwh=True))
        assert abs(fit.strip_kw - STRIP_KW) < 0.7
        assert abs(_heat(fit, 30.0) - heat_kw(30.0)) < 0.5

    def test_meter_stamped_an_hour_early(self):
        fit = fit_power(make_house(stamped_early=True))
        assert set(fit.shifts.values()) == {1}
        assert abs(fit.strip_kw - STRIP_KW) < 0.5
        assert abs(_heat(fit, 30.0) - heat_kw(30.0)) < 0.35

    def test_without_the_shift_search_it_is_wrong(self):
        """What the shift search is for: left alone, the early stamp wrecks the fit."""
        fit = fit_power(make_house(stamped_early=True), find_meter_shift=False)
        assert fit is None or fit.strip_kw is None or abs(fit.strip_kw - STRIP_KW) > 2.0

    def test_dryer_hours_do_not_bend_the_curve(self):
        fit = fit_power(make_house(days=90, dryer=True))
        assert abs(fit.strip_kw - STRIP_KW) < 0.6
        assert abs(_heat(fit, 30.0) - heat_kw(30.0)) < 0.4

    def test_side_load_gets_its_own_term(self):
        fit = fit_power(make_house(mini_split_kw=1.2))
        assert abs(fit.side["mini_split"]["kw"] - 1.2) < 0.3
        assert abs(_heat(fit, 30.0) - heat_kw(30.0)) < 0.35

    def test_morning_routine_is_not_charged_to_strips(self):
        """Strips run at 6-7 am, when the house also wakes up (1.5 kWh at 7)."""
        fit = fit_power(make_house())
        assert fit.strip_kw < STRIP_KW + 0.5

    def test_strips_without_a_signal_are_rejected_not_blended(self):
        """With no strip signal the cold bins soak up strip heat; a value that is not physical is dropped."""
        rows = make_house(strip_signal=False)
        for r in rows:  # every heating hour on a cold morning has strips, unseen
            r.aux_h = 0.0
        fit = fit_power(rows)
        assert fit.strip_kw is None
        assert all(b.kw is None or b.kw <= pf.COMPRESSOR_KW_RANGE[1] for b in fit.heat)


class TestTable:
    def test_table_feeds_the_performance_model(self):
        fit = fit_power(make_house())
        table = fit.table("heat")
        assert table and all(isinstance(k, int) for k in table)
        assert all(2500.0 < v < 4500.0 for v in table.values())
        assert fit.table("cool") == {}

    def test_empty_bins_borrow(self):
        fit = fit_power(make_house())
        warmest = fit.heat[-1]  # 55 F and up: this winter never ran there
        if warmest.hours == 0:
            assert warmest.source == "borrowed" and warmest.kw is not None
            assert warmest.mean_temp is None

    def test_to_dict_is_json_ready(self):
        import json

        json.dumps(fit_power(make_house()).to_dict())


class TestCleaning:
    def test_too_little_runtime(self):
        assert fit_power(make_house(days=2)) is None
        assert fit_power([]) is None

    def test_zero_padded_day_is_dropped(self):
        rows = make_house(days=40)
        day = rows[24 * 10].day
        for r in rows:
            if r.day == day and r.hod >= 8:
                r.kwh = 0.0  # published in part, the rest padded with zeros
        kept = pf.clean_days(rows)
        assert day not in {r.day for r in kept}
        assert fit_power(rows, find_meter_shift=False).days == 39

    def test_short_day_is_dropped(self):
        rows = [r for r in make_house(days=40) if not (r.day == "2026-01-10" and r.hod < 12)]
        assert "2026-01-10" not in {r.day for r in pf.clean_days(rows)}

    def test_unknown_strip_hours_are_left_out(self):
        rows = make_house(days=40)
        for r in rows:
            if r.day == "2026-01-12" and r.heat_h > 0:
                r.aux_h = None  # the probe was dead that day
        assert "2026-01-12" not in {r.day for r in pf.clean_days(rows)}

    def test_revised_hours_change_the_fit_input(self):
        """Nothing is cached between calls: a revised meter hour is simply refitted."""
        rows = make_house()
        first = fit_power(rows).to_dict()
        rows[100].kwh += 30.0
        assert fit_power(rows).to_dict() != first


class TestBins:
    def test_thin_bins_merge_with_a_neighbour(self):
        assert pf._group_bins([5.0, 100.0, 80.0, 0.0, 0.0, 0.0]) == [[0, 1], [2]]
        assert pf._group_bins([0.0, 0.0, 3.0, 0.0]) == [[2]]
        assert pf._group_bins([0.0] * 4) == []
        # The thinnest bin joins its bigger neighbour, and so on until none is thin.
        assert pf._group_bins([30.0, 4.0, 2.0, 40.0]) == [[0], [1, 2, 3]]


# ── Strip hours nobody saw ───────────────────────────────────────────


def _blind_house(dryer_at=None):
    """A winter house whose strips ran unseen on cold mornings."""
    rows = make_house(days=60)
    truth = {}
    for r in rows:
        cold_run = r.heat_h >= 0.5 and r.outdoor is not None and r.outdoor <= 45.0
        if cold_run:
            truth[r.ts] = r.aux_h
            r.aux_h = None  # nothing was watching
    if dryer_at is not None:
        rows[dryer_at].kwh += 5.0
    return rows, truth


class TestInferStripHours:
    def _fit(self, rows):
        # With cold heating hours hidden, the compressor is fitted on the rest.
        fit = fit_power(rows)
        assert fit is not None and fit.strip_kw is None
        return fit

    def test_finds_the_strip_mornings(self):
        rows, truth = _blind_house()
        fit = self._fit(rows)
        found = pf.infer_strip_hours(rows, fit, strip_kw=STRIP_KW)
        real = {ts for ts, h in truth.items() if h > 0}
        called = {ts for ts, h in found.items() if h > 0}
        assert real  # the house did have strip mornings
        assert len(called & real) >= 0.9 * len(real)
        assert len(called - real) <= 0.03 * len(found)
        total_true = sum(truth[ts] for ts in found)
        assert abs(sum(found.values()) - total_true) < 0.2 * total_true

    def test_never_more_than_the_compressor_ran(self):
        rows, _ = _blind_house()
        found = pf.infer_strip_hours(rows, self._fit(rows), strip_kw=STRIP_KW)
        heat = {r.ts: r.heat_h for r in rows}
        assert all(0.0 <= h <= heat[ts] + 1e-9 for ts, h in found.items())

    def test_small_loads_are_not_called_strips(self):
        """A kettle's worth of extra is below the threshold."""
        rows, truth = _blind_house()
        quiet = next(i for i, r in enumerate(rows) if r.ts in truth and truth[r.ts] == 0)
        rows[quiet].kwh += 1.5
        found = pf.infer_strip_hours(rows, self._fit(rows), strip_kw=STRIP_KW)
        assert found[rows[quiet].ts] == 0.0

    def test_a_dryer_in_a_cold_heating_hour_is_mistaken_for_strips(self):
        """The known limit: a large load looks the same from the meter."""
        rows, truth = _blind_house()
        quiet = next(i for i, r in enumerate(rows) if r.ts in truth and truth[r.ts] == 0)
        rows[quiet].kwh += 5.0
        found = pf.infer_strip_hours(rows, self._fit(rows), strip_kw=STRIP_KW)
        assert 0.3 < found[rows[quiet].ts] < 0.8  # 5 kWh reads as about half an hour of 9 kW strips

    def test_needs_a_strip_size(self):
        rows, _ = _blind_house()
        assert pf.infer_strip_hours(rows, self._fit(rows)) == {}

    def test_seen_hours_are_left_alone(self):
        rows = make_house()
        assert pf.infer_strip_hours(rows, fit_power(rows)) == {}
