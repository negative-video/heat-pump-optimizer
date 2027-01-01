"""The Today chart's "Your settings | The plan" switch and the payload behind it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from custom_components.heatpump_optimizer.coordinator_data_builder import DataBuilderMixin
from custom_components.heatpump_optimizer.engine.data_types import ScheduleEntry, SimulationPoint
from custom_components.heatpump_optimizer.engine.performance_model import PerformanceModel
from custom_components.heatpump_optimizer.engine.schedule_planner import hourly
from custom_components.heatpump_optimizer.engine.thermal_simulator import ThermalSimulator
from tests.test_frontend_panel import _hass, _node_eval, _source
from tests.test_thermostat_schedule import _Coordinator, _history, _thermostat, _weather

START = datetime(2026, 12, 11, 20, 0, tzinfo=UTC)


class _Builder(DataBuilderMixin):
    def __init__(self, basis="thermostat", entries=None):
        self.strategic = SimpleNamespace(forecast_snapshot=None)
        self._forecast_basis = basis
        self._own_schedule_entries = entries


def _simulation(run_minutes_by_hour: list[float]) -> list[SimulationPoint]:
    out, total = [], 0.0
    for h, minutes in enumerate(run_minutes_by_hour):
        for step in range(12):
            out.append(
                SimulationPoint(
                    time=START + timedelta(hours=h, minutes=5 * step),
                    indoor_temp=63.0,
                    outdoor_temp=40.0,
                    hvac_running=minutes > 0,
                    cumulative_runtime_minutes=total + minutes * step / 12,
                )
            )
        total += minutes
    return out


# ── Payload ─────────────────────────────────────────────────────────


def test_forecast_detail_says_how_much_of_each_hour_runs():
    detail = _Builder()._build_forecast_detail(SimpleNamespace(simulation=_simulation([0, 30, 60])))
    assert [p["run_min"] for p in detail[:2]] == [0, 30]
    assert detail[2]["run_min"] == 55  # the last hour ends at its last point, five minutes short
    assert [p["hvac"] for p in detail] == [False, True, True]


def test_own_schedule_is_sent_only_while_the_forecast_follows_it():
    entry = ScheduleEntry(start_time=START, end_time=START + timedelta(hours=3), target_temp=59.0, mode="heat")
    sent = _Builder("thermostat", [entry])._build_own_schedule_detail()
    assert sent == [{"start": START.isoformat(), "end": (START + timedelta(hours=3)).isoformat(), "target_temp": 59.0, "mode": "heat"}]
    assert _Builder("plan", [entry])._build_own_schedule_detail() is None
    assert _Builder("thermostat", None)._build_own_schedule_detail() is None


def test_the_dashboard_carries_the_planner_and_the_own_schedule():
    import os

    from tests.conftest import CC

    with open(os.path.join(CC, "coordinator_dashboard.py"), encoding="utf-8") as f:
        source = f.read()
    assert '"planner": d.get("planner"),' in source
    assert '"own_entries": (d.get("own_schedule_detail") or [])[:48],' in source


# ── One start for both views ────────────────────────────────────────

# Thursday 12:04, ten minutes into a heating run and 0.2 F under the setpoint:
# a resting thermostat would wait, this one finishes its cycle. The thermostat
# sets back at 22:00 and the plan at 23:00: until then the two hold the same
# 64, so the house does the same in both.
MIDDAY = datetime(2026, 11, 26, 12, 4, 50, tzinfo=UTC)
SAME_UNTIL = datetime(2026, 11, 26, 22, 0, tzinfo=UTC)


def _running_house():
    house = _Coordinator(_history())
    house.twin_ledger._heat_run_min = 10.0
    state = _thermostat(indoor_temp=63.8, target_temp=64.0, hvac_action="heating")
    return house, state, _weather(MIDDAY.replace(minute=0, second=0), hours=30, outdoor=38.0)


def _plan_entries() -> list[ScheduleEntry]:
    """Hourly, from the top of the hour, as the planner makes them."""
    top = MIDDAY.replace(minute=0, second=0)
    out = []
    for h in range(24):
        start = top + timedelta(hours=h)
        night = start.hour >= 23 or start.hour < 9
        out.append(ScheduleEntry(start_time=start, end_time=start + timedelta(hours=1), target_temp=59.0 if night else 64.0, mode="heat"))
    return out


def _before(hours: list[dict], when: datetime) -> list[dict]:
    return [h for h in hours if datetime.fromisoformat(h["time"]) + timedelta(hours=1) <= when]


def test_hours_with_the_same_setpoint_run_the_same_in_both_views():
    house, state, weather = _running_house()
    model = PerformanceModel.from_defaults()
    own = hourly(house._thermostat_schedule_simulation(MIDDAY, MIDDAY + timedelta(hours=24), state, weather, model))
    plan = hourly(house._plan_simulation(MIDDAY, state, weather, model, _plan_entries()))
    shared = _before(own, SAME_UNTIL)
    assert len(shared) == 9 and sum(h["run_min"] for h in shared) > 60
    assert shared[0]["run_min"] > 0  # the run in progress is carried into both
    assert _before(plan, SAME_UNTIL) == shared
    # They part where the setpoints do: the thermostat warms up at 06:30, the plan at 09:00.
    assert own[18]["run_min"] > plan[18]["run_min"] == 0


def test_the_planner_alone_starts_from_a_resting_house_at_the_top_of_the_hour():
    # What the plan view showed before: the same setpoints, a different first afternoon.
    house, state, weather = _running_house()
    model = PerformanceModel.from_defaults()
    own = hourly(house._thermostat_schedule_simulation(MIDDAY, MIDDAY + timedelta(hours=24), state, weather, model))
    ranked = hourly(ThermalSimulator(model).simulate(63.8, weather, _plan_entries()))
    assert ranked[0]["time"] != own[0]["time"]
    assert [h["run_min"] for h in ranked[:9]] != [h["run_min"] for h in own[:9]]


def test_the_plan_view_has_nothing_without_a_reading_or_a_plan():
    house, state, weather = _running_house()
    model = PerformanceModel.from_defaults()
    assert house._plan_simulation(MIDDAY, _thermostat(indoor_temp=None), weather, model, _plan_entries()) is None
    assert house._plan_simulation(MIDDAY, state, weather, model, []) is None
    assert house._plan_simulation(MIDDAY + timedelta(days=2), state, weather, model, _plan_entries()) is None


def test_the_coordinator_publishes_the_plan_from_now():
    import os

    from tests.conftest import CC

    with open(os.path.join(CC, "coordinator.py"), encoding="utf-8") as f:
        source = f.read()
    assert "plan_sim = self._plan_simulation(sim_now, " in source
    assert "own_sim = self._thermostat_schedule_simulation(\n                    sim_now," in source
    assert 'schedule.planner["hours"] = hourly(plan_sim)' in source
    # In control, the forecast is that same run, not the planner's ranking run.
    assert "schedule.simulation = plan_sim" in source


# ── Panel ───────────────────────────────────────────────────────────

NOW = int(START.timestamp() * 1000) + 60_000


def _payload(basis="thermostat", plan_setpoints=(63, 63, 63, 63), own_setpoints=(63, 63, 63, 63), plan_run=(0, 0, 30, 60), own_run=(0, 0, 0, 60), planner=True):
    hours = [START + timedelta(hours=h) for h in range(4)]

    def entries(values):
        return [{"start": t.isoformat(), "end": (t + timedelta(hours=1)).isoformat(), "target_temp": v, "mode": "heat"} for t, v in zip(hours, values)]

    schedule = {
        "basis": basis,
        "entries": entries(plan_setpoints),
        "own_entries": entries(own_setpoints),
        "forecast": [{"time": t.isoformat(), "indoor": 62.0 - h, "outdoor": 40, "hvac": own_run[h] > 0, "run_min": own_run[h], "comfort_min": 60, "comfort_max": 66} for h, t in enumerate(hours)],
    }
    if planner:
        schedule["planner"] = {"gate_open": False, "gate_reason": "mild", "chosen": "flat", "candidates": [], "hours": [{"time": t.isoformat(), "indoor": 63.0 - h * 0.5, "run_min": plan_run[h], "aux_min": 0} for h, t in enumerate(hours)]}
    return {"now": {"indoor": 62.0, "outdoor": 40.0}, "schedule": schedule, "hours": [], "generated": "2026-12-11T15:01"}


def _run(payload: dict, expression: str) -> object:
    return _node_eval(f"Date.now = () => {NOW}; U = context({_hass('°F')}); const d = {json.dumps(payload)}; {expression}")


def test_the_switch_needs_a_thermostat_forecast_and_a_plan():
    assert _run(_payload(), "canCompare(d)") is True
    assert _run(_payload(basis="plan"), "canCompare(d)") is False
    assert _run(_payload(planner=False), "canCompare(d)") is False


def test_matching_setpoints_are_said_plainly():
    text = _run(_payload(), "planDifference(d)")
    assert text.startswith("Same setpoints as your schedule.")
    assert "Runs 1.5 h instead of 1.0 h." in text
    assert "kWh" not in text


def test_a_different_plan_names_the_first_hour_it_differs():
    text = _run(_payload(plan_setpoints=(63, 61, 61, 63), own_setpoints=(63, 59, 59, 63)), "planDifference(d)")
    assert "61° instead of 59° from " in text and "2 hours differ." in text


def test_each_view_draws_its_own_future():
    own = _run(_payload(), 'VIEW = "own"; CHARTS = {}; const r = todayChart(d, 900); [r.compare, r.asPlan, r.legend]')
    plan = _run(_payload(), 'VIEW = "plan"; CHARTS = {}; const r = todayChart(d, 900); [r.compare, r.asPlan, r.legend]')
    assert own[:2] == [True, False] and "Your schedule" in own[2] and "Plan, not applied" not in own[2]
    assert plan[:2] == [True, True]
    assert "setpoint" in plan[2] and "Plan" in plan[2] and "Your schedule" not in plan[2]


def test_the_plan_view_is_ignored_when_there_is_nothing_to_compare():
    out = _run(_payload(basis="plan"), 'VIEW = "plan"; CHARTS = {}; const r = todayChart(d, 900); [r.compare, r.asPlan, r.legend]')
    assert out[:2] == [False, False]
    assert "Planned setpoint" in out[2]


def test_the_switch_is_wired_to_a_redraw():
    src = _source()
    assert 'for (const el of root.querySelectorAll("[data-view]")) {' in src
    assert "this._view = el.dataset.view;" in src
    assert 'VIEW = this._view || "own";' in src
