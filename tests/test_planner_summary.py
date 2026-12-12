"""What the planner hands the panel: its candidates and its own plan, hour by hour."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from custom_components.heatpump_optimizer.engine.data_types import SimulationPoint
from custom_components.heatpump_optimizer.engine.schedule_planner import PlanCandidate, PlanResult

START = datetime(2026, 12, 11, 18, 0, tzinfo=UTC)


def _sim(hours: int, run_per_step: float, aux_from: int | None = None) -> list[SimulationPoint]:
    out, run, aux = [], 0.0, 0.0
    for i in range(hours * 12):
        out.append(
            SimulationPoint(
                time=START + timedelta(minutes=5 * i),
                indoor_temp=63.0 + i * 0.01,
                outdoor_temp=40.0,
                hvac_running=run_per_step > 0,
                cumulative_runtime_minutes=run,
                cumulative_aux_minutes=aux,
            )
        )
        run += run_per_step
        if aux_from is not None and i >= aux_from * 12:
            aux += 5.0
    return out


def test_summary_lists_candidates_best_first_and_marks_the_choice():
    flat = PlanCandidate(label="flat", entries=[], simulation=_sim(3, 2.5), energy_kwh=16.0, runtime_minutes=90)
    pre = PlanCandidate(label="pre-heat 2h @ 1.0F", entries=[], simulation=_sim(3, 2.0), energy_kwh=15.0, runtime_minutes=72)
    out = PlanResult(chosen=pre, flat=flat, gate_open=True, gate_reason="cold snap", candidates_evaluated=2, candidates=[flat, pre]).summary()
    assert out["chosen"] == "pre-heat 2h @ 1.0F" and out["gate_open"] is True and out["gate_reason"] == "cold snap"
    assert [c["label"] for c in out["candidates"]] == ["pre-heat 2h @ 1.0F", "flat"]
    assert [c["chosen"] for c in out["candidates"]] == [True, False]
    assert out["flat_kwh"] == 16.0 and out["chosen_kwh"] == 15.0


def test_summary_gives_the_plans_own_hours():
    flat = PlanCandidate(label="flat", entries=[], simulation=_sim(3, 2.5, aux_from=2), energy_kwh=16.0, runtime_minutes=90)
    out = PlanResult(chosen=flat, flat=flat, gate_open=False, gate_reason="mild", candidates=[flat]).summary()
    hours = out["hours"]
    assert [h["time"] for h in hours] == [(START + timedelta(hours=i)).isoformat() for i in range(3)]
    assert hours[0]["indoor"] == 63.0
    assert [h["run_min"] for h in hours[:2]] == [30, 30]
    assert hours[0]["aux_min"] == 0 and hours[2]["aux_min"] > 0
    assert all(set(h) == {"time", "indoor", "run_min", "aux_min"} for h in hours)


def test_summary_of_an_empty_plan():
    empty = PlanCandidate(label="flat", entries=[])
    out = PlanResult(chosen=empty, flat=empty, gate_open=False, gate_reason="no forecast hours").summary()
    assert out["hours"] == [] and out["candidates"][0]["label"] == "flat"
