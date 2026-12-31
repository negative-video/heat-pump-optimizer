"""The one-page panel: each section's answer, in one unit, and silent when it has nothing to say."""

from __future__ import annotations

import json

from tests.test_frontend_panel import _hass, _node_eval

NOW = 1798675200000  # 2026-12-31T00:00:00Z
L = {"two": True, "narrow": False, "full": 1100, "wide64": 700, "side": 380, "half": 540}


def _run(payload: dict, expression: str, unit: str = "°F") -> object:
    return _node_eval(
        f"Date.now = () => {NOW}; U = context({_hass(unit)}); OPEN = new Set(); FORMS = {{}}; CHARTS = {{}};"
        f"const d = {json.dumps(payload)}; const L = {json.dumps(L)}; {expression}"
    )


def _days(n: int = 40) -> list[dict]:
    """Winter days: colder ones run longer, the coldest with backup heat."""
    out = []
    for i in range(n):
        temp = 20 + (i % 20) * 1.5
        out.append({"d": f"2026-{11 + i // 30:02d}-{1 + i % 30:02d}", "out": temp, "heat": max(0.0, 0.4 * (55 - temp)), "cool": 0, "aux": 1.0 if temp < 24 else 0, "ctl": 0, "n": 24})
    return out


def _house(**extra) -> dict:
    return {
        "generated": "2026-12-30T19:00",
        "now": {},
        "days": _days(),
        "fit": {"balance": 55, "slope": 0.4, "intercept": 0.0, "sd": 0.5},
        "model": {},
        **extra,
    }


TWIN = {"grade": "good", "gain": 1.02, "days": 30, "watts": {"heat": 3000, "cool": 2500, "aux": 9000}, "whatifs": {"base_cost": 4.0, "base_kwh": 24.0}}


def test_a_day_is_in_money_with_a_rate_then_energy_then_hours():
    """One unit per figure: the same chart, in the best unit the house can give."""
    day = '{heat: 2, cool: 0, aux: 1}'
    hours = _run(_house(), f"(u => [u.kind, u.of({day}), u.parts({day})])(dayUnit(d))")
    assert hours == ["hours", 2, [1, 1, 0]]  # backup heat runs inside the heating hours
    energy = _run(_house(twin={"watts": TWIN["watts"]}), f"(u => [u.kind, u.of({day}), u.text(1.5)])(dayUnit(d))")
    assert energy == ["kwh", 15, "1.5 kWh"]  # 2 h at 3 kW, and 1 h of 9 kW on top
    money = _run(_house(twin={"watts": TWIN["watts"]}, now={"rate": 0.2}), f"(u => [u.kind, u.of({day})])(dayUnit(d))")
    assert money == ["cost", 3.0]
    assert _run(_house(twin={"watts": TWIN["watts"]}, now={"rate": 0.2}), "dayUnit(d, true).kind") == "hours"


def test_the_house_chart_answers_in_a_sentence():
    text = _run(_house(twin={"watts": TWIN["watts"]}, now={"rate": 0.2}), "dayScatter(d, 700, dayUnit(d)).answer")
    assert "Heats below <b>55°</b>" in text
    assert "<b>€0.24</b> a day per degree" in text  # 0.4 h a degree at 3 kW and 0.20 a kWh
    assert "Cools" not in text  # no warm days, no cooling line


def test_the_house_chart_waits_for_three_days():
    out = _run(_house(days=_days(2)), "dayScatter(d, 700, dayUnit(d))")
    assert "Needs 3" in out["html"] and out["answer"] == ""


def test_weeks_compare_each_day_with_its_weather():
    out = _run(_house(twin={"watts": TWIN["watts"]}, now={"rate": 0.2}), "weeksChart(d, 1000)")
    assert "in 35 days, " in out["answer"] and "typical for the weather" in out["answer"]
    assert "Typical for the weather" in out["html"] and 'class="usual"' in out["html"]
    assert "Backup heat <b>" in out["answer"]


def test_a_change_inside_the_models_error_is_not_a_number():
    """A result smaller than the model's own error reads "too small to tell yet"."""
    advice = {
        "miss": 0.04,
        "items": [{"key": "degree", "saved_kwh": 40, "saved_cost": 7.5, "real": True, "season": "heat"}],
        "small": [{"key": "later", "saved_kwh": 9, "saved_cost": 1.6, "real": False, "minutes": 60}],
        "costs": [{"key": "no_early", "saved_kwh": -6, "saved_cost": -1.1, "real": False}],
    }
    html = _run(_house(twin=TWIN, advice=advice, now={"rate": 0.2}), "billSection(d, L)")
    assert "<b>Set the heat 1° lower</b>: about <b>€7.50</b> a month." in html
    assert html.count("too small to tell yet") >= 2
    assert "€1.60</div>" not in html and "-€1.10</div>" not in html  # never as a figure
    assert "within the model's error, ±€4.80 a month" in html  # 4% of 30 days at 4.00


def test_the_bill_is_silent_until_the_twin_is_checked():
    advice = {"miss": 0.04, "items": [{"key": "degree", "saved_kwh": 40, "saved_cost": 7.5, "real": True}], "small": [], "costs": []}
    assert _run(_house(twin={**TWIN, "grade": "poor"}, advice=advice, now={"rate": 0.2}), "billSection(d, L)") == ""
    assert _run(_house(advice=advice), "billSection(d, L)") == ""


def test_the_heating_trend_is_not_carried_far_past_what_was_measured():
    def bins(slope: float) -> dict:
        return {str(t): {"count": 30, "mean_delta": 0.5 + slope * (t - 20)} for t in range(20, 56, 5)}

    near = _run(_house(model={"chart": {"heat_1": {"bins": bins(0.05)}}}), "ratesAnswer(d)")
    assert "Trend reaches zero near <b>10°</b> (coldest measured: 20°)." in near
    far = _run(_house(model={"chart": {"heat_1": {"bins": bins(0.01)}}}), "ratesAnswer(d)")
    assert "reaches zero" not in far and "Heating: <b>+" in far


def test_the_page_survives_a_part_that_cannot_be_drawn():
    html = _run({"now": {"status": "watching", "indoor": 68}, "days": "broken"}, "renderPage(d, L, null)")
    assert "68.0° inside" in html
    assert "Could not draw this part." in html
    assert "Timeline" in html


def test_new_page_copy_is_american_and_has_no_em_dash():
    from tests.test_frontend_panel import _source

    src = _source()
    page = src[src.index("// ── The page") : src.index("// ── The element")]
    for word in ("\u2014", "grey", "colour", "behaviour", "centre"):
        assert word not in page, word
