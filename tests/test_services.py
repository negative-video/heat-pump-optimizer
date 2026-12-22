"""Tests for service handlers — all 9 services, coordinator dispatch, and unload."""

from __future__ import annotations

import asyncio
import os
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest

from conftest import CC, load_module

# Ensure homeassistant.core has ServiceCall (may be overwritten by other test files)
_ha_core = sys.modules.get("homeassistant.core")
if _ha_core and not hasattr(_ha_core, "ServiceCall"):
    _ha_core.ServiceCall = MagicMock

# Load the modules we need
const_mod = load_module(
    "custom_components.heatpump_optimizer.const",
    os.path.join(CC, "const.py"),
)
DOMAIN = const_mod.DOMAIN

# Load occupancy adapter for OccupancyMode
occ_mod = load_module(
    "custom_components.heatpump_optimizer.adapters.occupancy",
    os.path.join(CC, "adapters", "occupancy.py"),
)
OccupancyMode = occ_mod.OccupancyMode

# Stub the coordinator module so services.py can import it
sys.modules.setdefault(
    "custom_components.heatpump_optimizer.coordinator", MagicMock()
)

# Now load services
services_mod = load_module(
    "custom_components.heatpump_optimizer.services",
    os.path.join(CC, "services.py"),
)


# ── Helpers ──────────────────────────────────────────────────────────

_loop = asyncio.new_event_loop()


def _run(coro):
    return _loop.run_until_complete(coro)


def _call(data=None):
    call = MagicMock()
    call.data = data or {}
    return call


def _setup(hass, coordinator):
    hass.data[DOMAIN] = {"entry_1"}
    entry = MagicMock()
    entry.entry_id = "entry_1"
    entry.runtime_data = coordinator
    hass.config_entries.async_entries = MagicMock(return_value=[entry])
    _run(services_mod.async_setup_services(hass))


def _handler(hass, name):
    for call_args in hass.services.async_register.call_args_list:
        args = call_args[0]
        if args[1] == name:
            return args[2]
    raise ValueError(f"Service {name} not registered")


# ── Registration / Unload ────────────────────────────────────────────


class TestServiceRegistration:
    def test_registers_all_services(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        registered = [a[0][1] for a in mock_hass.services.async_register.call_args_list]
        expected = [
            "reset_model", "rebootstrap", "force_reoptimize", "pause", "resume",
            "set_occupancy", "demand_response", "export_model",
            "import_model", "set_constraint",
            "start_ab_trial", "stop_ab_trial", "ab_trial_result",
            "import_thermostat_history",
            "add_checkpoint",
            "remove_checkpoint",
            "compare_rate_plan",
            "clear_rate_plan",
        ]
        for name in expected:
            assert name in registered
        assert len(registered) == len(expected)

    def test_unload_removes_all(self, mock_hass):
        _run(services_mod.async_unload_services(mock_hass))
        removed = [a[0][1] for a in mock_hass.services.async_remove.call_args_list]
        assert len(removed) == 18


# ── import_thermostat_history ────────────────────────────────────────


class TestImportThermostatHistory:
    def test_rejects_path_outside_allowlist(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        mock_hass.config.is_allowed_path = MagicMock(return_value=False)
        handler = _handler(mock_hass, "import_thermostat_history")
        with pytest.raises(Exception, match="not allowed"):
            _run(handler(_call({"path": "/etc/passwd"})))
        mock_coordinator.async_import_thermostat_history.assert_not_called()

    def test_returns_counts(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        mock_hass.config.is_allowed_path = MagicMock(return_value=True)

        async def _import(path):
            return {"read": 3, "merged": 2, "skipped": 1, "simulated": 2}

        mock_coordinator.async_import_thermostat_history = _import
        handler = _handler(mock_hass, "import_thermostat_history")
        out = _run(handler(_call({"path": "/config/export.csv"})))
        assert out["merged"] == 2

    def test_unreadable_file(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        mock_hass.config.is_allowed_path = MagicMock(return_value=True)

        async def _import(path):
            raise FileNotFoundError(path)

        mock_coordinator.async_import_thermostat_history = _import
        handler = _handler(mock_hass, "import_thermostat_history")
        with pytest.raises(Exception, match="Could not read"):
            _run(handler(_call({"path": "/config/missing.csv"})))


# ── rebootstrap ──────────────────────────────────────────────────────


class TestRebootstrap:
    def test_calls_coordinator_bootstrap(self, mock_hass, mock_coordinator):
        mock_coordinator._history_bootstrap_completed = True
        mock_coordinator._try_history_bootstrap = AsyncMock()
        mock_coordinator.async_request_refresh = AsyncMock()
        _setup(mock_hass, mock_coordinator)
        _run(_handler(mock_hass, "rebootstrap")(_call()))
        # Should reset the flag and trigger bootstrap
        assert mock_coordinator._history_bootstrap_completed is False
        mock_coordinator._try_history_bootstrap.assert_called_once()
        mock_coordinator.async_request_refresh.assert_called_once()


# ── force_reoptimize ─────────────────────────────────────────────────


class TestForceReoptimize:
    def test_calls_coordinator(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        _run(_handler(mock_hass, "force_reoptimize")(_call()))
        mock_coordinator.async_force_reoptimize.assert_called_once()


# ── pause / resume ───────────────────────────────────────────────────


class TestPause:
    def test_calls_coordinator(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        _run(_handler(mock_hass, "pause")(_call()))
        mock_coordinator.pause.assert_called_once()


class TestResume:
    def test_calls_coordinator(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        _run(_handler(mock_hass, "resume")(_call()))
        mock_coordinator.async_resume.assert_called_once()


# ── set_occupancy ────────────────────────────────────────────────────


class TestSetOccupancy:
    def test_mode_home(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        _run(_handler(mock_hass, "set_occupancy")(_call({"mode": "home"})))
        mock_coordinator.set_occupancy.assert_called_once_with(OccupancyMode.HOME)

    def test_mode_away(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        _run(_handler(mock_hass, "set_occupancy")(_call({"mode": "away"})))
        mock_coordinator.set_occupancy.assert_called_once_with(OccupancyMode.AWAY)

    def test_mode_vacation(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        _run(_handler(mock_hass, "set_occupancy")(_call({"mode": "vacation"})))
        mock_coordinator.set_occupancy.assert_called_once_with(OccupancyMode.VACATION)

    def test_mode_auto_passes_none(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        _run(_handler(mock_hass, "set_occupancy")(_call({"mode": "auto"})))
        mock_coordinator.set_occupancy.assert_called_once_with(None)

    def test_invalid_mode_not_called(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        _run(_handler(mock_hass, "set_occupancy")(_call({"mode": "bogus"})))
        mock_coordinator.set_occupancy.assert_not_called()


# ── demand_response ──────────────────────────────────────────────────


class TestDemandResponse:
    def test_reduce_with_duration(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        _run(_handler(mock_hass, "demand_response")(_call({"mode": "reduce", "duration_minutes": 120})))
        mock_coordinator.async_demand_response.assert_called_once_with("reduce", 120)

    def test_restore_default_duration(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        _run(_handler(mock_hass, "demand_response")(_call({"mode": "restore"})))
        mock_coordinator.async_demand_response.assert_called_once_with("restore", 60)


# ── export_model / import_model ──────────────────────────────────────


class TestExportModel:
    def test_returns_model_data(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        result = _run(_handler(mock_hass, "export_model")(_call()))
        assert result == {"estimator_state": {}}

    def test_no_coordinator_returns_empty(self, mock_hass):
        mock_hass.data[DOMAIN] = {}
        _run(services_mod.async_setup_services(mock_hass))
        result = _run(_handler(mock_hass, "export_model")(_call()))
        assert result == {}


class TestImportModel:
    def test_passes_model_data(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        model = {"estimator_state": {"confidence": 0.8}}
        _run(_handler(mock_hass, "import_model")(_call({"model_data": model})))
        mock_coordinator.import_model.assert_called_once_with(model)


# ── set_constraint ───────────────────────────────────────────────────


class TestSetConstraint:
    def test_full_params(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        _run(_handler(mock_hass, "set_constraint")(_call({
            "type": "max_temp", "value": 76, "duration_minutes": 120, "source": "grid",
        })))
        mock_coordinator.async_set_constraint.assert_called_once_with(
            constraint_type="max_temp", value=76, duration_minutes=120, source="grid",
        )

    def test_defaults(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        _run(_handler(mock_hass, "set_constraint")(_call({"type": "pause_until"})))
        mock_coordinator.async_set_constraint.assert_called_once_with(
            constraint_type="pause_until", value=0, duration_minutes=60, source="service_call",
        )


# ── No coordinator edge cases ────────────────────────────────────────


class TestNoCoordinator:
    def test_empty_entries(self, mock_hass):
        mock_hass.data[DOMAIN] = {}
        _run(services_mod.async_setup_services(mock_hass))
        _run(_handler(mock_hass, "force_reoptimize")(_call()))  # should not raise

    def test_domain_missing(self, mock_hass):
        mock_hass.data = {}
        _run(services_mod.async_setup_services(mock_hass))
        _run(_handler(mock_hass, "force_reoptimize")(_call()))  # should not raise


# ── checkpoints ──────────────────────────────────────────────────────


class TestCheckpointServices:
    def test_add_passes_the_fields(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        seen = {}

        async def _add(kind, **kwargs):
            seen.update(kind=kind, **kwargs)
            return {"checkpoint": {"id": "2026-12-03"}}

        mock_coordinator.async_add_checkpoint = _add
        handler = _handler(mock_hass, "add_checkpoint")
        out = _run(
            handler(_call({"kind": "envelope", "label": "New windows", "date": "2026-12-03", "work_days": 3, "note": "n"}))
        )
        assert out == {"checkpoint": {"id": "2026-12-03"}}
        assert seen == {"kind": "envelope", "label": "New windows", "day": "2026-12-03", "work_days": 3, "note": "n"}

    def test_add_defaults_to_today_and_takes_a_date_object(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        from datetime import date

        seen = []

        async def _add(kind, **kwargs):
            seen.append(kwargs)
            return {}

        mock_coordinator.async_add_checkpoint = _add
        handler = _handler(mock_hass, "add_checkpoint")
        _run(handler(_call({"kind": "equipment"})))
        _run(handler(_call({"kind": "equipment", "date": date(2026, 12, 3)})))
        assert seen[0] == {"label": "", "day": None, "work_days": 0, "note": ""}
        assert seen[1]["day"] == "2026-12-03"

    def test_a_refused_checkpoint_reaches_the_user(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        async def _add(kind, **kwargs):
            raise services_mod.CheckpointError("future", "a checkpoint cannot be dated in the future")

        mock_coordinator.async_add_checkpoint = _add
        handler = _handler(mock_hass, "add_checkpoint")
        with pytest.raises(Exception, match="cannot be dated in the future"):
            _run(handler(_call({"kind": "envelope", "date": "2030-01-01"})))

    def test_remove(self, mock_hass, mock_coordinator):
        _setup(mock_hass, mock_coordinator)
        async def _remove():
            return {"removed": {"id": "2026-12-03"}, "restored": True}

        mock_coordinator.async_remove_checkpoint = _remove
        handler = _handler(mock_hass, "remove_checkpoint")
        assert _run(handler(_call()))["restored"] is True


def test_number_steps_are_ones_home_assistant_accepts():
    """One refused step makes Home Assistant drop the descriptions of every action."""
    import re
    from pathlib import Path

    root = Path(__file__).parent.parent / "custom_components" / "heatpump_optimizer"
    steps = re.findall(r"^\s+step:\s*(\S+)\s*$", (root / "services.yaml").read_text(), re.M)
    steps += re.findall(r"\bstep=([\d.]+)", (root / "config_flow.py").read_text())
    assert len(steps) > 10
    assert [s for s in steps if s != "any" and float(s) < 0.001] == []
