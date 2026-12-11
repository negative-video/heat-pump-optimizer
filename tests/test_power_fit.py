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


# ── The meter's review of flagged strip hours ────────────────────────


def _quiet_heating_hours(rows, n, seed=5):
    """Cold full hours of heating with no strips, on days that had none at all."""
    strip_days = {r.day for r in rows if r.aux_h}
    pool = [r for r in rows if r.day not in strip_days and r.heat_h >= 0.6 and r.outdoor <= 40.0 and r.hod not in (6, 7)]
    return random.Random(seed).sample(pool, n)


class TestReview:
    def test_a_false_strip_run_is_thrown_out(self):
        rows = make_house()
        planted = _quiet_heating_hours(rows, 6)
        for r in planted:
            r.aux_h = r.heat_h  # a probe that called strips on plain compressor heat
        review = pf.review_strips(rows, fit_power(rows))
        assert all(review[r.ts].verdict == "rejected" for r in planted)
        assert all(review[r.ts].strips < 0.1 for r in planted)

    def test_real_strip_hours_are_confirmed_and_left_alone(self):
        rows = make_house()
        review = pf.review_strips(rows, fit_power(rows))
        real = [r for r in rows if r.aux_h]
        assert real
        wrong = [r for r in real if review[r.ts].verdict == "rejected"]
        assert len(wrong) <= 0.03 * len(real)
        kept = [r for r in real if review[r.ts].verdict == "confirmed"]
        assert all(review[r.ts].strips == r.aux_h for r in kept)
        assert not {ts for ts in pf.strip_labels(review)} & {r.ts for r in kept}

    def test_the_thermostats_own_count_is_never_changed(self):
        rows = make_house()
        planted = _quiet_heating_hours(rows, 6)
        for r in rows:
            r.aux_trusted = r.heat_h > 0
        for r in planted:
            r.aux_h = r.heat_h
        review = pf.review_strips(rows, fit_power(rows))
        assert all(review[r.ts].verdict == "trusted" for r in planted)
        assert pf.strip_labels(review) == {}

    def test_a_strip_hour_the_signal_missed_is_found(self):
        rows = make_house()
        missed = [r for r in rows if r.aux_h == 1.0][:8]
        truth = {r.ts: r.aux_h for r in missed}
        for r in missed:
            r.aux_h = 0.0
        review = pf.review_strips(rows, fit_power(rows), strip_kw=STRIP_KW)
        found = [r for r in missed if review[r.ts].verdict == "missed"]
        assert len(found) >= 7
        assert all(abs(review[r.ts].strips - truth[r.ts]) < 0.25 for r in found)

    def test_a_modest_excess_is_reported_but_not_relabelled(self):
        """Hours a signal called clear need a full strip's worth before they change."""
        rows = make_house()
        (quiet,) = _quiet_heating_hours(rows, 1)
        quiet.kwh += 3.0  # a third of the strips: could be anything
        review = pf.review_strips(rows, fit_power(rows))
        assert review[quiet.ts].verdict == "possible"
        assert quiet.ts not in pf.strip_labels(review)

    def test_a_house_that_is_cold_all_day_every_day(self):
        """No mild hours anywhere: the day's own tightest half sets the level."""
        rng = random.Random(11)
        rows, truth = [], {}
        for d in range(40):
            day = (date(2026, 1, 5) + timedelta(days=d)).isoformat()
            base = rng.uniform(0.6, 1.6)
            for h in range(24):
                ts = (d * 24 + h) * 3600
                outdoor = rng.uniform(10.0, 28.0)
                strips = 1.0 if h in (6, 7) and d % 3 == 0 else 0.0
                truth[ts] = strips
                heat_h = 1.0 if strips else rng.uniform(0.5, 1.0)
                kwh = base + heat_h * heat_kw(outdoor) + strips * STRIP_KW + rng.gauss(0.0, 0.25)
                rows.append(HourRow(ts, day, h, kwh, heat_h, 0.0, None, outdoor, {}))
        # The review is handed a compressor fitted with the strips in view.
        seen = [HourRow(r.ts, r.day, r.hod, r.kwh, r.heat_h, 0.0, truth[r.ts], r.outdoor, {}) for r in rows]
        found = pf.infer_strip_hours(rows, fit_power(seen), strip_kw=STRIP_KW)
        real = {ts for ts, h in truth.items() if h > 0}
        called = {ts for ts, h in found.items() if h > 0}
        assert len(called & real) >= 0.9 * len(real)
        assert len(called - real) <= 0.03 * len(found)

    def test_short_flags_are_not_judged(self):
        """A few flagged minutes are too little energy to tell from noise."""
        rows = make_house()
        (quiet,) = _quiet_heating_hours(rows, 1)
        quiet.aux_h = 0.1
        review = pf.review_strips(rows, fit_power(rows))
        assert review[quiet.ts].verdict == "unchecked"
        assert review[quiet.ts].strips == 0.1


class TestFitAndReview:
    def _noisy(self):
        rows = make_house(days=90)
        truth = {r.ts: r.aux_h for r in rows}
        self.planted_h = 0.0
        for r in _quiet_heating_hours(rows, 25):
            r.aux_h = r.heat_h
            self.planted_h += r.heat_h
        return rows, truth

    def test_false_flags_no_longer_drag_the_strip_size_down(self):
        rows, _ = self._noisy()
        raw = fit_power(rows)
        fit, labels, days = pf.fit_and_review(rows)
        assert abs(fit.strip_kw - STRIP_KW) < abs(raw.strip_kw - STRIP_KW)
        assert abs(fit.strip_kw - STRIP_KW) < 0.5
        assert sum(1 for h in labels.values() if h < 0.1) >= 23

    def test_daily_summary_adds_up(self):
        rows, truth = self._noisy()
        fit, labels, days = pf.fit_and_review(rows)
        assert len(days) == 90
        for d in days:
            assert abs(d["heat_pump"] + d["strips"] + d["other"] - d["kwh"]) < 0.11
        assert sum(d["rejected_h"] for d in days) > 0.9 * self.planted_h
        true_h = sum(truth.values())
        assert abs(sum(d["strips_h"] for d in days) - true_h) < 0.1 * true_h

    def test_last_reviews_labels_are_the_starting_point(self):
        rows, _ = self._noisy()
        fit, labels, _ = pf.fit_and_review(rows)
        again, labels2, _ = pf.fit_and_review(rows, labels)
        assert labels2 == labels
        assert again.to_dict() == fit.to_dict()

    def test_too_little_history_is_no_fit(self):
        assert pf.fit_and_review(make_house(days=3)) == (None, {}, [])

    def test_no_signal_at_all_gets_the_energy_but_claims_no_strip_size(self):
        """Hours sized with the configured guess cannot then teach the size."""
        rows, truth = _blind_house()
        fit, labels, days = pf.fit_and_review(rows, None, 10.0)  # configured guess, a little off
        assert fit.strip_kw is None
        true_kwh = sum(truth.values()) * STRIP_KW
        assert abs(sum(labels.values()) * 10.0 - true_kwh) < 0.2 * true_kwh
        assert abs(sum(d["strips"] for d in days) - true_kwh) < 0.2 * true_kwh
        # The cold hours the meter cleared now teach the compressor its cold draw.
        assert abs(fit.watts("heat", 20.0) / 1000.0 - heat_kw(20.0)) < 0.5


class TestCurve:
    def test_draw_between_bands_is_interpolated(self):
        fit = fit_power(make_house(days=120))
        knots = fit._knots("heat")
        assert len(knots) >= 2
        (t0, w0), (t1, w1) = knots[0], knots[1]
        mid = fit.watts("heat", (t0 + t1) / 2.0) / 1000.0
        assert abs(mid - (w0 + w1) / 2.0) < 1e-6

    def test_flat_beyond_the_coldest_and_warmest_band(self):
        fit = fit_power(make_house(days=120))
        knots = fit._knots("heat")
        assert abs(fit.watts("heat", -40.0) / 1000.0 - knots[0][1]) < 1e-9
        assert abs(fit.watts("heat", 120.0) / 1000.0 - knots[-1][1]) < 1e-9


# ── Appliances that are always on, or on together ────────────────────


def _with_appliances(rows, pattern):
    """Rows whose last ten days carry side loads; ``pattern(row)`` gives each load's hours on."""
    recent = sorted({r.day for r in rows})[-10:]
    for r in rows:
        if r.day in recent:
            r.side = pattern(r)
    return rows


class TestSideLoadsThatCannotBeSeparated:
    def test_always_on_appliances_do_not_cost_the_fit(self):
        """A fish tank and a refrigerator, on every hour but for a restart's partial one."""

        def always(r):
            on = 0.92 if (r.hod == 7 and r.day.endswith("3")) else 1.0
            return {"fish_tank": on, "refrigerator": on, "media_center": on}

        fit = fit_power(_with_appliances(make_house(), always))
        assert fit is not None
        assert fit.side == {}  # nothing to learn about them
        assert abs(fit.strip_kw - STRIP_KW) < 0.5
        assert abs(_heat(fit, 30.0) - heat_kw(30.0)) < 0.35

    def test_two_loads_that_switch_together_share_one_term(self):
        def together(r):
            on = 1.0 if 9 <= r.hod <= 16 and int(r.day[-1]) % 2 == 0 else 0.0
            return {"amp": on, "projector": on}

        rows = _with_appliances(make_house(), together)
        for r in rows:
            r.kwh += 2.0 * r.side.get("amp", 0.0)
        fit = fit_power(rows)
        assert fit is not None
        assert list(fit.side) == ["amp"]
        assert abs(fit.side["amp"]["kw"] - 2.0) < 0.5

    def test_an_unsolvable_appliance_term_is_dropped_not_fatal(self, monkeypatch):
        """Whatever slips past the checks, the heat pump still gets its fit."""
        monkeypatch.setattr(pf, "SIDE_SAME_CORRELATION", 2.0)  # let identical columns through

        def together(r):
            on = 1.0 if 9 <= r.hod <= 16 and int(r.day[-1]) % 2 == 0 else 0.0
            return {"amp": on, "projector": on}

        fit = fit_power(_with_appliances(make_house(), together))
        assert fit is not None and fit.side == {}
        assert abs(_heat(fit, 30.0) - heat_kw(30.0)) < 0.35


# ── Hours that do not match what the fit knows ───────────────────────


def _plant(rows, picked, kwh):
    for r in picked:
        r.kwh += kwh


class TestHoursThatDoNotMatch:
    def test_a_dryer_over_the_strips_does_not_move_the_strip_size(self):
        rows = make_house()
        strip_hours = [r for r in rows if r.aux_h]
        planted = random.Random(3).sample(strip_hours, len(strip_hours) // 3)
        _plant(rows, planted, 4.5)
        plain = fit_power(rows)
        assert plain.strip_kw - STRIP_KW > 0.5  # the robust fit alone is pulled
        fit, _, days = pf.fit_and_review(rows)
        assert abs(fit.strip_kw - STRIP_KW) < 0.3
        assert abs(_heat(fit, 30.0) - heat_kw(30.0)) < 0.3
        # The strip time itself stands: the signal saw it.
        assert abs(sum(d["strips_h"] for d in days) - sum(r.aux_h for r in rows)) < 0.5

    def test_the_hour_is_marked_and_its_extra_energy_reported(self):
        rows = make_house()
        strip_hours = [r for r in rows if r.aux_h == 1.0]
        planted = random.Random(3).sample(strip_hours, 6)
        _plant(rows, planted, 4.5)
        fit, _, days = pf.fit_and_review(rows)
        review = pf.review_strips(rows, fit)
        for r in planted:
            check = review[r.ts]
            assert check.odd and check.strips == 1.0
            assert abs(check.extra_kwh - 4.5) < 1.5
        others = [c for ts, c in review.items() if c.strips > 0 and ts not in {r.ts for r in planted}]
        assert sum(1 for c in others if c.odd) <= 2
        by_day = {d["d"]: d for d in days}
        assert all(by_day[r.day]["extra"] >= 3.0 for r in planted)

    def test_strips_the_meter_never_saw_are_not_fitted(self):
        """A trusted count is left standing, but an hour that plainly lacks its energy teaches nothing."""
        rows = make_house()
        for r in rows:
            r.aux_trusted = r.heat_h > 0
        quiet = _quiet_heating_hours(rows, 12)
        for r in quiet:
            r.aux_h = 1.0  # reported, never drawn
        fit, labels, _ = pf.fit_and_review(rows)
        assert labels == {}
        assert abs(fit.strip_kw - STRIP_KW) < 0.4

    def test_a_dryer_in_the_cooling_season_is_set_aside(self):
        rows = make_house(season="summer")
        cooling = [r for r in rows if r.cool_h >= 0.3]
        _plant(rows, random.Random(4).sample(cooling, len(cooling) // 6), 4.5)
        plain = fit_power(rows)
        fit, labels, _ = pf.fit_and_review(rows)
        assert labels == {}
        truth = cool_kw(78.0)
        assert abs(fit.watts("cool", 78.0) / 1000.0 - truth) < 0.15
        assert abs(fit.watts("cool", 78.0) / 1000.0 - truth) < abs(plain.watts("cool", 78.0) / 1000.0 - truth)
        assert fit.hours < plain.hours

    def test_a_big_load_in_a_mild_hour_is_not_called_strips(self):
        rows = make_house()
        mild = [r for r in rows if not r.aux_h and r.heat_h >= 0.3 and 40.0 <= r.outdoor <= 50.0]
        cold = [r for r in rows if not r.aux_h and r.heat_h >= 0.7 and r.outdoor <= 26.0 and r.hod not in (6, 7)]
        planted_mild = random.Random(5).sample(mild, 8)
        planted_cold = random.Random(5).sample(cold, 8)
        _plant(rows, planted_mild + planted_cold, 7.0)
        fit, labels, _ = pf.fit_and_review(rows)
        review = pf.review_strips(rows, fit)
        # Strips have only ever run below freezing here, so the mild hours are something else.
        assert all(review[r.ts].verdict == "possible" and review[r.ts].strips == 0.0 for r in planted_mild)
        assert not any(r.ts in labels for r in planted_mild)
        # Where strips do run, the same load cannot be told from them.
        assert sum(1 for r in planted_cold if review[r.ts].verdict == "missed") >= 6

    def test_a_clean_house_keeps_nearly_every_hour(self):
        rows = make_house()
        plain = fit_power(rows)
        fit, _, _ = pf.fit_and_review(rows)
        assert fit.hours >= 0.98 * plain.hours
        assert abs(fit.strip_kw - plain.strip_kw) < 0.15

    def test_the_review_settles(self):
        rows = make_house(dryer=True)
        fit, labels, _ = pf.fit_and_review(rows)
        again, labels2, _ = pf.fit_and_review(rows, labels)
        assert labels2 == labels
        assert abs(again.strip_kw - fit.strip_kw) < 0.02
