"""Weather services are scored against the outdoor sensor, and the better one is used."""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
from datetime import UTC, datetime, timedelta
from types import ModuleType, SimpleNamespace

import pytest

from custom_components.heatpump_optimizer.learning import forecast_sources as fs
from custom_components.heatpump_optimizer.learning.forecast_sources import ForecastSources, temp_at

T0 = datetime(2026, 12, 1, 0, 5, tzinfo=UTC)
A, B, C = "weather.a", "weather.b", "weather.c"


def points(start, temp, hours=30, step=1):
    top = start.replace(minute=0)
    return [
        SimpleNamespace(time=top + timedelta(hours=h), outdoor_temp=temp(top + timedelta(hours=h)))
        for h in range(0, hours, step)
    ]


def run(log, configured, misses, days, start=T0, real=40.0, measured=None):
    """``misses``: how far each service is off, a number or a function of the target time."""
    changes = []
    for h in range(int(days * 24)):
        now = start + timedelta(hours=h)
        log.score(now, real if measured is None else measured(now))
        log.record(
            now,
            {e: points(now, lambda t, m=m: real + (m(t) if callable(m) else m)) for e, m in misses.items()},
        )
        if (new := log.choose(now, configured)) is not None:
            changes.append((h, new))
    return changes


# ── Reading a forecast ──────────────────────────────────────────────


def test_a_forecast_is_read_between_its_points():
    pts = points(T0, lambda t: 40.0 + t.hour)
    assert temp_at(pts, T0.replace(hour=3, minute=30)) == 43.5
    assert temp_at(pts, T0.replace(hour=3, minute=0)) == 43.0


def test_no_reading_past_the_end_or_across_a_wide_gap():
    assert temp_at(points(T0, lambda t: 40.0, hours=5), T0 + timedelta(hours=12)) is None
    assert temp_at(points(T0, lambda t: 40.0, hours=25, step=12), T0 + timedelta(hours=6)) is None  # twice daily
    assert temp_at(points(T0, lambda t: 40.0, step=3), T0 + timedelta(hours=6)) == 40.0
    assert temp_at([], T0) is None


# ── Scoring ─────────────────────────────────────────────────────────


def test_forecasts_are_scored_when_their_time_comes():
    log = ForecastSources()
    log.record(T0, {A: points(T0, lambda t: 44.0)})
    log.score(T0 + timedelta(hours=2), 40.0)
    assert log._rows == []
    log.score(T0 + timedelta(hours=3, minutes=4), 40.0)
    assert [(r[1], r[2], r[3]) for r in log._rows] == [(3, 40.0, {A: 44.0})]


def test_a_missed_moment_or_a_missing_sensor_scores_nothing():
    for late, measured in ((timedelta(hours=3, minutes=40), 40.0), (timedelta(hours=3), None)):
        log = ForecastSources()
        log.record(T0, {A: points(T0, lambda t: 44.0)})
        log.score(T0 + late, measured)
        assert log._rows == []


def test_one_save_an_hour():
    log = ForecastSources()
    assert log.due(T0)
    log.record(T0, {A: points(T0, lambda t: 40.0)})
    assert not log.due(T0 + timedelta(minutes=50))
    assert log.due(T0 + timedelta(minutes=55))


# ── Choosing ────────────────────────────────────────────────────────


def test_the_owners_first_is_used_until_another_earns_it():
    log = ForecastSources()
    assert log.order([A, B, C]) == [A, B, C]
    assert run(log, [A, B], {A: 5.0, B: 1.0}, days=4) == []
    assert log.current([A, B]) == A
    changes = run(log, [A, B], {A: 5.0, B: 1.0}, days=3, start=T0 + timedelta(days=4))
    assert [c[1] for c in changes] == [B]
    assert log.order([A, B, C]) == [B, A, C]


def test_one_bad_night_changes_nothing():
    log = ForecastSources()
    bad = lambda t: 10.0 if datetime(2026, 12, 4, 5, tzinfo=UTC) <= t <= datetime(2026, 12, 4, 13, tzinfo=UTC) else 1.0  # noqa: E731
    assert run(log, [A, B], {A: bad, B: 1.9}, days=12) == []


def test_near_equal_services_do_not_trade_places():
    log = ForecastSources()
    assert run(log, [A, B], {A: 2.0, B: 1.85}, days=12) == []  # under a tenth better
    log = ForecastSources()
    assert run(log, [A, B], {A: 0.8, B: 0.6}, days=12) == []  # a quarter better, but only 0.2 F


def test_the_first_can_win_its_place_back():
    log = ForecastSources()
    run(log, [A, B], {A: 5.0, B: 1.0}, days=7)
    assert log.current([A, B]) == B
    changes = run(log, [A, B], {A: 1.0, B: 5.0}, days=14, start=T0 + timedelta(days=7))
    assert [c[1] for c in changes] == [A]


def test_only_hours_both_had_a_forecast_for_are_compared():
    """B is only asked on the hard days; A must not look worse for having covered them alone."""
    log = ForecastSources()
    run(log, [A, B], {A: 9.0}, days=6)
    assert log.choose(T0 + timedelta(days=6), [A, B]) is None
    assert run(log, [A, B], {A: 1.0, B: 1.2}, days=7, start=T0 + timedelta(days=6)) == []


def test_a_removed_service_is_not_used():
    log = ForecastSources()
    run(log, [A, B], {A: 5.0, B: 1.0}, days=7)
    assert log.order([A, C]) == [A, C]
    assert log.order([]) == [] and log.current([]) is None


# ── What the panel shows ────────────────────────────────────────────


def test_summary_compares_on_the_same_hours():
    log = ForecastSources()
    assert log.summary(T0, [A, B]) is None
    run(log, [A, B], {A: 3.0, B: -2.8}, days=6)
    out = log.summary(T0 + timedelta(days=6), [A, B])
    a, b = out["sources"]
    assert (a["mae"], a["bias"], b["mae"], b["bias"]) == (3.0, 3.0, 2.8, -2.8)
    assert out["using"] == A and out["days"] >= out["days_needed"]
    assert [x["lead"] for x in a["leads"]] == [3, 6, 12, 24]


# ── Saved state ─────────────────────────────────────────────────────


def test_round_trip_and_bounded():
    log = ForecastSources()
    run(log, [A, B], {A: 5.0, B: 1.0}, days=45)
    data = json.loads(json.dumps(log.to_dict()))
    again = ForecastSources.from_dict(data)
    assert again.to_dict() == log.to_dict()
    assert len(log._rows) <= fs._MAX_ROWS and len(log._pending) <= 24 * len(fs.LEADS_HOURS) * 2


@pytest.mark.parametrize("bad", [None, [], {"rows": [[1, 3, None, {A: 1}], "x", [1, 3, 40.0, {}]], "pending": [[1, 2]], "leader": 5}])
def test_damaged_state_starts_clean(bad):
    log = ForecastSources.from_dict(bad)
    assert log._rows == [] and log._pending == [] and log.leader is None


# ── The coordinator's side ──────────────────────────────────────────


def _weather_mixin(monkeypatch):
    """The real mixin. Only Home Assistant's weather component, which the test setup lacks, is stood in for."""
    name = "custom_components.heatpump_optimizer.coordinator_weather"
    adapter = ModuleType("custom_components.heatpump_optimizer.adapters.forecast")
    adapter.async_get_forecast = None
    monkeypatch.setitem(sys.modules, adapter.__name__, adapter)
    monkeypatch.delitem(sys.modules, name, raising=False)
    mod = importlib.import_module(name)
    monkeypatch.delitem(sys.modules, name)
    return mod


def _coordinator(monkeypatch, measured, forecasts):
    mod = _weather_mixin(monkeypatch)
    asked = []

    async def fetch(hass, entity_id):
        asked.append(entity_id)
        got = forecasts[entity_id]
        if isinstance(got, Exception):
            raise got
        return got

    monkeypatch.setattr(mod, "async_get_forecast", fetch)
    stub = SimpleNamespace(
        hass=None,
        forecast_sources=ForecastSources(),
        _weather_entity_ids=[A, B, C],
        sensor_hub=SimpleNamespace(measured_outdoor_temp=lambda: measured),
    )
    step = stub.method = mod.WeatherServicesMixin._score_weather_services
    return stub, asked, lambda now, src, pts: asyncio.run(step(stub, now, src, pts))


def test_the_others_are_asked_once_an_hour_and_the_one_in_use_is_not_asked_twice(monkeypatch):
    mine = points(T0, lambda t: 40.0)
    stub, asked, step = _coordinator(monkeypatch, 40.0, {B: mine, C: mine})
    step(T0, A, mine)
    step(T0 + timedelta(minutes=5), A, mine)
    assert asked == [B, C]
    assert all(set(p[2]) == {A, B, C} for p in stub.forecast_sources._pending)


def test_a_slow_service_does_not_cost_the_others_their_score(monkeypatch):
    mine = points(T0, lambda t: 40.0)
    stub, _asked, step = _coordinator(monkeypatch, 40.0, {B: TimeoutError(), C: mine})
    step(T0, A, mine)
    assert all(set(p[2]) == {A, C} for p in stub.forecast_sources._pending)
    assert len(stub.forecast_sources._pending) == 4


def test_no_outdoor_sensor_means_no_comparison(monkeypatch):
    stub, asked, step = _coordinator(monkeypatch, None, {})
    step(T0, A, points(T0, lambda t: 40.0))
    assert asked == [] and stub.forecast_sources._pending == []


def test_a_failure_never_reaches_the_update_cycle(monkeypatch):
    _stub, _asked, step = _coordinator(monkeypatch, 40.0, {B: RuntimeError("boom"), C: []})
    step(T0, A, points(T0, lambda t: 40.0))


def test_the_better_service_is_asked_first_after_it_takes_over(monkeypatch):
    stub, _asked, step = _coordinator(monkeypatch, 40.0, {})
    monkeypatch.setattr(fs, "MIN_DAYS", 1)
    monkeypatch.setattr(fs, "MIN_SAMPLES", 20)
    stub._weather_entity_ids = [A, B]
    bad, good = (lambda now, m=m: points(now, lambda t: 40.0 + m) for m in (6.0, 0.5))
    mod_fetch = {A: bad, B: good}

    async def fetch(hass, entity_id):
        return mod_fetch[entity_id](stub.now)

    monkeypatch.setitem(stub.method.__globals__, "async_get_forecast", fetch)
    for h in range(40):
        stub.now = T0 + timedelta(hours=h)
        first = stub.forecast_sources.order([A, B])[0]
        step(stub.now, first, mod_fetch[first](stub.now))
    assert stub.forecast_sources.order([A, B]) == [B, A]


def test_the_panel_gets_each_services_own_name(monkeypatch):
    mod = _weather_mixin(monkeypatch)
    log = ForecastSources()
    now = datetime.now(UTC).replace(minute=5)
    run(log, [A, B], {A: 3.0, B: 1.0}, days=2, start=now - timedelta(days=2))
    states = {A: SimpleNamespace(attributes={"friendly_name": "Service A"})}
    stub = SimpleNamespace(forecast_sources=log, _weather_entity_ids=[A, B], hass=SimpleNamespace(states=states))
    assert [s["name"] for s in mod.WeatherServicesMixin._weather_services(stub)["sources"]] == ["Service A", B]
    stub.forecast_sources = ForecastSources()
    assert mod.WeatherServicesMixin._weather_services(stub) is None


@pytest.mark.parametrize(
    ("reading", "expected"),
    [(None, None), (SimpleNamespace(value=33.0, stale=True), None), (SimpleNamespace(value=33.0, stale=False), 33.0)],
)
def test_only_a_live_sensor_reading_counts_as_measured(reading, expected):
    from custom_components.heatpump_optimizer.adapters.sensor_hub import SensorHub

    hub = SimpleNamespace(_outdoor_temp_entities=["sensor.patio"], _read_multi_temp=lambda ids, label: reading)
    assert SensorHub.measured_outdoor_temp(hub) == expected
