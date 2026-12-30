"""Render the sidebar panel in headless Chromium and check what it shows.

The harness (tests/panel_render/) mounts the panel with a fake hass and a fake
dashboard payload, light and dark, at desktop and phone widths, in °F and °C,
and clicks through every tab. It needs node with the playwright module and a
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
TABS = ("home", "today", "house", "energy", "savings")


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


def test_every_tab_renders_without_errors(report):
    for name, run in report.items():
        assert run["errors"] == [], (name, run["errors"])
        assert set(run["tabs"]) == set(TABS)
        for tab, info in run["tabs"].items():
            assert info["overflow"] <= 0, f"{name}/{tab} scrolls sideways by {info['overflow']}px"
            assert info["smallest"] >= 11, f"{name}/{tab} has {info['smallest']}px text"
            assert "bucketed" not in info["text"]


def test_home_is_the_default_and_the_frame_is_home_assistants(report):
    for name, run in report.items():
        assert run["defaultTab"] == "home", name
        assert run["title"] == "Heat Pump"
        assert run["ws"] == {"type": "heatpump_optimizer/dashboard"}
        narrow = "390" in name
        assert run["menu"] == f"true:{str(narrow).lower()}", name


def test_key_text_on_each_tab(report):
    run = report["light-1280"]["tabs"]
    home = run["home"]["text"]
    for text in (
        "Controlling",
        "Turn off control",
        "Today so far",
        "$1.35",
        "$5.47",
        "Against holding 68°",
        "How we know",
        "Learning",
    ):
        assert text in home, text
    assert "Last 24 hours and next 24" in run["today"]["text"]
    assert "Indoor °F" in run["today"]["text"]
    assert "Running, % of the hour" in run["today"]["text"]
    assert "Heating ran" in run["today"]["text"] and "Expected to run" in run["today"]["text"]
    for text in (
        "Response to outdoor temperature",
        "Forecast error by how far ahead",
        "Bias by hour of day",
        "Model coverage",
    ):
        assert text in run["house"]["text"], text
    for text in ("Meter check", "Morning warm-ups", "How we know", "Running hours by month"):
        assert text in run["energy"]["text"], text
    for text in (
        "Actual against the twin, daily",
        "Cost of a degree",
        "How we know",
        # One degree, for today and for a month, each said once.
        "1° warmer, today",
        "all day, 1° cooler saves the same",
        "1° warmer, a month",
        "$6.32",
        "7% of heating, recent weather",
        # What a setback of each depth saves, and where it turns.
        "Setback depth",
        "your schedule",
        "Saves most at 4°, $8.10 a month, 8.1% of heating. Deeper gives it back warming up.",
        "Backup heat: 0.3 h a day with no setback, 2.1 h at 8°.",
    ):
        assert text in run["savings"]["text"], text
    assert "1° cooler saves" not in run["savings"]["text"].replace("1° cooler saves the same", "")
    # A curve that goes flat is said so.
    flat = report["checkpoint-1280"]["tabs"]["savings"]["text"]
    assert "Saves $4.20 a month from 4° on, 4.1% of heating. Deeper changes nothing: the house never cools that far." in flat
    assert "gives it back" not in flat


def test_time_charts_have_a_crosshair(report):
    tabs = report["light-1280"]["tabs"]
    assert tabs["today"]["crosshairs"] == 1
    assert tabs["energy"]["crosshairs"] == 1  # runtime by month
    assert tabs["savings"]["crosshairs"] == 2  # actual against the twin, backup heat


def test_celsius_install_shows_one_unit(report):
    run = report["celsius-1280"]["tabs"]
    for tab, info in run.items():
        assert "°F" not in info["text"], tab
    assert "Indoor °C" in run["today"]["text"]
    assert re.search(r"5,47\s€", run["home"]["text"])  # the locale's decimal comma and currency
    assert "Against holding 20,0°" in run["home"]["text"]


def test_a_new_install_says_what_is_missing(report):
    home = report["fresh-1280"]["tabs"]["home"]["text"]
    for text in (
        "Watching",
        "The thermostat is not changed.",
        "Turn on control",
        "add an electricity rate",
        "about 1 day to go",
        "about 21 days to go",
    ):
        assert text in home, text
    assert "Cost" not in home.split("Savings")[0]  # no cost tile without a rate


def test_when_the_heat_starts_next(report):
    today = report["fresh-1280"]["tabs"]["today"]["text"]
    assert "Heat starts next" in today and "between 3:30 PM and 6:20 PM" in today
    assert "starts next" not in report["light-1280"]["tabs"]["today"]["text"]  # it is running
    assert home.count("The twin needs about 14 more days of data.") == 1  # said once
    assert "Meter check" in report["fresh-1280"]["tabs"]["energy"]["text"]  # in the drawer until it has a result
    assert "Since " not in home  # no checkpoint, no card


def test_a_checkpoint_shows_the_change_and_holds_back_early(report):
    run = report["checkpoint-1280"]["tabs"]
    for text in ("Since new windows", "25% less", "How we know"):
        assert text in run["home"]["text"], text
    for text in ("Since new windows", "Before", "Now"):
        assert text in run["house"]["text"], text
    early = report["checkpoint-early-390"]["tabs"]["home"]["text"]
    assert "Since new windows" in early and "more days needed" in early
    assert "% less" not in early.split("Since new windows")[1].split("How we know")[0]


def test_keyboard_touch_and_control(report):
    run = report["light-1280"]
    assert run["arrowTab"] == "house" and run["arrowFocus"] == "house"
    assert run["readoutMoved"] is True
    assert run["crossShown"] == "visible"
    assert run["focusKept"] == "today"
    assert run["service"] == ["switch", "turn_off", "switch.heat_pump_optimizer_control"]
    assert run["stored"] == "home"
