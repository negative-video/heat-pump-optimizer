"""The release check that scores the published forecast on history (tools/forecast_backtest.py).

The house here is made up. The scoring runs in a process of its own: it loads
the whole coordinator over looser stand-ins than these tests use.
"""

from __future__ import annotations

import csv
import json
import math
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
import backtest  # noqa: E402
import forecast_backtest  # noqa: E402

DAYS = 24
ROOM_DAYS = 6
COLUMNS = [
    "Timestamp",
    "Compressor 1",
    "Compressor 2",
    "Compressor Mode",
    "Auxiliary Heat 1",
    "Auxiliary Heat 2",
    "Fan",
    "System Mode",
    "Indoor Temperature",
    "Outdoor Temperature",
    "Outdoor Humidity",
    "Setpoint Cool",
    "Setpoint Heat",
    "Hall - Temperature",
]


def _house(start: datetime, days: int):
    """``(time, indoor, outdoor, setpoint, heating)`` every five minutes, from a thermostat with a night setback."""
    indoor, heating = 67.0, False
    for i in range(days * 288):
        when = start + timedelta(minutes=5 * i)
        hour = when.hour + when.minute / 60
        outdoor = 36 + 8 * math.sin((hour - 9) / 24 * 2 * math.pi) + 4 * math.sin(i / 700)
        setpoint = 68 if 6 <= hour < 22 else 63
        heating = indoor < setpoint + (0.5 if heating else -0.5)
        yield when, indoor, outdoor, setpoint, heating
        indoor += ((3.5 if heating else 0.0) - 0.05 * (indoor - outdoor)) / 12


@pytest.fixture(scope="module")
def history(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("history")
    with open(folder / "Beestat made up.csv", "w", newline="", encoding="utf-8") as handle:
        out = csv.writer(handle)
        out.writerow(COLUMNS)
        for when, indoor, outdoor, setpoint, heating in _house(datetime(2026, 1, 5), DAYS):
            ran = 300 if heating else 0
            out.writerow(
                [when, ran, 0, "heat" if heating else "", 0, 0, ran, "heat"]
                + [round(indoor, 1), round(outdoor, 1), 60, 76, setpoint, round(indoor - 0.4, 1)]
            )
    _archive(folder / "rooms.db", datetime(2026, 2, 2), ROOM_DAYS)
    return folder


def _add_hours(path: Path, start: datetime, days: int) -> None:
    """The hourly means from before an archive's rows."""
    rows, made = list(_house(start, days)), []
    for i in range(0, len(rows), 12):
        hour = rows[i : i + 12]
        when = (hour[0][0] + timedelta(hours=5)).replace(tzinfo=UTC).isoformat()
        made.append((when, *(sum(r[k] for r in hour) / 12 for k in (1, 2)), None, 5.0 * sum(r[4] for r in hour), 0, 0))
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE hourly (start, indoor, outdoor, attic, heat_min, cool_min, aux_min)")
    db.executemany("INSERT INTO hourly VALUES (?,?,?,?,?,?,?)", made)
    db.commit()
    db.close()


def _archive(path: Path, start: datetime, days: int, roles: dict | None = None) -> None:
    db = sqlite3.connect(path)
    db.execute(
        "CREATE TABLE history (entity_id TEXT NOT NULL, state TEXT, ts TEXT NOT NULL, attributes TEXT,"
        " PRIMARY KEY (entity_id, ts))"
    )
    db.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    roles = roles or {
        "climate": "climate.house",
        "outdoor": ["sensor.outside"],
        "indoor": ["sensor.hall", "sensor.stat"],
        "thermostat_own": ["sensor.stat"],
    }
    db.execute("INSERT INTO meta VALUES ('roles', ?)", (json.dumps(roles),))
    for when, indoor, outdoor, setpoint, heating in _house(start, days):
        ts = (when + timedelta(hours=5)).replace(tzinfo=UTC).isoformat()
        attributes = {
            "current_temperature": round(indoor, 1),
            "temperature": setpoint,
            "hvac_action": "heating" if heating else "idle",
        }
        db.executemany(
            "INSERT INTO history VALUES (?,?,?,?)",
            [
                ("climate.house", "heat", ts, json.dumps(attributes)),
                ("sensor.outside", str(round(outdoor, 1)), ts, None),
                ("sensor.hall", str(round(indoor - 0.4, 1)), ts, None),
                ("sensor.stat", str(round(indoor, 1)), ts, None),
            ],
        )
    db.commit()
    db.close()


SCRIPT = """
import json, sys
from pathlib import Path
repo, folder, change = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
sys.path.insert(0, str(repo / "tools"))
import forecast_backtest as f
kit = f.load_integration(repo)
base = kit.coordinator_twin.ThermalSimulator
if change == "weak heat":
    from custom_components.heatpump_optimizer.engine.twin_house import HouseModel
    for model in (kit.PerformanceModel, HouseModel):
        model.heating_delta = lambda *a, usual=model.heating_delta, **k: 0.6 * usual(*a, **k)
if change == "which model":
    seen = []
    usual = kit.Coordinator._get_active_model
    kit.Coordinator._get_active_model = lambda self: seen.append(usual(self)) or seen[-1]
if change == "deaf":
    class Deaf(base):
        def simulate(self, *a, **k):
            self._thermostat_step = lambda entry, observed, on, mode: ("off", observed, False)
            return super().simulate(*a, **k)
    kit.coordinator_twin.ThermalSimulator = Deaf
if change == "earlier":
    seen = []
    usual_run = f.run
    def run(house, rows, *a, **k):
        fit = house.coordinator.twin_ledger.fit
        held = sorted(d for d in house.coordinator.twin_ledger.inputs if d >= "2026-01-28")
        seen.append([held, len(fit._recent_days), house.coordinator.profiler.total_observations])
        return usual_run(house, rows, *a, **k)
    f.run = run
print(json.dumps(f.score(repo, sorted(str(p) for p in folder.glob("Beestat*.csv")), folder)))
if change == "earlier":
    print(json.dumps(seen[-1]))
if change == "which model":
    print(json.dumps([type(m).__name__ for m in seen]))
"""


def _score(history: Path, change: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", SCRIPT, str(REPO), str(history), change], capture_output=True, text=True, cwd=REPO
    )


@pytest.fixture(scope="module")
def released(history) -> dict[str, float]:
    done = _score(history)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.splitlines()[-1])


class TestScoring:
    def test_the_real_forecast_is_scored(self, released):
        # These made-up days never rest three hours: no start is seen from that far off.
        winter = {k for k in forecast_backtest.SCORES if not k.endswith(("_cooling", "_mild", "_cool", "_fan", "_far"))}
        assert winter <= set(released)
        assert all(math.isfinite(v) for v in released.values())

    def test_a_simple_house_is_forecast_well(self, released):
        """One temperature, steady habits: what the model assumes. A miss here is the scoring's own."""
        assert released["house_heating"] < 0.5
        assert released["forecast_24h"] < 1.0
        assert released["forecast_24h"] < 0.5 * released["still_12h"]

    def test_a_worse_house_model_is_refused(self, history, released):
        done = _score(history, "weak heat")
        assert done.returncode == 0, done.stderr[-2000:]
        problems = backtest.worse(
            {**dict.fromkeys(backtest.SCORES, 1.0), **released},
            {**dict.fromkeys(backtest.SCORES, 1.0), **json.loads(done.stdout.splitlines()[-1])},
        )
        assert any("house told" in p for p in problems)
        assert any(p.startswith("room sensors: house") for p in problems)

    def test_the_forecast_runs_on_the_twins_fit_once_there_is_one(self, history):
        """The lookup tables and the twin were two rival models of one house."""
        done = _score(history, "which model")
        assert done.returncode == 0, done.stderr[-2000:]
        used = json.loads(done.stdout.splitlines()[-1])
        assert used[0] == "PerformanceModel" and used[-1] == "HouseModel"
        since = used.index("HouseModel")
        assert set(used[since:]) == {"HouseModel"}

    def test_a_simulator_that_stops_listening_is_an_error(self, history):
        """The house can only be judged alone while the simulator runs when it is told to."""
        done = _score(history, "deaf")
        assert done.returncode != 0
        assert "no longer runs when it is told to" in done.stderr


class TestEarlierDays:
    """The house had weeks with its rooms before the archive's rows. A replay
    that starts without them judges a house nobody has: its room lean was a
    third too high."""

    def test_both_learners_have_them_before_the_rooms_begin(self, history, tmp_path):
        for name in history.iterdir():
            (tmp_path / name.name).write_bytes(name.read_bytes())
        found = {}
        for days in (0, 4):
            if days:
                _add_hours(tmp_path / "rooms.db", datetime(2026, 1, 29), days)
            done = _score(tmp_path, "earlier")
            assert done.returncode == 0, done.stderr[-2000:]
            found[days] = json.loads(done.stdout.splitlines()[-1])
        # The first and last day have no hour beside them on one side; they still count.
        given = ["2026-01-29", "2026-01-30", "2026-01-31", "2026-02-01"]
        assert found[4][0] == sorted({*found[0][0], *given})
        assert found[4][1] == 4  # the rooms' own, and none of the export's
        assert found[0][2] == 0 and found[4][2] > 100

    def test_an_hour_the_heat_ran_for_part_of_teaches_the_profiler_nothing(self):
        kit = SimpleNamespace(
            elevation=lambda *_a: 0.0,
            twin=SimpleNamespace(DayInputs=None),
        )
        noted = []
        house = object.__new__(forecast_backtest.House)
        house.kit, house.location = kit, (40.0, -83.0)
        profiler = SimpleNamespace(record_observation=lambda **k: noted.append((k["hvac_action"], k["now"])))
        house.coordinator = SimpleNamespace(profiler=profiler)
        at = datetime(2026, 1, 5, 12, tzinfo=UTC)
        ran = [0.0, 0.0, 30.0, 60.0, 60.0, 0.0]
        hours = [
            forecast_backtest.Hour(at + timedelta(hours=i), 65.0 + i, 30.0, None, minutes, 0.0, 0.0)
            for i, minutes in enumerate(ran)
        ]
        assert house.lived(hours) == 0  # no whole day here
        assert {(action, when.hour) for action, when in noted if when.minute} == {
            ("idle", 13),
            ("heating", 15),
            ("heating", 16),
        }


ALIKE = dict.fromkeys(backtest.SCORES, 1.0) | dict.fromkeys(forecast_backtest.LIMITS, 0.1)


class TestVerdict:
    def test_a_score_that_vanishes_is_worse(self):
        released = ALIKE
        checkout = {k: v for k, v in released.items() if k != "forecast_6h"}
        assert any("no longer scored" in p for p in backtest.worse(released, checkout))

    def test_history_without_rooms_is_not(self):
        both = {k: v for k, v in ALIKE.items() if not k.startswith("rooms_")}
        assert not backtest.worse(both, dict(both))

    def test_little_history_has_to_be_worse_by_more(self):
        released = ALIKE
        assert not backtest.worse(released, {**released, "rooms_forecast": 1.06})
        assert backtest.worse(released, {**released, "rooms_forecast": 1.12})
        assert backtest.worse(released, {**released, "forecast_6h": 1.06})

    def test_a_range_that_misses_too_much_fails_whatever_it_replaces(self):
        """The first ranges held 40 to 60% of what came and were called 90%."""
        new = {k: v for k, v in ALIKE.items() if k not in ("start_missed", "start_width")}
        assert not backtest.worse(new, {**ALIKE, "start_missed": 0.2, "start_width": 4.0})
        assert backtest.worse(new, {**ALIKE, "start_missed": 0.4})
        assert backtest.worse({**ALIKE, "start_missed": 0.5}, {**ALIKE, "start_missed": 0.4})
        # More misses within the limit buy a narrower range.
        assert not backtest.worse(ALIKE, {**ALIKE, "start_missed": 0.2})
        # The width is judged with the start expected within the hour. Over all leads it is not:
        # a range that holds what it claims far ahead is wider there, and one that does not fails.
        assert backtest.worse(ALIKE, {**ALIKE, "start_width_near": 1.1})
        assert not backtest.worse(ALIKE, {**ALIKE, "start_width": 1.1})
        assert backtest.worse(ALIKE, {**ALIKE, "start_missed_far": 0.27})
        assert backtest.worse(ALIKE, {**ALIKE, "usual_missed": 0.7})


class TestArchive:
    """Home Assistant keeps ten days. Each pull is added to what was kept before."""

    def test_pulls_add_up_and_the_house_is_kept(self, tmp_path):
        archive, first, second = (tmp_path / n for n in ("rooms.db", "a.db", "b.db"))
        _archive(first, datetime(2026, 2, 2), 2)
        _archive(second, datetime(2026, 2, 3), 2, roles={"climate": "climate.house", "indoor": ["sensor.hall"]})
        forecast_backtest.keep(archive, first)
        db = sqlite3.connect(archive)
        db.execute("INSERT INTO meta VALUES ('house', '{\"options\": {}}')")
        db.commit()
        db.close()
        forecast_backtest.keep(archive, second)
        forecast_backtest.keep(archive, second)
        db = sqlite3.connect(archive)
        assert db.execute("SELECT count(*) FROM history WHERE entity_id = 'sensor.hall'").fetchone() == (3 * 288,)
        meta = dict(db.execute("SELECT key, value FROM meta"))
        db.close()
        assert json.loads(meta["roles"])["indoor"] == ["sensor.hall"]
        assert "house" in meta
