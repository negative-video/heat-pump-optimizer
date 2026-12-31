"""Render the sidebar panel in headless Chromium and check what it shows.

The harness (tests/panel_render/) mounts the panel with a fake hass and a fake
dashboard payload, light and dark, at desktop and phone widths, in °F and °C,
in every range and view of the page, and with every drawer open. It needs node with the playwright module and a
browser; CI installs only Python, so there the test is skipped.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

import pytest

from tests.conftest import CC

HERE = os.path.dirname(os.path.abspath(__file__))
HARNESS = os.path.join(HERE, "panel_render", "render.js")
PANEL = os.path.join(CC, "frontend", "panel.js")
VIEWS = ("page", "weeks", "months", "plan", "hours", "rates", "power", "open")


@pytest.fixture(scope="module")
def report() -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available")
    probe = subprocess.run([node, "-e", "require('playwright')"], capture_output=True, text=True, timeout=60)
    if probe.returncode != 0:
        pytest.skip("the playwright module is not installed for node")
    run = subprocess.run([node, HARNESS, PANEL], capture_output=True, text=True, timeout=300)
    assert run.returncode == 0, run.stderr[-2000:]
    out = json.loads(run.stdout.strip().splitlines()[-1])
    if "skip" in out:
        pytest.skip(out["skip"])
    return {r["name"]: r for r in out["runs"]}


def test_every_view_renders_without_errors(report):
    for name, run in report.items():
        assert run["errors"] == [], (name, run["errors"])
        assert set(run["views"]) == set(VIEWS)
        for view, info in run["views"].items():
            assert info["overflow"] <= 0, f"{name}/{view} scrolls sideways by {info['overflow']}px"
            assert info["smallest"] >= 11, f"{name}/{view} has {info['smallest']}px text"
            assert info["collisions"] == [], f"{name}/{view} prints chart labels over each other: {info['collisions']}"
            assert "could not be drawn" not in info["text"], f"{name}/{view}"
            for junk in ("undefined", "NaN", "[object"):
                assert junk not in info["text"], f"{name}/{view} shows {junk}"


def test_one_page_in_home_assistants_frame(report):
    for name, run in report.items():
        assert run["title"] == "Heat Pump"
        assert run["ws"] == {"type": "heatpump_optimizer/dashboard"}
        narrow = "390" in name
        assert run["menu"] == f"true:{str(narrow).lower()}", name
        assert run["sections"][:2] == ["sec-time", "sec-house"], name
    assert report["light-1280"]["sections"] == ["sec-time", "sec-house", "sec-bill", "sec-proof"]


def test_now_says_what_is_happening_and_what_comes_next(report):
    now = report["light-1280"]["views"]["page"]["now"]
    for text in (
        "Controlling",
        "67.5° inside, 44° out, heating. $1.35 today.",
        "Thermostat 68°. Next: 64° at 10:00 PM.",
        "Turn off control",
    ):
        assert text in now, text
    assert "starts next" not in now  # it is running


def test_each_section_answers_above_its_chart(report):
    run = report["light-1280"]["views"]
    page = run["page"]
    assert "Ran 8.8 h in the last 24 h." in page["time"]
    assert "Indoor °F" in page["time"] and "Running, % of the hour" in page["time"]
    assert "Heating ran" in page["time"] and "Expected to run" in page["time"]
    assert "in 35 days, " in run["weeks"]["time"] and "typical for the weather" in run["weeks"]["time"] and "Cost per day" in run["weeks"]["time"]
    assert "last 12 full months" in run["months"]["time"] and "Cost per month, today's rate" in run["months"]["time"]
    for text in (
        "Heats below 56°: $0.23 a day per degree.",
        "heat pump alone",
        "backup heat on top",
        "next 24 h:",
        "time constant",
    ):
        assert text in page["house"], text
    assert "Hours run per day" in run["hours"]["house"] and "Last 30 days: " in run["hours"]["house"]
    assert "Heating: +2.0°/h at 50°" in run["rates"]["house"]
    assert "reaches zero" not in run["rates"]["house"]  # far colder than anything measured
    assert "Backup heat: +8.9 kW" in run["power"]["house"]
    for text in (
        "3 changes would save. Largest: set the heat 1° lower, about $8.59 a month.",
        "too small to tell yet",
        "Against holding 68°: $8.74",
        "Saved by control: $5.47",
        "Modeled; within 4% of your meter over 30 days.",
    ):
        assert text in page["bill"], text
    assert "Indoor forecast: ±0.3° at 1 h" in page["proof"]
    # Model facts are one click down: closed, a drawer shows its name and nothing else.
    assert "Parameter" not in page["text"] and "Model coverage" not in page["text"].split("Learning")[0]


def test_the_deeper_figures_are_in_the_drawers(report):
    run = report["light-1280"]["views"]["open"]
    for text in ("warm-ups in the last", "Morning warm-ups", "Plan by hour"):
        assert text in run["time"], text
    for text in ("Table by outdoor temperature", "Draw while running", "Model parameters", "Record a change to the house"):
        assert text in run["house"], text
    for text in (
        "Cost of a degree by outdoor temperature",
        # What a setback of each depth saves, and where it turns.
        "Night setback by depth",
        "your schedule",
        "Saves most at 4°, $8.10 a month, 8.1% of heating. Deeper loses it warming back up.",
        "Backup heat: 0.3 h a day with no setback, 2.1 h at 8°.",
        "In money, kWh and CO₂",
    ):
        assert text in run["bill"], text
    for text in ("Model vs. meter by day", "Meter check", "Forecast bias by hour of day", "Inputs"):
        assert text in run["proof"], text
    # A curve that goes flat is said so.
    flat = report["checkpoint-1280"]["views"]["open"]["bill"]
    assert "Saves $4.20 a month from 4° on, 4.1% of heating. The house never cools further." in flat
    assert "loses it warming" not in flat


def test_time_charts_have_a_crosshair(report):
    views = report["light-1280"]["views"]
    assert views["page"]["crosshairs"] == ["today"]
    assert views["weeks"]["crosshairs"] == ["weeks"]
    assert views["months"]["crosshairs"] == ["months"]
    assert set(views["open"]["crosshairs"]) == {"today", "aux-days", "twin-daily"}


def test_celsius_install_shows_one_unit(report):
    run = report["celsius-1280"]["views"]
    for view, info in run.items():
        assert "°F" not in info["text"], view
    assert "Indoor °C" in run["page"]["time"]
    assert "19,7° inside" in run["page"]["now"]
    assert re.search(r"1,35\s€", run["page"]["now"])  # the locale's decimal comma and currency
    assert "Against holding 20,0°" in run["page"]["bill"]


def test_a_new_install_says_what_is_missing(report):
    page = report["fresh-1280"]["views"]["page"]
    for text in ("Watching", "The thermostat is not changed.", "Turn on control", "Add an electricity rate"):
        assert text in page["now"], text
    assert "$" not in page["now"] and "kWh today." in page["now"]  # no cost without a rate
    assert "Heat next about 4:20 PM, between 3:30 PM and 6:20 PM." in page["now"]
    for text in ("Learning", "about 1 day to go", "about 21 days to go"):
        assert text in page["text"], text
    # Learning comes before the charts until there are savings to show.
    assert page["text"].index("about 1 day to go") < page["text"].index("Timeline")
    assert page["text"].count("The twin needs about 14 more days of data.") == 1  # said once
    assert page["bill"] == ""  # nothing to say, nothing shown
    assert "Since " not in page["text"]  # no checkpoint, no card
    assert "Meter check" in page["proof"]  # in the drawer until it has a result


def test_a_checkpoint_shows_the_change_and_holds_back_early(report):
    run = report["checkpoint-1280"]["views"]
    for text in ("Since new windows", "25% less", "How we know"):
        assert text in run["page"]["text"], text
    for text in ("Since new windows", "Before", "Now", "method"):
        assert text in run["open"]["house"], text
    early = report["checkpoint-early-390"]["views"]["page"]["text"]
    assert "Since new windows" in early and "more days needed" in early
    assert "% less" not in early.split("Since new windows")[1].split("How we know")[0]


def test_keyboard_touch_and_control(report):
    run = report["light-1280"]
    assert run["rangePressed"] == "true" and run["storedRange"] == "weeks"
    assert run["lensPressed"] == "true" and run["storedLens"] == "rates"
    assert run["drawerBefore"] == 0 and run["drawerAfter"] == 1  # drawn when opened
    assert run["readoutMoved"] is True
    assert run["crossShown"] == "visible"
    assert run["focusKept"] == "today"
    assert 0 <= run["jumped"] <= 200  # below the sticky header
    assert run["service"] == ["switch", "turn_off", "switch.heat_pump_optimizer_control"]
