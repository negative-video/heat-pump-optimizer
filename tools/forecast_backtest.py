"""Scores for the forecast the panel shows, on real history. Used by tools/backtest.py.

The history goes through the real coordinator five minutes at a time, in the
order it happened. It learns as it does in the house, from the past only, and
is asked for a forecast every few hours through the same method the live
forecast comes from. So a change anywhere on that path is judged here, a new
house model included, as long as ``House.cycle`` feeds what it learns from.

Real outdoor temperatures stand in for the weather forecast: no weather
service's old forecasts were kept. What is scored is the integration's own part.

Each forecast is made three times:
  * as published: the thermostat's schedule is guessed, and so is when it runs
  * with the setpoints that really came: leaves the thermostat and the house
  * told when the equipment really ran: leaves the house alone
"""

from __future__ import annotations

import csv
import importlib.abc
import importlib.machinery
import json
import logging
import sqlite3
import sys
import types
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from physical_checks import scenario_failures  # noqa: E402

TZ = "America/New_York"
LOCATION = (40.0, -83.0)  # the test house's; the archive may hold the real one
ROOMS = "rooms*.db"
STEP = timedelta(minutes=5)
DAY = 288  # steps
LEADS = (1, 3, 6, 12, 24)
# After equipment starts, still air near the thermostat can send its reading
# the wrong way first. These minutes are scored on their own.
AFTER_START = tuple(range(1, 9))  # steps: 5 to 40 minutes
SEASON_STEPS = 48  # 4 hours of heating make a heating day, of cooling a cooling day
START_IDLE = 6  # steps the equipment must have rested for a start to count
START_WINDOW = 36  # steps, 3 hours: how far a forecast made at a start is run
NEXT_LIMIT = 72  # steps, 6 hours: a start further off than this counts as this far
WORST_SHARE = 0.05
# Scores from little history move more by chance, so they have to be worse by more.
LOOSE = {"after_fan": 0.10, "rooms_forecast": 0.10, "rooms_house": 0.10, "rooms_next_start": 0.10}
STALE = timedelta(hours=3)  # a room sensor silent this long is taken as gone

SCORES = {
    **{f"forecast_{h}h": f"forecast {h} h ahead, F off" for h in LEADS},
    "forecast_worst": f"forecast on the worst {WORST_SHARE:.0%} of days, F off",
    "forecast_heating": "forecast given the real setpoints, heating days, F off",
    "forecast_cooling": "forecast given the real setpoints, cooling days, F off",
    "forecast_mild": "forecast given the real setpoints, other days, F off",
    "house_heating": "house told when the equipment ran, heating days, F off",
    "house_cooling": "house told when the equipment ran, cooling days, F off",
    "house_mild": "house told when the equipment ran, other days, F off",
    "lean_heating": "house leans warm or cold, heating days, F",
    "lean_cooling": "house leans warm or cold, cooling days, F",
    "lean_mild": "house leans warm or cold, other days, F",
    "after_heat": "first 40 min after heat starts, F off",
    "after_cool": "first 40 min after cooling starts, F off",
    "after_fan": "first 40 min after the fan starts alone, F off",
    "next_start": "next heating or cooling start, min off",
    "run_end": "how long a run lasts, min off",
    "rooms_forecast": "room sensors: forecast, F off",
    "rooms_house": "room sensors: house told when the equipment ran, F off",
    "rooms_lean": "room sensors: house leans warm or cold, F",
    "rooms_next_start": "room sensors: next start, min off",
    "start_missed": "real starts outside the range given for them, share",
    "start_width": "width of that range, h",
    "start_missed_near": "real starts outside the range, start expected within the hour, share",
    "start_width_near": "width of the range, start expected within the hour, h",
    "start_missed_far": "real starts outside the range, start expected over three hours off, share",
    "start_likely": "next start against the likely time given, min off",
    "usual_missed": "real starts outside the usual range, share",
    "usual_width": "width of the usual range, h",
    "rooms_start_missed": "room sensors: real starts outside the range, share",
    "unphysical": "steady weather the final model leaves physical bounds in",
}
# Right to within this is right: a lean near nothing can double and still be nothing.
ENOUGH = {"lean_heating": 0.1, "lean_cooling": 0.1, "lean_mild": 0.1, "rooms_lean": 0.1}

# What no version may do worse than, whatever the released one did. The range
# claims four starts in five; the rooms' few weeks may stray further by chance.
# Near a start and far from it alike: one width for both is too wide near and
# too narrow far (0.18.0 missed 27% of the starts it expected over three hours
# off). The usual range claims half the starts.
LIMITS = {
    "start_missed": 0.25,
    "rooms_start_missed": 0.35,
    "start_missed_near": 0.25,
    "start_missed_far": 0.25,
    "usual_missed": 0.6,
}
# A range that misses less because it says less is no better, and one that
# misses more within the limit is no worse.
# The width is judged where a narrow range is worth most and costs no truth:
# with the start expected within the hour. Over all leads it is shown only, as
# a range that holds what it claims far ahead has to be wider there.
UNJUDGED = {"start_missed", "rooms_start_missed", "start_missed_near", "start_missed_far", "usual_missed", "start_width"}

# What a forecast of no change at all would score. Shown, not judged.
REFERENCE = {
    **{f"still_{h}h": f"no change at all, {h} h ahead, F off" for h in LEADS},
    "rooms_still": "no change at all, room sensors, F off",
}


# -- the integration without Home Assistant ----------------------------------


class _Base:
    def __class_getitem__(cls, _):
        return cls


def _fill(module: types.ModuleType) -> types.ModuleType:
    """Any name asked of ``module`` exists: a class to inherit from, or something to call."""

    def missing(name: str):
        if name.startswith("__"):
            raise AttributeError(name)
        return type(name, (_Base,), {}) if name[0].isupper() and not name.isupper() else MagicMock(name=name)

    module.__getattr__ = missing
    module.__path__ = []
    return module


class _Stubs(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def find_spec(self, name, path, target=None):
        if name.split(".")[0] == "homeassistant":
            return importlib.machinery.ModuleSpec(name, self, is_package=True)
        return None

    def create_module(self, spec):
        return _fill(types.ModuleType(spec.name))

    def exec_module(self, module):
        pass


def load_integration(repo: Path) -> SimpleNamespace:
    """The coordinator class of the checkout in ``repo`` and what is needed to drive it."""
    sys.path[:0] = [str(repo), str(repo / "tests")]
    name = "homeassistant.helpers.update_coordinator"
    if name not in sys.modules:
        module = types.ModuleType(name)
        module.DataUpdateCoordinator = module.CoordinatorEntity = _Base
        module.UpdateFailed = type("UpdateFailed", (Exception,), {})
        sys.modules[name] = module
    import conftest  # noqa: F401  (the tests' stand-ins, for what they do properly)

    for key, module in list(sys.modules.items()):
        if key.split(".")[0] == "homeassistant" and isinstance(module, types.ModuleType):
            _fill(module)
    if not any(isinstance(f, _Stubs) for f in sys.meta_path):
        sys.meta_path.insert(0, _Stubs())

    from custom_components.heatpump_optimizer import coordinator, coordinator_twin
    from custom_components.heatpump_optimizer.adapters.forecast import estimate_solar_elevation
    from custom_components.heatpump_optimizer.engine import twin
    from custom_components.heatpump_optimizer.engine.data_types import ForecastPoint
    from custom_components.heatpump_optimizer.engine.indoor_signal import IndoorSignal
    from custom_components.heatpump_optimizer.engine.performance_model import PerformanceModel
    from custom_components.heatpump_optimizer.learning.performance_profiler import PerformanceProfiler
    from custom_components.heatpump_optimizer.learning.twin_ledger import TwinLedger

    return SimpleNamespace(
        Coordinator=coordinator.HeatPumpOptimizerCoordinator,
        coordinator_twin=coordinator_twin,
        elevation=estimate_solar_elevation,
        twin=twin,
        ForecastPoint=ForecastPoint,
        IndoorSignal=IndoorSignal,
        PerformanceModel=PerformanceModel,
        PerformanceProfiler=PerformanceProfiler,
        TwinLedger=TwinLedger,
    )


# -- history -----------------------------------------------------------------


@dataclass
class Hour:
    """An hour of the house from before the archive's five-minute rows."""

    start: datetime  # UTC
    indoor: float | None  # means
    outdoor: float | None
    attic: float | None
    heat_min: float
    cool_min: float
    aux_min: float


@dataclass
class Row:
    """Five minutes of the house."""

    when: datetime  # UTC
    thermostat: float | None
    outdoor: float | None
    mode: str  # off, heat, cool, heat_cool
    heat_sp: float | None
    cool_sp: float | None
    action: str  # idle, fan, heating, cooling
    aux: bool = False
    rooms: dict[str, float] = field(default_factory=dict)
    humidity: float | None = None
    attic: float | None = None
    ran: str | None = None  # heat or cool when the equipment ran for most of it


def beestat_rows(names: list[str], twin) -> list[Row]:
    """The rows of the thermostat exports, oldest first, each time once."""
    zone, num = ZoneInfo(TZ), twin._num
    suffix = twin._SENSOR_SUFFIX
    heat_sp = cool_sp = None  # the last known, carried across a blank cell
    found: dict[datetime, Row] = {}
    for name in names:
        with open(name, newline="", encoding="utf-8") as handle:
            for r in csv.DictReader(handle):
                thermostat = num(r.get("Indoor Temperature"))
                if thermostat is None:
                    continue
                when = datetime.strptime(r["Timestamp"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=zone).astimezone(UTC)
                comp, aux, _fan = twin._beestat_runtime(r)
                action = twin._beestat_action(r)
                kind = {"heating": "heat", "cooling": "cool"}.get(action)
                # The integration looks at the thermostat at one moment, not
                # over five minutes. A row that ran for 20 seconds counted as
                # five minutes would teach it a weaker system than the real one.
                if kind and max(comp, aux) < 2.5:
                    action, kind = "idle", None
                heat_sp = num(r.get("Setpoint Heat")) or heat_sp
                cool_sp = num(r.get("Setpoint Cool")) or cool_sp
                found[when] = Row(
                    when=when,
                    thermostat=thermostat,
                    outdoor=num(r.get("Outdoor Temperature")),
                    mode=twin._BEESTAT_MODES.get((r.get("System Mode") or "").strip(), "off"),
                    heat_sp=heat_sp,
                    cool_sp=cool_sp,
                    action=action,
                    aux=aux >= 2.5,
                    rooms={
                        k[: -len(suffix)]: v for k in r if k and k.endswith(suffix) and (v := num(r[k])) is not None
                    },
                    humidity=num(r.get("Outdoor Humidity")),
                    ran=kind,
                )
    return [found[k] for k in sorted(found)]


def room_rows(path: Path) -> tuple[list[Row], dict]:
    """The rows of an archive of Home Assistant's own history, and what it says of the house.

    Table ``history(entity_id, state, ts, attributes)`` as Home Assistant
    returns it, and ``meta`` with ``roles`` (which sensor is what) and,
    optionally, ``house``: ``options``, ``location``, and ``export_own``, the
    exports' name for the sensor inside the thermostat.
    """
    db = sqlite3.connect(path)
    meta = {k: json.loads(v) for k, v in db.execute("select key, value from meta") if k in ("roles", "house")}
    roles = meta["roles"]

    def states(entity: str) -> tuple[list[datetime], list]:
        times, values = [], []
        for state, ts, attributes in db.execute(
            "select state, ts, attributes from history where entity_id = ? order by ts", (entity,)
        ):
            times.append(datetime.fromisoformat(ts.replace("Z", "+00:00")))
            values.append((state, json.loads(attributes) if attributes else {}))
        return times, values

    def number(series, when: datetime) -> float | None:
        times, values = series
        i = bisect_right(times, when) - 1
        if i < 0 or when - times[i] > STALE:
            return None
        try:
            value = float(values[i][0])
        except ValueError:
            return None
        return value * 1.8 + 32.0 if values[i][1].get("unit_of_measurement") == "°C" else value

    climate = states(roles["climate"])
    indoor = {e: states(e) for e in roles["indoor"]}
    outdoor = [states(e) for e in roles["outdoor"]]
    attic = states(roles["attic"]) if roles.get("attic") else ([], [])
    db.close()

    rows = []
    when = climate[0][0].replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    while when <= climate[0][-1]:
        i = bisect_right(climate[0], when) - 1
        state, a = climate[1][i]
        if state in ("off", "heat", "cool", "heat_cool") and when - climate[0][i] <= STALE:
            action = a.get("hvac_action") or "idle"
            single = a.get("temperature")
            low, high = a.get("target_temp_low"), a.get("target_temp_high")
            rows.append(
                Row(
                    when=when,
                    thermostat=a.get("current_temperature"),
                    outdoor=next((v for s in outdoor if (v := number(s, when)) is not None), None),
                    mode=state,
                    heat_sp=low if state == "heat_cool" else single,
                    cool_sp=high if state == "heat_cool" else single,
                    action=action,
                    rooms={e: v for e, s in indoor.items() if (v := number(s, when)) is not None},
                    attic=number(attic, when),
                    ran={"heating": "heat", "cooling": "cool"}.get(action),
                )
            )
        when += STEP
    return rows, meta


def earlier_hours(path: Path) -> list[Hour]:
    """The hours the house had lived with these sensors when the archive's rows begin, oldest first.

    Home Assistant forgets states after ten days but keeps hourly means. Table
    ``hourly(start, indoor, outdoor, attic, heat_min, cool_min, aux_min)``,
    optional; ``indoor`` is the mean of the room sensors.
    """
    db = sqlite3.connect(path)
    try:
        if not db.execute("select 1 from sqlite_master where type = 'table' and name = 'hourly'").fetchone():
            return []
        found = db.execute(
            "select start, indoor, outdoor, attic, heat_min, cool_min, aux_min from hourly order by start"
        ).fetchall()
    finally:
        db.close()
    return [Hour(datetime.fromisoformat(s).astimezone(UTC), *rest) for s, *rest in found]


def keep(archive: Path, pulled: Path) -> int:
    """Add a fresh pull to the archive, and say how many rows were new.

    Home Assistant forgets after ten days. A change judged on ten days is
    judged on their weather.
    """
    db = sqlite3.connect(archive)
    with db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS history (entity_id TEXT NOT NULL, state TEXT, ts TEXT NOT NULL,"
            " attributes TEXT, PRIMARY KEY (entity_id, ts))"
        )
        db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    db.execute("ATTACH ? AS pulled", (str(pulled),))
    with db:
        new = db.execute(
            "INSERT OR IGNORE INTO main.history SELECT entity_id, state, ts, attributes FROM pulled.history"
        ).rowcount
        db.execute("INSERT OR REPLACE INTO main.meta SELECT key, value FROM pulled.meta WHERE key = 'roles'")
    db.close()
    return new


# -- the house ---------------------------------------------------------------


class House:
    """The real coordinator, fed history instead of Home Assistant."""

    def __init__(
        self, kit: SimpleNamespace, options: dict | None = None, location=LOCATION, ledger=None, own=()
    ) -> None:
        self.kit = kit
        self.own = frozenset(own)  # the sensors inside the thermostat
        self.location = location
        c = self.coordinator = object.__new__(kit.Coordinator)
        c.entry = SimpleNamespace(options=dict(options or {}), data={})
        c.profiler = kit.PerformanceProfiler()
        c.model = kit.PerformanceModel.from_defaults()
        c.indoor_signal = kit.IndoorSignal(TZ)
        c.twin_ledger = ledger or kit.TwinLedger(TZ, *location)
        c.twin_ledger.thermostat = c._twin_thermostat()
        c._forecast_basis = "thermostat"
        self.next_start = None  # the range that came with the last published forecast, where the version has one
        c._aux_heat_type = "electric_strip"
        # Running each finished day again for the savings is half the work and no part of the forecast.
        c.twin_ledger._simulate = lambda inputs, *_a, **_k: {"date": inputs.date, "simulated": False, "arms": {}}

    def cycle(self, row: Row) -> float | None:
        """One update cycle's learning. Returns the house as the panel shows it."""
        c = self.coordinator
        elevation = self.kit.elevation(*self.location, row.when)
        step = c.indoor_signal.step(row.rooms, row.thermostat, row.action, row.when, thermostat_sensors=self.own)
        if step.skip_learning:
            c.profiler._previous_indoor_temp = c.profiler._previous_timestamp = None
        if step.house is not None and row.outdoor is not None:
            c.profiler.record_observation(
                indoor_temp=step.house,
                outdoor_temp=row.outdoor,
                hvac_action=row.action,
                hvac_mode=row.mode,
                aux_heat_active=row.aux,
                now=row.when,
                attic_temp=row.attic,
                sun_elevation=elevation,
            )
        done = c.twin_ledger.record_cycle(
            row.when,
            indoor_temp=step.house,
            offset=step.offset,
            outdoor_temp=row.outdoor,
            hvac_mode=row.mode,
            target_temp=row.cool_sp if row.mode == "cool" else row.heat_sp,
            target_low=row.heat_sp,
            target_high=row.cool_sp,
            hvac_action=row.action,
            aux_active=row.aux,
            sun_elevation=elevation,
            outdoor_humidity=row.humidity,
            cloud=_cloud(row),
        )
        if done is not None:
            day, next_top = done
            c.twin_ledger.close_day(day, base_model=c._get_active_model(), next_top=next_top)
        return c.indoor_signal.model_temperature(step, row.when)

    def lived(self, hours: list[Hour]) -> int:
        """Learn from ``hours``, as the house had before its rows begin. Returns the days taken in.

        Both things a version can forecast from get them: the twin ledger, as
        finished days, and the profiler. An hour cannot say how fast the house
        warmed while the heat was on for part of it, so the profiler gets only
        the hours the equipment ran all through or not at all.
        """
        c, zone = self.coordinator, ZoneInfo(TZ)
        by_start = {h.start: h for h in hours}

        def top(when: datetime) -> float | None:
            pair = [by_start.get(when - timedelta(hours=1)), by_start.get(when)]
            values = [h.indoor for h in pair if h is not None and h.indoor is not None]
            return sum(values) / 2 if len(values) == 2 else None

        for h in hours:
            a, b = top(h.start), top(h.start + timedelta(hours=1))
            ran = {"heating": h.heat_min, "cooling": h.cool_min, "idle": 60.0 - h.heat_min - h.cool_min}
            action = max(ran, key=ran.get)
            if a is None or b is None or h.outdoor is None or ran[action] < 59.0 or 1.0 < h.aux_min < 59.0:
                continue
            c.profiler._previous_indoor_temp = c.profiler._previous_timestamp = None
            for k in range(13):
                when = h.start + STEP * k
                c.profiler.record_observation(
                    indoor_temp=a + (b - a) * k / 12,
                    outdoor_temp=h.outdoor,
                    hvac_action=action,
                    hvac_mode="heat_cool",
                    aux_heat_active=h.aux_min >= 59.0,
                    now=when,
                    attic_temp=h.attic,
                    sun_elevation=self.kit.elevation(*self.location, when),
                )
        c.profiler._previous_indoor_temp = c.profiler._previous_timestamp = None

        taken = 0
        for day in sorted({h.start.astimezone(zone).date() for h in hours}):
            midnight, after = (
                datetime(d.year, d.month, d.day, tzinfo=zone).astimezone(UTC) for d in (day, day + timedelta(days=1))
            )
            starts = [midnight + timedelta(hours=i) for i in range(round((after - midnight) / timedelta(hours=1)))]
            found = [by_start.get(s) for s in starts]
            if any(h is None or h.indoor is None or h.outdoor is None for h in found):
                continue
            inputs = self.kit.twin.DayInputs.from_dict(
                {
                    "date": day.isoformat(),
                    "start_utc": midnight.isoformat(),
                    "hours": len(found),
                    "outdoor": [h.outdoor for h in found],
                    "cloud": [_cloud(h) for h in found],
                    "indoor_start": top(midnight),
                    "indoor": [h.indoor for h in found],
                    "indoor_top": [top(s) for s in starts],
                    "heat_min": [h.heat_min for h in found],
                    "cool_min": [h.cool_min for h in found],
                    "aux_min": [h.aux_min for h in found],
                    "covered_min": 60.0 * len(found),
                    "source": "recorder",
                }
            )
            c.twin_ledger.close_day(inputs, base_model=c._get_active_model(), next_top=top(after))
            taken += 1
        return taken

    def weather(self, rows: list[Row]) -> list:
        """The hours ahead as a forecast would give them, had it been right."""
        out = []
        for r in rows:
            out.append(
                self.kit.ForecastPoint(
                    time=r.when,
                    outdoor_temp=r.outdoor,
                    humidity=r.humidity,
                    cloud_cover=_cloud(r),
                    sun_elevation=self.kit.elevation(*self.location, r.when),
                )
            )
        return out

    def forecast(self, indoor: float, ahead: list[Row], how: str = "published") -> list:
        """The published forecast from ``ahead[0]``, or with more of the truth given away (``how``)."""
        c, module, now = self.coordinator, self.kit.coordinator_twin, ahead[0]
        state = SimpleNamespace(
            indoor_temp=indoor,
            hvac_mode=now.mode,
            hvac_action=now.action,
            target_temp={"heat": now.heat_sp, "cool": now.cool_sp}.get(now.mode),
            target_temp_low=now.heat_sp if now.mode == "heat_cool" else None,
            target_temp_high=now.cool_sp if now.mode == "heat_cool" else None,
        )
        weather = self.weather([*ahead[:-1:12], ahead[-1]])
        usual = module.expected_entries, module.ThermalSimulator
        try:
            if how != "published":
                entries = self._real_entries(ahead)
                module.expected_entries = lambda *_a, **_k: entries
            if how == "told":
                module.ThermalSimulator = _told(usual[1], ahead)
            path = c._thermostat_schedule_simulation(now.when, ahead[-1].when, state, weather, c._get_active_model())
            if how == "published" and hasattr(c, "_next_start_search"):
                search = c._next_start_search(now.when, state, weather, c._get_active_model())
                self.next_start = search() if search is not None else None
                c.twin_ledger.starts.hold(self.next_start)
        finally:
            module.expected_entries, module.ThermalSimulator = usual
        if not path or len(path) < len(ahead):
            raise RuntimeError(f"no {how} forecast from {now.when}")
        if how == "told":
            for point, row in zip(path, ahead[:-1], strict=False):
                if (point.hvac_mode if point.hvac_running else None) != (row.ran if row.mode != "off" else None):
                    raise RuntimeError("the simulator no longer runs when it is told to: see _told()")
        return path

    def _real_entries(self, ahead: list[Row]) -> list:
        twin, rows = self.kit.twin, []
        for i, r in enumerate(ahead):
            single = r.cool_sp if r.mode == "cool" else r.heat_sp
            twin.append_row(rows, 5 * i, *twin.setpoint_row(r.mode, single, r.heat_sp, r.cool_sp))
        return twin.schedule_entries(rows, ahead[0].when, 5 * (len(ahead) - 1))


def _cloud(row: Row | Hour) -> float | None:
    """Cloud cover as the attic tells it: well above the outdoors, it has the sun on it."""
    if row.attic is None or row.outdoor is None:
        return None
    return 0.1 if row.attic - row.outdoor > 10 else 0.9


def _told(base, ahead: list[Row]):
    """``base``, with a thermostat that runs the equipment when it really ran."""
    start = ahead[0].when

    class Told(base):
        def __init__(self, model, **kwargs):
            kwargs["preheat"] = False
            super().__init__(model, **kwargs)
            self._row = ahead[0]

        def _get_schedule_entry(self, when, schedule):
            self._row = ahead[min(len(ahead) - 1, round((when - start) / STEP))]
            return super()._get_schedule_entry(when, schedule)

        def _thermostat_step(self, entry, observed, hvac_on, mode):
            ran = self._row.ran
            target = entry.target_temp if entry.target_temp is not None else observed
            return (ran or "off"), target, ran is not None

        def _aux_runtime_engaged(self, *_args, **_kwargs):
            return self._row.aux

        def _aux_engaged(self, *_args, **_kwargs):
            return self._row.aux

    return Told


# -- scoring -----------------------------------------------------------------


@dataclass
class Tally:
    """Misses by name: ``(day, F or minutes off)``."""

    misses: dict[str, list[tuple[date, float]]] = field(default_factory=dict)
    # Misses with their sign. A house that heats too weakly can hide in the
    # size of the misses, as wide as they are, but not in which way they lean.
    sums: dict[str, list[float]] = field(default_factory=dict)

    def add(self, name: str, day: date, *off: float) -> None:
        self.misses.setdefault(name, []).extend((day, abs(v)) for v in off)

    def mean(self, name: str) -> float | None:
        if signed := self.sums.get(name):
            return abs(sum(signed) / len(signed))
        found = [v for _, v in self.misses.get(name, ())]
        return sum(found) / len(found) if found else None

    def worst(self, name: str) -> float | None:
        """The mean of the worst days."""
        days: dict[date, list[float]] = {}
        for day, v in self.misses.get(name, ()):
            days.setdefault(day, []).append(v)
        means = sorted((sum(v) / len(v) for v in days.values()), reverse=True)
        kept = means[: max(1, round(len(means) * WORST_SHARE))]
        return sum(kept) / len(kept) if kept else None


def _runs(modes: list[str | None]) -> int | None:
    """The step at which the equipment, off at step 0, first runs."""
    return next((k for k, m in enumerate(modes) if k and m), None)


def _simulated(path: list) -> list[str | None]:
    return [p.hvac_mode if p.hvac_running else None for p in path]


def _range_score(tally: Tally, day: date, expected, started: datetime | None) -> None:
    """Whether the start came inside the range given for it, and how wide that was."""
    end = expected.latest or expected.until
    if started is None or started > expected.until:
        missed = expected.latest is not None
    else:
        missed = not expected.earliest - STEP <= started <= end + STEP
    width = (end - expected.earliest) / timedelta(hours=1)
    tally.add("start_missed", day, float(missed))
    tally.add("start_width", day, width)
    if expected.at is not None:
        ahead = expected.at - expected.made
        if ahead < timedelta(hours=1):
            tally.add("start_missed_near", day, float(missed))
            tally.add("start_width_near", day, width)
        elif ahead > timedelta(hours=3):
            tally.add("start_missed_far", day, float(missed))
    if started is None or started > expected.until:
        return
    likely = getattr(expected, "likely", None) or expected.at
    if likely is not None:
        tally.add("start_likely", day, (started - likely) / timedelta(minutes=1))
    low, high = getattr(expected, "usual_from", None), getattr(expected, "usual_to", None)
    if low is not None and high is not None:
        tally.add("usual_missed", day, float(not low - STEP <= started <= high + STEP))
        tally.add("usual_width", day, (high - low) / timedelta(hours=1))


def _whole(ahead: list[Row], shown: list) -> bool:
    return all(r.outdoor is not None and v is not None for r, v in zip(ahead, shown, strict=True)) and (
        ahead[-1].when - ahead[0].when == STEP * (len(ahead) - 1)
    )


def run(house: House, rows: list[Row], every: int, warm_up: int) -> Tally:
    """Feed ``rows`` to ``house``, forecasting every ``every`` steps after ``warm_up``, and score it.

    What is shown at a time is known only once that row has been fed, so the
    forecasts wait and are scored at the end.
    """
    tally, shown, made = Tally(), [], []
    zone = ZoneInfo(TZ)
    for i, row in enumerate(rows):
        shown.append(house.cycle(row))
        if i < warm_up or shown[-1] is None:
            continue
        kinds = []
        if i % every == 0:
            kinds.append(("ahead", DAY + 1))
        rested = all(r.action == "idle" for r in rows[i - START_IDLE : i])
        if row.action != "idle" and rested:
            kinds.append(("start", START_WINDOW + 1))
        for kind, length in kinds:
            ahead = rows[i : i + length]
            if len(ahead) < length or not _whole(ahead, [0] * length):
                continue
            hows = ("published", "setpoints", "told") if kind == "ahead" else ("setpoints",)
            paths = {how: house.forecast(shown[-1], ahead, how) for how in hows}
            made.append((kind, i, paths, house.next_start if kind == "ahead" else None))

    for kind, i, paths, expected in made:
        ahead = rows[i : i + (DAY if kind == "ahead" else START_WINDOW) + 1]
        truth = shown[i : i + len(ahead)]
        if any(v is None for v in truth):
            continue
        day = ahead[0].when.astimezone(zone).date()
        off = {how: [p.indoor_temp - t for p, t in zip(path, truth, strict=False)] for how, path in paths.items()}
        ran = [r.ran for r in ahead]
        path = _simulated(paths["setpoints"])
        if kind == "ahead" and expected is not None:
            started = next((r.when for r in ahead[1:] if r.action in ("heating", "cooling")), None)
            _range_score(tally, day, expected, started)
        if kind == "ahead":
            for h in LEADS:
                tally.add(f"forecast_{h}h", day, off["published"][12 * h])
                tally.add("published", day, off["published"][12 * h])
                tally.add(f"still_{h}h", day, truth[12 * h] - truth[0])
                tally.add("still", day, truth[12 * h] - truth[0])
            hours = {"heating": ran.count("heat"), "cooling": ran.count("cool")}
            season = max(hours, key=hours.get)
            if hours[season] < SEASON_STEPS:
                season = "mild"
            tally.add(f"forecast_{season}", day, *(off["setpoints"][12 * h] for h in LEADS))
            tally.add(f"house_{season}", day, *(off["told"][12 * h] for h in LEADS))
            for name in ("lean", f"lean_{season}"):
                tally.sums.setdefault(name, []).extend(off["told"][12 * h] for h in LEADS)
            tally.add("house", day, *(off["told"][12 * h] for h in LEADS))
            if ahead[0].action == "idle":
                real = _runs([None if r.action in ("idle", "fan") else r.action for r in ahead])
                guess = _runs(path)
                a, b = (min(NEXT_LIMIT, NEXT_LIMIT if k is None else k) for k in (real, guess))
                if min(a, b) < NEXT_LIMIT:
                    tally.add("next_start", day, 5.0 * (a - b))
            continue
        name = {"heating": "after_heat", "cooling": "after_cool"}.get(ahead[0].action, "after_fan")
        # A run that ended within the 40 minutes is another matter: that is run_end's.
        if all(r.action == ahead[0].action for r in ahead[:3]):
            tally.add(name, day, *(off["setpoints"][k] for k in AFTER_START))
        if name != "after_fan":
            running = [r.action in ("heating", "cooling") for r in ahead]
            real = next((k for k, on in enumerate(running) if not on), len(ahead) - 1)
            guess = next((k for k, m in enumerate(path) if not m), len(ahead) - 1)
            tally.add("run_end", day, 5.0 * (real - guess))
    return tally


def score(repo: Path, exports: list[str], folder: Path) -> dict[str, float]:
    """The forecast scores of the checkout in ``repo``, lower is better."""
    kit = load_integration(repo)
    logging.disable(logging.CRITICAL)
    archives = sorted(folder.glob(ROOMS))
    rooms, meta = room_rows(archives[-1]) if archives else ([], {})
    about = meta.get("house", {})
    location = tuple(about.get("location") or LOCATION)

    house = House(kit, location=location, own=about.get("export_own") or ())
    # 7 h 5 min apart, so every time of day gets its turn; two weeks to learn first.
    whole = run(house, beestat_rows(exports, kit.twin), every=85, warm_up=14 * DAY)
    out = {name: whole.mean(name) for name in SCORES if not name.startswith("rooms_")}
    out["forecast_worst"] = whole.worst("published")
    out["unphysical"] = len(scenario_failures(house.coordinator._get_active_model()))
    out.update({f"still_{h}h": whole.mean(f"still_{h}h") for h in LEADS})
    if rooms:
        # What the house had when these began: the exports imported, then the days its rooms were read before them.
        own = meta["roles"].get("thermostat_own") or ()
        ledger = house.coordinator.twin_ledger
        ledger._open = None  # its last day would end among the rooms' own
        for day in ledger.inputs.values():
            day.source = "import"  # read by the export's sensors, not by the rooms
        runs = ledger.fit.heat_runs
        for kind in [k for k in runs if k.startswith("air_")]:
            runs[f"{kind}:import"] = runs.pop(kind)
        if hasattr(ledger, "starts"):
            ledger.starts = type(ledger.starts)()  # the live house has settled none yet
        lived = House(kit, about.get("options"), location, ledger=ledger, own=own)
        lived.lived(earlier_hours(archives[-1]))
        # Hourly while there is little, thinner as the archive grows; odd, to reach every time of day.
        found = run(lived, rooms, every=max(13, len(rooms) // 300 | 1), warm_up=3 * DAY)
        out["rooms_forecast"] = found.mean("published")
        out["rooms_house"] = found.mean("house")
        out["rooms_lean"] = found.mean("lean")
        out["rooms_next_start"] = found.mean("next_start")
        out["rooms_start_missed"] = found.mean("start_missed")
        out["rooms_still"] = found.mean("still")
    return {k: v for k, v in out.items() if v is not None}
