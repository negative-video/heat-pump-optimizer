"""The sidebar panel is one JavaScript file that no Python test executes.

Things that have gone wrong in it without anything noticing:

* 0.3.0 shipped a syntax error (a dangling ``else`` left by a refactor). The
  browser refused the module and the panel was a blank page.
* The cards read entity attributes, looked up by names that drifted from the
  entities' real IDs, so whole cards silently never rendered. The panel now
  reads everything from the dashboard websocket; the Control switch is the
  only entity it touches.
* Temperatures were drawn in two units on one chart for °C users: entity
  states arrive converted by Home Assistant, the payload is always °F.

tests/test_panel_render.py renders the panel in a browser when one is available.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from custom_components.heatpump_optimizer.coordinator_dashboard import open_hour, recent_setpoints
from custom_components.heatpump_optimizer.dashboard_archive import DashboardArchive
from tests.conftest import CC

PANEL = os.path.join(CC, "frontend", "panel.js")
JSC = "/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc"


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def _source() -> str:
    return _read(PANEL)


def _syntax_error() -> tuple[str | None, str | None]:
    node = shutil.which("node")
    if node:
        try:
            run = subprocess.run([node, "--check", PANEL], capture_output=True, text=True, timeout=60)
            if run.returncode == 0:
                return "node", None
            if "SyntaxError" in run.stderr:
                return "node", run.stderr.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    if os.path.exists(JSC):
        script = f"try {{ checkSyntax({PANEL!r}); print('OK') }} catch (e) {{ print('ERR ' + e) }}"
        try:
            run = subprocess.run([JSC, "-e", script], capture_output=True, text=True, timeout=60)
            if run.stdout.strip() == "OK":
                return "jsc", None
            if run.stdout.startswith("ERR "):
                return "jsc", run.stdout.strip()[4:]
        except (OSError, subprocess.SubprocessError):
            pass
    return None, None


def test_panel_parses():
    engine, error = _syntax_error()
    if engine is None:
        pytest.skip("no JavaScript engine available (node or JavaScriptCore)")
    assert error is None, f"panel.js does not parse ({engine}): {error}"


def test_panel_has_no_dangling_else():
    """Cheap guard for the exact 0.3.0 failure, for machines with no JS engine."""
    lines = _source().splitlines()
    for number, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("else ") or stripped == "else":
            previous = lines[number - 2].strip()
            assert not previous.startswith(("let ", "const ", "var ")) or previous.endswith(
                ("{", ",", "(", "?", ":", "&&", "||")
            ), f"panel.js:{number}: 'else' directly after a declaration"


# ── Where the data comes from ─────────────────────────────────────


def test_panel_reads_the_dashboard_websocket():
    ws = _read(os.path.join(CC, "dashboard_ws.py"))
    assert 'WS_TYPE_DASHBOARD = f"{DOMAIN}/dashboard"' in ws
    assert 'callWS({ type: "heatpump_optimizer/dashboard" })' in _source()


def test_panel_reads_no_entity_attributes_or_history():
    src = _source()
    assert "findEntity" not in src
    assert ".attributes" not in src
    assert "callApi" not in src  # no recorder history: the archive carries the past


def test_the_only_entity_is_the_control_switch():
    src = _source()
    assert 'e.platform === "heatpump_optimizer" && String(e.entity_id).startsWith("switch.")' in src
    assert 'callService("switch", el.dataset.control === "on" ? "turn_on" : "turn_off", { entity_id: ctl.id })' in src
    assert src.count("states[") == 1


def test_switch_unique_id_is_the_one_the_panel_expects():
    """The panel finds the switch by platform and domain; there is exactly one."""
    switch = _read(os.path.join(CC, "switch.py"))
    assert 'f"{entry.entry_id}_enabled"' in switch


# ── Layout ─────────────────────────────────────────────────────────


def test_one_page_asks_its_questions_in_order():
    """No tabs: what is happening, what happened, how the house behaves, what would change the bill, the proof."""
    src = _source()
    assert "const TABS" not in src and 'role="tab"' not in src
    block = src[src.index("const SECTIONS = [") : src.index("];", src.index("const SECTIONS = ["))]
    assert re.findall(r'\["(\w+)", "([\w ]+)"\]', block) == [
        ("time", "Timeline"),
        ("house", "By temperature"),
        ("bill", "Savings"),
        ("proof", "Accuracy"),
    ]
    page = src[src.index("function renderPage(") : src.index("// ── The element")]
    order = [page.index(name + "(d") for name in ("nowBlock", "timelineSection", "houseSection", "billSection", "evidenceSection")]
    # The bill and the proof are worked out first and placed after the house.
    assert order[:3] == sorted(order[:3])
    assert page.index("bill + proof") > page.index("houseSection(d")
    # One part that cannot be drawn does not take the page with it.
    assert "Could not draw this part." in page
    stored = src[src.index("function stored(") : src.index("class HeatPumpOptimizerPanel")]
    assert "try {" in stored  # private mode denies localStorage


def test_view_switches_and_section_links_are_accessible():
    src = _source()
    for needle in (
        'aria-label="Sections"',
        "data-jump",
        'role="group"',
        "aria-pressed",
        "aria-label=\"${esc(name)}\"",
    ):
        assert needle in src, needle


def test_a_drawer_is_drawn_only_when_open():
    """Twenty-odd drawers of charts and tables cost nothing until one is opened."""
    out = _node_eval(
        "OPEN = new Set(); let n = 0; const shut = lazy('k', 'Name', () => { n++; return 'BODY'; });"
        "OPEN.add('k'); const open = lazy('k', 'Name', () => { n++; return 'BODY'; }); [shut, open, n]"
    )
    assert "BODY" not in out[0] and 'data-lazy="1"' in out[0]
    assert "BODY" in out[1] and " open" in out[1]
    assert out[2] == 1


def test_no_debug_line_and_no_old_overview():
    src = _source()
    assert "bucketed" not in src
    assert "renderHeroStrip" not in src
    assert "max-width: 720px" not in src
    assert "Active · Full optimization" not in src


def test_top_bar_has_the_menu_button_and_the_sidebar_title():
    src = _source()
    init = _read(os.path.join(CC, "__init__.py"))
    title = re.search(r'sidebar_title="([^"]+)"', init).group(1)
    assert f"<h1>{title}</h1>" in src
    assert "<ha-menu-button></ha-menu-button>" in src
    assert "this._menu.hass = hass;" in src
    assert "this._menu.narrow = this._narrow;" in src


def test_status_colours_come_from_the_theme():
    src = _source()
    for var in ("--success-color", "--warning-color", "--error-color", "--info-color", "--primary-color"):
        assert f"var({var}" in src, var
    assert "prefers-reduced-motion" in src


# ── Units and locale ───────────────────────────────────────────────


def _node_eval(expression: str) -> object:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available")
    script = (
        "globalThis.HTMLElement = class {};"
        "globalThis.customElements = { get: () => true, define() {} };"
        "globalThis.window = {}; globalThis.navigator = { language: 'en-US' };"
        "const vm = require('vm'); const fs = require('fs');"
        f"vm.runInThisContext(fs.readFileSync({json.dumps(PANEL)}, 'utf8'));"
        f"console.log(JSON.stringify(vm.runInThisContext({json.dumps(expression)})));"
    )
    run = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def _hass(unit: str, **locale: str) -> str:
    return json.dumps(
        {
            "config": {"unit_system": {"temperature": unit}, "currency": "EUR", "time_zone": "Europe/Berlin"},
            "locale": {"language": "en-GB", "number_format": "language", "time_format": "language", **locale},
        }
    )


def test_absolute_temperatures_and_differences_convert_differently():
    out = _node_eval(
        f"U = context({_hass('°C')});[tA(68), tD(1.8), tA(32), tD(-9), temp(50, 1), tempDiff(0.9, 1), perDegree(1)]"
    )
    assert out[0] == pytest.approx(20.0)
    assert out[1] == pytest.approx(1.0)  # a difference has no offset
    assert out[2] == pytest.approx(0.0)
    assert out[3] == pytest.approx(-5.0)
    assert out[4] == "10.0°"
    assert out[5] == "0.5°"
    assert out[6] == pytest.approx(1.8)


def test_fahrenheit_installs_are_left_alone():
    out = _node_eval(f"U = context({_hass('°F')}); [tA(68), tD(1.8), unitName()]")
    assert out == [68, 1.8, "°F"]


def test_numbers_money_and_times_follow_the_locale():
    out = _node_eval(
        f"U = context({_hass('°C', number_format='decimal_comma', time_format='24')});"
        "[fmt(1234.5, 1), money(5.47), clock(Date.parse('2026-11-30T21:05:00Z'))]"
    )
    assert out[0] == "1.234,5"
    assert "5,47" in out[1] and "€" in out[1]
    assert re.fullmatch(r"\d\d:05", out[2])
    twelve = _node_eval(f"U = context({_hass('°F', time_format='12')}); clock(Date.parse('2026-11-30T21:05:00Z'))")
    assert re.search(r"[AP]M", twelve, re.I)


def test_server_local_stamps_are_read_in_the_server_zone():
    out = _node_eval(f"U = context({_hass('°F')}); [stampMs('2026-11-30T14'), stampMs('2026-07-01T14:30')]")
    assert out[0] == datetime(2026, 11, 30, 13, tzinfo=UTC).timestamp() * 1000  # CET
    assert out[1] == datetime(2026, 7, 1, 12, 30, tzinfo=UTC).timestamp() * 1000  # CEST


def test_only_unit_name_writes_a_unit_symbol():
    """Outside comments, °F appears once: unitName() for a °F install."""
    code = re.sub(r"/\*.*?\*/|//[^\n]*", "", _source(), flags=re.S)
    assert code.count("°F") == 1
    assert 'return U.celsius ? "°C" : "°F";' in code


# ── The payload fields the Today chart adds ────────────────────────


def test_open_hour_is_shaped_like_the_archive_rows():
    archive = DashboardArchive()
    start = datetime(2026, 11, 30, 19, 0, tzinfo=UTC)
    for minute in (0, 5, 10):
        archive.record_cycle(
            start + timedelta(minutes=minute),
            start + timedelta(minutes=minute),
            indoor=67.0 + minute / 10,
            outdoor=40.0,
            hvac_action="heating" if minute else "idle",
            aux_active=False,
            heat_setpoint=68.0,
            interval_minutes=5.0,
            controlled=True,
        )
    row = open_hour(archive)
    assert row == ["2026-11-30T19", 67.5, 40.0, 10.0, 0.0, 0.0, 68.0, 1.0]
    assert open_hour(DashboardArchive()) is None


def test_recent_setpoints_join_yesterday_and_today():
    midnight = datetime(2026, 11, 30, 5, 0, tzinfo=UTC)
    yesterday = SimpleNamespace(
        start=midnight - timedelta(days=1),
        setpoints=[[0, "heat", 64.0, None], [390, "heat", 68.0, None], [1320, "heat", 64.0, None]],
    )
    today = SimpleNamespace(start=midnight, setpoints=[[0, "heat", 64.0, None], [390, "heat", 68.0, None]])
    ledger = SimpleNamespace(inputs={"2026-11-29": yesterday}, _open=today)
    since = midnight - timedelta(hours=12)
    rows = recent_setpoints(ledger, since)
    assert rows[0] == [since.isoformat(), "heat", 68.0, None]  # in force at the window's start
    assert rows[1] == [(midnight - timedelta(hours=2)).isoformat(), "heat", 64.0, None]
    assert rows[-1] == [(midnight + timedelta(minutes=390)).isoformat(), "heat", 68.0, None]


def test_phone_tables_keep_the_figure_their_card_is_for():
    """A column classed ``wide`` is dropped on a phone.

    0.10.1 marked the Power draw card's draw column that way, so on a phone the
    card listed bands and hours and no draw at all. Only the two extras of the
    warm-ups table may be left off.
    """
    wide = re.findall(r'\["([^"]+)",\s*"[^"]*\bwide\b[^"]*"\]', _source())
    # The by-temperature table is for the cost of a day: its hours and its highest day are the extras.
    assert sorted(wide) == ["Backup heat, h a day", "Cooling, h a day", "Heating, h a day", "Highest day", "Indoor", "Outdoor"]


# ── Advice, forms and rate plans ───────────────────────────────────


def test_forms_call_only_the_integrations_own_actions():
    """The panel's forms and buttons reach nothing but this integration's actions."""
    src = _source()
    calls = re.findall(r'callService\("([a-z_]+)"', src)
    assert sorted(set(calls)) == ["heatpump_optimizer", "switch"]
    assert 'callService("heatpump_optimizer", el.dataset.service, data)' in src
    services = set(re.findall(r'form\(\s*"\w+",\s*"(\w+)"', src)) | set(re.findall(r'data-call="(\w+)"', src))
    assert services == {"add_checkpoint", "compare_rate_plan", "clear_rate_plan"}
    registered = _read(os.path.join(CC, "services.py"))
    for name in services:
        assert f'"{name}"' in registered


def test_a_checkpoint_from_the_panel_asks_twice():
    src = _source()
    block = src[src.index("function checkpointForm()") : src.index("function ratePlanForm(")]
    assert "confirm:" in block
    assert "if (el.dataset.confirm && !st.armed)" in src


def test_form_fields_match_the_action_schemas():
    """A field the panel sends that the action does not take would fail the whole call."""
    src = _source()
    registered = _read(os.path.join(CC, "services.py"))
    for func, service in (("checkpointForm", "SERVICE_ADD_CHECKPOINT"), ("ratePlanForm", "SERVICE_COMPARE_RATE_PLAN")):
        start = src.index(f"function {func}(")
        block = src[start : src.index("\n}\n", start)]
        fields = re.findall(r'\{ name: "(\w+)"', block)
        assert fields
        at = registered.index(f"        {service},")
        schema = registered[at : registered.index("supports_response", at)]
        for name in fields:
            assert f'"{name}"' in schema, (service, name)


def test_new_copy_has_no_em_dash():
    src = _source()
    start = src.index("// ── What is coming, what to change, which rate plan")
    block = src[start : src.index("// ── The element")]
    body = "\n".join(line for line in block.splitlines() if not line.lstrip().startswith("//"))
    assert "\u2014" not in body


def test_an_updated_home_is_told_to_import_its_history_again():
    """What an older version learned holds no stored heat. Nothing else would tell the owner."""
    old, new = (
        _node_eval(
            f"U = context({_hass('°F')}); OPEN = new Set(); evidenceSection({{model: {{}}, twin: {{model: {{before_stored_heat: {flag}}}}}}}, {{half: 800}})"
        )
        for flag in ("true", "false")
    )
    assert "Import your thermostat history again" in old
    assert "Import your thermostat history again" not in new


def test_the_next_start_says_only_what_is_known():
    """A range, or how little can be said; nothing at all while running or once it has passed."""

    def tile(earliest, likely, latest, mode="heat"):
        times = ", ".join(
            f"{k}: {'null' if h is None else f'new Date(Date.now() + {h} * 3600e3).toISOString()'}"
            for k, h in (("earliest", earliest), ("likely", likely), ("latest", latest))
        )
        return _node_eval(
            f"U = context({_hass('°F')}); (p => p ? [p.name, p.value, p.sub].join(' ') : '')(startParts({{plan: {{next_start: {{mode: '{mode}', {times}}}}}}}))"
        )

    known = tile(1, 2, 4)
    assert "Heat starts next" in known and "between" in known and "between now" not in known
    assert "between now and" in tile(0, 1, 2)
    assert "could be any time from" in tile(1, 2, None)
    assert "After" in tile(1, None, None) and "or not at all" in tile(1, None, None)
    assert "Any time" in tile(0, None, None)
    assert "Cooling starts next" in tile(1, 2, 4, "cool")
    assert tile(-3, -2, -1) == ""
    assert _node_eval("startParts({plan: {next_start: null}})") is None
    # The Now block says it as a sentence, after the thermostat's setting.
    said = _node_eval(
        f"U = context({_hass('°F')}); nowBlock({{now: {{status: 'watching', setpoint: 68}}, plan: {{next_start: {{mode: 'heat', "
        "earliest: new Date(Date.now() + 3600e3).toISOString(), likely: new Date(Date.now() + 7200e3).toISOString(), "
        "latest: new Date(Date.now() + 14400e3).toISOString()}}}, null)"
    )
    assert "Thermostat 68°. Heat next about " in said and ", between " in said
    # With the range that holds half the starts, that one leads and the wide one is kept for the drawer.
    usual = _node_eval(
        f"U = context({_hass('°F')}); (p => [p.sub, p.wide, p.span.length].join(' | '))(startParts({{plan: {{next_start: {{mode: 'heat', "
        + ", ".join(f"{k}: new Date(Date.now() + {h} * 3600e3).toISOString()" for k, h in (("earliest", 1), ("usual_from", 1.5), ("likely", 2), ("usual_to", 2.5), ("latest", 4)))
        + "}}}))"
    )
    assert usual.startswith("likely ") and " to " in usual.split(" | ")[0] and "| between " in usual and usual.endswith("| 5")
    soon = _node_eval(
        f"U = context({_hass('°F')}); startParts({{plan: {{next_start: {{mode: 'heat', "
        + ", ".join(f"{k}: new Date(Date.now() + {h} * 3600e3).toISOString()" for k, h in (("earliest", 0), ("usual_from", 0), ("likely", 0.3), ("usual_to", 0.6), ("latest", 1)))
        + "}}}).sub"
    )
    assert soon.startswith("likely before ")


def test_past_start_ranges_are_scored_in_the_drawer():
    text = _node_eval(
        f"U = context({_hass('°F')}); startRecord({{plan: {{next_start_record: {{count: 100, within: 81, typical_off_min: 25, usual_count: 100, usual_within: 52}}}}}})"
    )
    assert "Wide range held 81 of the last 100 starts" in text and "Typical miss: 25 min." in text
    assert "Likely range held 52 of 100 (target half)." in text
    assert _node_eval("startRecord({plan: {}})") == ""


def test_a_thermostat_on_its_own_program_is_not_judged_by_the_plan():
    """Control off: the plan's mornings and its deadline are not what happens.

    The live card read "All on time" against the plan's 9:00 for mornings the
    house was warm 29 and 37 minutes after the thermostat's own 6:30 step, and
    listed a planned warm-up the thermostat was never going to run.
    """
    morning = {
        "start": "2026-12-31T06:32", "from": 59, "to": 63, "in": 60.1, "out": 24.3, "heat": 30, "aux": 30,
        "planned_start": None, "deadline": "2026-12-31T06:32", "arrived": "2026-12-31T07:07", "minutes": 36,
    }  # fmt: skip
    plan = {"recovery": [{"start": "2099-01-02T10:00", "deadline": "2099-01-02T12:00", "strip_minutes": 55}]}

    def card(basis: str, controlled: bool) -> str:
        data = json.dumps(
            {"generated": "2027-01-01T13:23", "schedule": {"basis": basis}, "plan": plan,
             "recoveries": [{**morning, "ctl": controlled, "deadline": "2026-12-31T09:00" if controlled else morning["deadline"]}]}
        )  # fmt: skip
        return _node_eval(f"U = context({_hass('°F')}); recoveriesSummary({data}) + recoveriesTable({data}, false)")

    own, run = card("thermostat", False), card("plan", True)
    assert "on time" not in own.lower() and "late" not in own and "Deadline" not in own
    assert "planned" not in own and "backup" in own  # what it used is still said

    def started(record: dict) -> str:
        """The Started cell of a one-row table, however the clock is written."""
        data = json.dumps({"schedule": {"basis": "thermostat"}, "recoveries": [{**morning, "ctl": False, **record}]})
        table = _node_eval(f"U = context({_hass('°F')}); recoveriesTable({data}, false)")
        return re.findall(r"<td[^>]*>([^<]*)", table)[1]

    # Heating for it since 3:09: that is when it started, not the 6:32 step.
    assert started({"began": "2026-12-31T03:09"}) == started({"start": "2026-12-31T03:09"}) != started({})
    assert "All on time" in run and "113 min early" in run and "55 min backup" in run
