"""The panel's checkpoint cards: nothing without a checkpoint, honest wording with one."""

from __future__ import annotations

import json

from tests.test_frontend_panel import _hass, _node_eval

NOW = 1797018600000  # 2026-12-11


def _era(**heat) -> dict:
    row = {
        "days": 27,
        "outside_range": 0,
        "before_kwh": 820.0,
        "actual_kwh": 592.0,
        "saved_kwh": 228.0,
        "saved_cost": 39.6,
        "saved_co2_g": 88000.0,
        "pct": 0.278,
        "band": 0.06,
        "settled": True,
        "days_needed": 0,
    }
    row.update(heat)
    return {"since": "2026-11-14", "trusted": True, "prior_gain": 1.08, "prior_days": 30, "heat": row}


def _payload(era=None, rate=0.18, **cp) -> dict:
    checkpoint = {
        "id": "2026-11-12",
        "date": "2026-11-12",
        "era_start": "2026-11-14",
        "kind": "envelope",
        "label": "new windows",
        "work_days": 2,
        "note": "",
        "days": 27,
        "in_work_window": False,
        "combined_with_previous": False,
        "history": [],
        "facts": [
            {"key": "time_constant", "before": 18.0, "now": 26.0, "unit": "h", "changed": True, "better": True},
            {"key": "heat_rate", "before": 1.3, "now": 1.3, "unit": "deg_per_h", "changed": False, "better": None},
            {"key": "kwh_per_hdd", "before": 1.4, "now": 1.9, "unit": "kwh_per_dd", "changed": True, "better": False},
            {"key": "something_new", "before": 1, "now": 2, "unit": "x", "changed": True, "better": True},
        ],
        "meter": {"heat": {"days_before": 35, "days_after": 23, "before": 1.42, "after": 1.03, "pct": 0.275, "settled": True}},
        "relearning": {"model_pct": 0.41, "twin_days_needed": 3},
        "can_undo": True,
    }
    checkpoint.update(cp)
    return {"twin": {"era": _era() if era is None else era, "rate": rate}, "checkpoint": checkpoint}


def _run(payload: dict, expression: str, unit: str = "°F") -> object:
    return _node_eval(f"Date.now = () => {NOW}; U = context({_hass(unit)}); const d = {json.dumps(payload)}; {expression}")


def test_nothing_is_drawn_until_the_house_has_changed():
    out = _run({"twin": {"era": None}, "checkpoint": None}, "[checkpointHome(d), checkpointCard(d), checkpointProof(d), eraFigures(d)]")
    assert out == ["", "", None, []]


def test_a_settled_saving_is_one_figure_in_one_unit():
    name, value, sub = _run(_payload(), "eraFigure(d, 'heat')")
    assert (name, value) == ("Heating", "28% less")
    assert "saved over 27 days" in sub and "kWh" not in sub  # money, since a rate is set
    name, value, sub = _run(_payload(rate=None), "eraFigure(d, 'heat')")
    assert "228 kWh saved over 27 days" in sub


def test_a_house_that_got_worse_says_more():
    era = _era(saved_kwh=-150.0, saved_cost=-27.0, pct=-0.18)
    name, value, sub = _run(_payload(era), "eraFigure(d, 'heat')")
    assert value == "18% more"
    assert "more over 27 days" in sub and "−" not in sub and "-" not in sub


def test_a_change_inside_the_margin_is_not_a_number():
    name, value, sub = _run(_payload(_era(settled=False, pct=0.03)), "eraFigure(d, 'heat')")
    assert value == "–" and sub == "Too small to tell yet, 27 days."


def test_too_few_days_says_how_many_more():
    name, value, sub = _run(_payload(_era(settled=False, days=10, days_needed=4)), "eraFigure(d, 'heat')")
    assert value == "–" and sub == "4 more days needed."


def test_weather_the_old_house_never_saw_gives_no_figure():
    name, value, sub = _run(_payload(_era(settled=False, days=0, outside_range=9, pct=None)), "eraFigure(d, 'heat')")
    assert value == "–" and "never seen in" in sub


def test_an_unchecked_old_model_gives_no_figure():
    era = _era()
    era["trusted"] = False
    name, value, sub = _run(_payload(era), "eraFigure(d, 'heat')")
    assert value == "–" and "not checked well enough" in sub


def test_cooling_appears_only_once_it_has_days():
    assert [f[0] for f in _run(_payload(), "eraFigures(d)")] == ["Heating"]
    era = _era()
    era["cool"] = dict(era["heat"], pct=0.1, saved_kwh=40.0, saved_cost=7.0)
    assert [f[0] for f in _run(_payload(era), "eraFigures(d)")] == ["Heating", "Cooling"]


def test_home_card_names_the_change_and_links_to_the_proof():
    html = _run(_payload(), "checkpointHome(d)")
    assert "Since new windows" in html and "28% less" in html
    assert 'data-goto="house"' in html and 'data-open="house-checkpoint"' in html
    assert "27 days since" in html


def test_home_card_before_any_result_is_one_line():
    era = {"since": "2026-11-14", "trusted": True, "prior_gain": 1.0, "prior_days": 30}
    html = _run(_payload(era, days=0), "checkpointHome(d)")
    assert "Learning the house again." in html and "fig-value" not in html


def test_work_window_is_said_plainly():
    html = _run(_payload(in_work_window=True), "checkpointHome(d)")
    assert "Work began" in html and "Measuring starts" in html


def test_facts_table_says_which_way_each_fact_moved():
    html = _run(_payload(), "factsTable(d.checkpoint)")
    assert "Time constant" in html and "18 h" in html and "26 h" in html
    assert html.count(">better<") == 1 and html.count(">worse<") == 1 and html.count(">about the same<") == 1
    assert "something_new" not in html  # a fact the panel has no name for is left out
    assert _run(_payload(facts=[]), "factsTable(d.checkpoint)") == ""


def test_facts_follow_the_users_unit():
    facts = [{"key": "aux_threshold", "before": 32.0, "now": 23.0, "unit": "deg", "changed": True, "better": True}]
    assert "0°" in _run(_payload(facts=facts), "factsTable(d.checkpoint)", "°C")
    assert "32°" in _run(_payload(facts=facts), "factsTable(d.checkpoint)")


def test_house_card_says_what_is_still_being_learned():
    html = _run(_payload(), "checkpointCard(d)")
    assert "Still learning: the response model is 41% covered; the savings twin needs 3 more days." in html
    done = _run(_payload(relearning={"model_pct": 0.8, "twin_days_needed": 0}), "checkpointCard(d)")
    assert "Still learning" not in done
    both = _run(_payload(combined_with_previous=True), "checkpointCard(d)")
    assert "measured together" in both


def test_the_drawer_carries_every_unit_and_the_meter_cross_check():
    key, title, body = _run(_payload(), "checkpointProof(d)")
    assert key == "house-checkpoint" and title == "Since new windows: how it is measured"
    assert "820 kWh" in body and "592 kWh" in body and "kg CO₂" not in body  # no carbon figure configured
    assert "±6%" in body
    assert "That model was within 8% of your meter." in body
    assert "The meter alone reads 28% less per degree-day." in body
    assert "35 / 23" in body
    assert "remove_checkpoint" in body


def test_the_drawer_is_plain_about_a_meter_that_cannot_say():
    meter = {"heat": {"days_before": 2, "days_after": 23}}
    _, _, body = _run(_payload(meter=meter), "checkpointProof(d)")
    assert "not enough days in the same weather" in body
    assert "The meter alone reads" not in body
    meter = {"heat": {"days_before": 30, "days_after": 23, "before": 1.4, "after": 1.37, "pct": 0.02, "settled": False}}
    _, _, body = _run(_payload(meter=meter), "checkpointProof(d)")
    assert "within day-to-day scatter" in body


def test_no_emdash_in_checkpoint_copy():
    out = _run(_payload(), "[checkpointHome(d), checkpointCard(d), checkpointProof(d)[2]].join(' ')")
    assert "—" not in out
