"""A step that fails and is skipped has to say so where the owner can see it."""

from __future__ import annotations

import ast
import logging
import pathlib
from types import SimpleNamespace

from custom_components.heatpump_optimizer.faults import clear_fault, note_fault

ROOT = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "heatpump_optimizer"
LOGGER = logging.getLogger("custom_components.heatpump_optimizer.test_faults")

# Handlers that may stay quiet, each with the reason.
QUIET = {
    ("learning/ab_trial.py", "Skipping malformed A/B trial day record"): "one stored day, the rest still counts",
    ("learning/energy_baseline.py", "Skipping malformed energy baseline day record"): "the same",
    ("coordinator_weather.py", "No forecast from %s in time to compare it this hour"): "a slow weather service",
    ("diagnostics.py", None): "the download itself says what is unavailable",
    ("learning/thermal_profile.py", None): "a house not measured yet; the sensor says unmeasured",
}


def _levels(caplog):
    return [r.levelname for r in caplog.records if r.name == LOGGER.name]


class TestNoteFault:
    def _fail(self, owner, key="x"):
        try:
            raise ValueError("no")
        except ValueError:
            note_fault(LOGGER, owner, key, "It failed")

    def test_a_warning_the_first_time_only(self, caplog):
        caplog.set_level(logging.DEBUG, LOGGER.name)
        owner = SimpleNamespace()
        for _ in range(3):
            self._fail(owner)
        assert _levels(caplog) == ["WARNING", "DEBUG", "DEBUG"]
        assert "ValueError: no" in caplog.text

    def test_news_again_after_it_worked(self, caplog):
        caplog.set_level(logging.DEBUG, LOGGER.name)
        owner = SimpleNamespace()
        self._fail(owner)
        clear_fault(owner, "x")
        self._fail(owner)
        assert _levels(caplog) == ["WARNING", "WARNING"]

    def test_faults_and_owners_are_kept_apart(self, caplog):
        caplog.set_level(logging.DEBUG, LOGGER.name)
        one, two = SimpleNamespace(), SimpleNamespace()
        self._fail(one, "x")
        self._fail(one, "y")
        self._fail(two, "x")
        assert _levels(caplog) == ["WARNING"] * 3

    def test_clearing_what_never_failed(self):
        clear_fault(SimpleNamespace(), "x")


def _quiet_handlers(path: pathlib.Path):
    """``(line, message)`` of handlers that hide a fault: logged at debug only, or caught whole and not logged."""
    for node in ast.walk(ast.parse(path.read_text())):
        if not isinstance(node, ast.ExceptHandler) or any(isinstance(n, ast.Raise) for n in ast.walk(node)):
            continue
        calls = [n for n in ast.walk(node) if isinstance(n, ast.Call)]
        if any(isinstance(c.func, ast.Name) and c.func.id == "note_fault" for c in calls):
            continue
        logs = [
            c
            for c in calls
            if isinstance(c.func, ast.Attribute) and isinstance(c.func.value, ast.Name) and c.func.value.id == "_LOGGER"
        ]
        whole = node.type is None or (isinstance(node.type, ast.Name) and node.type.id == "Exception")
        if logs and all(c.func.attr == "debug" for c in logs):
            yield node.lineno, ast.literal_eval(logs[0].args[0])
        elif not logs and whole:
            yield node.lineno, None


def test_no_step_fails_quietly():
    found = [
        f"{path.relative_to(ROOT)}:{line} {message or 'not logged'}"
        for path in sorted(ROOT.rglob("*.py"))
        for line, message in _quiet_handlers(path)
        if (str(path.relative_to(ROOT)), message) not in QUIET
    ]
    assert not found, "log these as warnings, or with faults.note_fault: " + "; ".join(found)
