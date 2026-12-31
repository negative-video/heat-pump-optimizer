"""Mistakes made once, watched for from here on. Each guard names the one it comes from."""

from __future__ import annotations

import ast
import importlib.util
import logging
import pathlib

import pytest

from custom_components.heatpump_optimizer.learning.twin_ledger import SCHEMA_VERSION, TwinLedger

REPO = pathlib.Path(__file__).resolve().parent.parent
ROOT = REPO / "custom_components" / "heatpump_optimizer"


def _functions(path: pathlib.Path) -> dict[str, ast.AsyncFunctionDef | ast.FunctionDef]:
    tree = ast.parse(path.read_text())
    return {n.name: n for n in ast.walk(tree) if isinstance(n, (ast.AsyncFunctionDef, ast.FunctionDef))}


def _attributes(node: ast.AST) -> set[str]:
    return {n.attr for n in ast.walk(node) if isinstance(n, ast.Attribute)}


class TestJobsOnTheTwin:
    """0.15.2: an import and the startup replay each put back a ledger without the other's days."""

    # Works on a copy and keeps its result apart from the ledger.
    READS_ONLY = {"async_refresh_twin_depth"}

    def test_a_job_that_changes_the_ledger_holds_the_lock(self):
        functions = {}
        for path in ROOT.glob("coordinator*.py"):
            functions.update(_functions(path))
        jobs = {
            name
            for name, f in functions.items()
            if {"async_add_executor_job", "twin_ledger"} <= _attributes(f) and name not in self.READS_ONLY
        }
        assert "_async_import_thermostat_history" in jobs, "the search no longer finds the jobs"
        for name, f in functions.items():
            if name in jobs:
                continue
            locked = {
                id(call)
                for block in ast.walk(f)
                if isinstance(block, ast.AsyncWith) and "_twin_job" in _attributes(block.items[0].context_expr)
                for call in ast.walk(block)
            }
            for call in ast.walk(f):
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr in jobs:
                    assert id(call) in locked, f"{name} calls {call.func.attr} without the _twin_job lock"
        # Reached from outside only through a method that takes the lock.
        assert all(name.startswith("_") for name in jobs), f"take the _twin_job lock in: {jobs}"


class TestStoredDataIsNotDroppedQuietly:
    """0.15.2: a copy made without its version was taken for an old format, and what an import taught was gone."""

    def test_dropping_says_so(self, caplog):
        with caplog.at_level(logging.WARNING):
            TwinLedger.from_dict({"fit": {"dates": ["2026-01-01"]}}, "UTC")
        assert "Twin history dropped" in caplog.text

    def test_a_kept_one_does_not(self, caplog):
        with caplog.at_level(logging.WARNING):
            kept = TwinLedger.from_dict({"version": SCHEMA_VERSION, "fit": {"dates": ["2026-01-01"]}}, "UTC")
            TwinLedger.from_dict({}, "UTC")
            TwinLedger.from_dict(None, "UTC")
        assert kept.fit.dates == ["2026-01-01"]
        assert not caplog.records


class TestWhoIsInCharge:
    """0.15.2: Next change, Target setpoint and the phase named the plan's steps with control off."""

    def test_published_data_asks_who_is_in_charge(self):
        build = _functions(ROOT / "coordinator_data_builder.py")["_build_data"]
        asked = {
            id(arg)
            for call in ast.walk(build)
            if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)
            if call.func.attr in ("_target_setpoint", "_describe_next_action")
            for arg in call.args
        }
        for node in ast.walk(build):
            if isinstance(node, ast.Name) and node.id in ("current_entry", "next_entry") and isinstance(node.ctx, ast.Load):
                assert id(node) in asked, f"line {node.lineno} publishes the plan's {node.id} whoever is in charge"
        published = [ast.unparse(v) for k, v in _pairs(build) if k == "phase"]
        assert published == ["self._published_phase()"]


def _pairs(node: ast.AST):
    for d in ast.walk(node):
        if isinstance(d, ast.Dict):
            for k, v in zip(d.keys, d.values, strict=True):
                if isinstance(k, ast.Constant):
                    yield k.value, v


class TestBacktest:
    """The obvious fix for an early Friday passed its tests and predicted a real thermostat worse."""

    @pytest.fixture
    def worse(self):
        spec = importlib.util.spec_from_file_location("backtest", REPO / "tools" / "backtest.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.scores = dict.fromkeys(module.SCORES, 1.0) | dict.fromkeys(module.forecast_backtest.LIMITS, 0.1)
        return module.worse

    def test_worse_on_one_score_is_enough(self, worse):
        released = self.scores
        assert worse(released, {**released, "schedule_recent": 1.05})
        assert not worse(released, {**released, "schedule_recent": 1.01, "twin_indoor": 0.5})

    def test_a_total_that_is_right_stays_right(self, worse):
        released = {**self.scores, "twin_gain": 0.001}
        assert not worse(released, {**released, "twin_gain": 0.01})
        assert worse(released, {**released, "twin_gain": 0.08})


class TestSetupAndConfigure:
    """0.18: setup asked six screens of a new owner, control limits among them, and never for the meter.

    Setup is the thermostat, what the house is measured with, and the house.
    Configure is four areas. A page nobody can reach, or one with no text, is
    caught here: the test house only opens the pages it knows.
    """

    FLOW = ROOT / "config_flow.py"

    def _steps(self, cls: str) -> set[str]:
        tree = ast.parse(self.FLOW.read_text())
        node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
        return {f.name[len("async_step_") :] for f in node.body if getattr(f, "name", "").startswith("async_step_")}

    def _areas(self) -> dict[str, list[str]]:
        tree = ast.parse(self.FLOW.read_text())
        node = next(n for n in tree.body if isinstance(n, ast.AnnAssign) and getattr(n.target, "id", "") == "OPTION_AREAS")
        return ast.literal_eval(node.value)

    def _strings(self) -> dict:
        import json

        return json.loads((ROOT / "strings.json").read_text())

    def test_setup_is_three_screens(self):
        assert self._steps("HeatPumpOptimizerConfigFlow") == {"user", "air_sensors", "hvac_specs", "reconfigure"}
        assert set(self._strings()["config"]["step"]) == {"user", "air_sensors", "hvac_specs", "reconfigure"}

    def test_a_new_install_only_watches(self):
        """The first screen no longer asks, and without the key the entry would start in control."""
        source = self.FLOW.read_text()
        assert "self._config_data[CONF_MONITOR_ONLY] = True" in source
        assert "monitor_only" not in self._strings()["config"]["step"]["user"]["data"]

    def test_setup_asks_for_the_meter_and_the_price(self):
        asked = set(self._strings()["config"]["step"]["air_sensors"]["data"])
        assert {"whole_home_energy_statistic", "electricity_rate_entity", "electricity_flat_rate"} <= asked
        # What setup stores reaches the coordinator only through this list.
        merged = (ROOT / "__init__.py").read_text()
        merged = merged[merged.index("# Merge onboarding data into opts") : merged.index("comfort_cool = (")]
        for key in ("CONF_WHOLE_HOME_ENERGY_STAT", "CONF_ELECTRICITY_RATE_ENTITY", "CONF_ELECTRICITY_FLAT_RATE"):
            assert key in merged, f"{key} is asked at setup and never read"

    def test_every_page_is_in_one_area(self):
        areas = self._areas()
        assert list(areas) == ["data_sources", "equipment", "plan", "extras"]
        pages = [p for listed in areas.values() for p in listed]
        assert len(pages) == len(set(pages))
        steps = self._steps("HeatPumpOptimizerOptionsFlow")
        assert set(areas) | set(pages) <= steps
        text = self._strings()["options"]["step"]
        assert list(text["init"]["menu_options"]) == list(areas)
        for area, listed in areas.items():
            if listed:
                assert list(text[area]["menu_options"]) == listed
        # Every page a menu does not list is reached from one that it does.
        assert steps - {"init"} == set(text) - {"init"}, "a page without text, or text without a page"

    def test_every_field_shown_has_a_label(self):
        """A field with no label shows its key, for example whole_home_energy_statistic."""
        source = self.FLOW.read_text()
        const = (ROOT / "const.py").read_text()
        text = self._strings()
        for flow, cls in (("config", "HeatPumpOptimizerConfigFlow"), ("options", "HeatPumpOptimizerOptionsFlow")):
            tree = ast.parse(source)
            node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls)
            for f in node.body:
                step = getattr(f, "name", "")[len("async_step_") :]
                labels = text[flow]["step"].get(step, {}).get("data")
                if labels is None:
                    continue
                for call in ast.walk(f):
                    if not (isinstance(call, ast.Call) and getattr(call.func, "attr", "") in ("Optional", "Required")):
                        continue
                    name = getattr(call.args[0], "id", None)
                    if not (call.args and name and name.startswith("CONF_")):
                        continue
                    key = const[const.index(f'\n{name} = "') :].split('"')[1]
                    assert key in labels, f"{flow}.{step}: {key} has no label"
