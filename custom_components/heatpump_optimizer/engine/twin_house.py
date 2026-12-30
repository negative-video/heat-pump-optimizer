"""The house model: rates fitted from the home's own history, with stored heat and delayed sun.

One model for everything that asks what the house will do: the forecast, the
plan and the twin's savings (``HouseModel`` for the first two, ``TwinHouseModel``
for the third; the physics is ``_HousePhysics``, once).

Pure Python: no Home Assistant imports and no numpy. Design of record:
``docs/internal/TWIN_STATS_SPEC.md`` sections 3.5 and 3.6.

Why this exists: replayed over a year, the Beestat-profile ``PerformanceModel``
missed real runtime by a quarter to a third (Gate A, heating and cooling both
``poor``). Its tables bake average drift into each outdoor bin at whatever
indoor temperature the house happened to hold, and carry no sun. The same
simple physics fitted from the house's own hourly data, with sun that is
stored and released hours later, tracks it.

Model, all rates in F/hr per 5-minute step::

    drift = k * (T_out - T_in) + c + s . sun(t) + g * (T_stored - T_in)
    heat  = a_h + b_h * T_out + drift          compressor heating (net)
    cool  = a_c + b_c * T_out + drift          cooling (net)
    aux   = heat + a_x                         strips on top of the compressor

``T_stored`` is the heat held in walls, floors and furniture, taken as the
indoor temperature seen through a 12 h lag. Without it a run warms the air too
slowly at first, the air stays warm too long after one, and a forecast a day
ahead was no better than assuming no change (docs/dev/house-physics.md).

How hard the stored heat pulls on the air (``g``) is the one coefficient the
fit below cannot see: over two hours the walls have hardly moved, so the fit
puts it three to ten times too low, and differently on each half of the days.
It is taken instead as the value that best follows whole days the fit did not
see, told when the equipment ran (``TwinFit.stored_pull``). The other
coefficients are then fitted around it.

``sun(t)`` is five features: clear-sky sun on the roof and on one wall
(``wall_az``, picked from the data), the same two through a 2 h lag, and their
sum through an 8 h lag. The lags are how heat soaked into the attic and the
walls in the afternoon keeps arriving in the evening and overnight.

The fit is kept as running sums (sufficient statistics), split into two folds
by day parity and decayed with a one-year half-life, so winter coefficients
survive a summer and every day can be simulated by a model that never saw it.

The house's own recent days can count for more than the rest. An imported
export reads the house with other sensors than the integration does, and a
house read in a hallway and one bedroom cools more slowly at night than the
same house read in six rooms. How little the rest then counts is not assumed:
it is the weight that best predicts recent days the fit did not see.

Known limits, stated rather than fixed: sun is clear-sky scaled by cloud cover,
and the fit is linear in outdoor temperature.
"""

from __future__ import annotations

import copy
import math
import statistics
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta

from .data_types import ForecastPoint
from .moving_air import FITTED, IMPORTED, N_TAUS, learn_air
from .moving_air import MODES as AIR_KINDS
from .performance_model import MIN_DRIFT_SLOPE, PerformanceModel
from .twin import STEP_MINUTES, STEPS_PER_HOUR, DayInputs, RunTracker

# ── Tunables ──────────────────────────────────────────────────────────

SUN_LAG_FAST_H = 2.0
SUN_LAG_SLOW_H = 8.0
# Hours of weather run through the lag filters before local midnight. Three
# slow time constants, so the state at midnight no longer depends on where
# the filter started.
SUN_LEAD_IN_H = 72
# How far the stored heat trails the air. Checked from 6 to 40 h on 20 months of
# a thermostat and on six room sensors: 12 is within 2% of the best on both.
STORED_LAG_H = 12.0
# The fit looks at the change over this many hours. Over a single one the
# thermostat's own noise and the dip at the start of a run weigh too much.
ROW_SPAN_H = 2
# How hard the stored heat pulls on the air, F/hr per F apart: what is tried
# beside the fit's own figure. Each day the fit did not see is followed through
# with every one, and the one that misses least over those days is used.
# In still air, and what the blower adds to it while the equipment runs: moving
# air trades heat with the walls and what is in the rooms faster.
STORED_PULLS = tuple((still, more) for still in (0.05, 0.1, 0.15, 0.2, 0.3) for more in (0.0, 0.1, 0.2, 0.35))
STORED_PULL_MIN_DAYS = 7  # days followed, in the half asked about, before they outvote the fit
TOLD_SUBSTEPS = 4  # steps an hour when a day is followed through
# A day is followed whole, and again set right every so many hours. Each length
# counts alike, as its miss beside the fit's own: whole days alone ask only what
# serves a day ahead, and the pull they chose made the first three hours of a
# forecast 3 to 9% worse while nothing ran.
TOLD_STRETCHES_H = (None, 6, 2)

# What the house did each hour beyond what the fit said, by hour of the day,
# over its last weeks: people, cooking, a sunny room. It moves with the season,
# so older days fade. A fixed pattern over the whole history did nothing; one
# number for "today" from the last hours made every forecast worse, because one
# hour's leftover is mostly the sensor's noise (docs/dev/house-physics.md).
RHYTHM_HALF_LIFE_DAYS = 10.0
RHYTHM_MIN_WEIGHT = 4.0  # about five recent days at that hour
RHYTHM_CAP_F = 0.3  # F an hour; more than this is not a habit

WALL_AZIMUTHS = (0, 45, 90, 135, 180, 225, 270, 315)

TWIN_FIT_HALF_LIFE_DAYS = 365.0
TWIN_FIT_MIN_DAYS = 14
TWIN_FIT_MIN_MODE_H = 20.0
TWIN_FIT_MAX_DATES = 800
AIR_ROUNDS = 3
LIVE_MIN_AUX_H = 5.0  # strip hours before the live model uses its own figure for them

# What the older days may count for beside the house's own recent ones. Never
# nothing: they carry the seasons the recent days have not seen.
RECENT_WEIGHTS = (1.0, 0.3, 0.1, 0.03, 0.01, 0.003)
RECENT_MIN_DAYS = 1  # recent days per fold before they can outweigh the rest
RECENT_SLACK = 1.05  # the largest weight that predicts within this of the best one

TWIN_AUX_MIN_STARTS = 10
TWIN_AUX_MAX_STARTS = 500
TWIN_AUX_LOCKOUT_PCT = 0.99
# Strips that came on with this little compressor runtime behind them were
# brought in by the gap to the setpoint, not by the runtime.
TWIN_AUX_QUICK_MIN = 10.0
TWIN_AUX_MIN_GAP_STARTS = 5
# A thermostat that asks once: nearly all its strips start as its count toward
# them (``twin.StageClock``) reaches the runtime, within this many minutes, and
# no more than this share later. One that keeps asking starts them whenever the
# house falls far enough behind.
TWIN_AUX_ONCE_SLACK_MIN = 10.0
TWIN_AUX_ONCE_MAX_LATE = 0.25
# Its late starts come in the deep cold, where the compressor alone loses
# ground: it asks again below the usual outdoor temperature of those, by then
# for a smaller gap than at the first asking.
TWIN_AUX_AGAIN_GAP_F = 1.0
# The gap that triggers strips is a low percentile of the gaps that did.
TWIN_AUX_GAP_PCT = 0.1

# Strips the runtime brings in need the house this far below the setpoint.
# The default until the house's own starts say otherwise; a thermostat left to
# choose for itself (Ecobee "Auto") lands about here.
AUX_START_GAP_F = 1.5
AUX_START_GAP_RANGE_F = (0.5, 3.0)
AUX_DEFAULT_RUNTIME_MIN = 30.0

# The thermostat's own behaviour in heating, from its runs
# (``DayInputs.heat_runs``): where it starts and stops the compressor, and
# whether strips stage back down.
READING_MIN_RUNS = 20
READING_MAX_ROWS = 600  # of each kind
READING_GAP_RANGE_F = (0.3, 2.0)
READING_OFF_RANGE_F = (-0.5, 1.0)
READING_MIN_STRIP_ENDS = 8

# Frost. Between these outdoor temperatures a humid hour frosts the outdoor
# coil; the unit defrosts and the house warms more slowly. Learned as the
# difference between humid and dry compressor-only hours in the band.
FROST_LO_F = 28.0
FROST_HI_F = 38.0
FROST_RH = 75.0
# An hour counts when the compressor ran this much of it and nothing else did.
FROST_MIN_RUN_FRAC = 0.75
FROST_MIN_HOURS = 12  # of each kind, humid and dry
FROST_MAX_ROWS = 800
# A smaller difference than this (F per hour) is left out; a larger one than
# the cap is not believed.
FROST_MIN_EFFECT_F = 0.1
FROST_CAP_F = 1.0

# A day enters the fit with the section 5 valid-day thresholds.
FIT_MIN_COVERED_MIN = 1200
FIT_MIN_OUTDOOR_FRAC = 0.8

FEATURES = (
    "heat",
    "heat_x_tout",
    "cool",
    "cool_x_tout",
    "aux",
    "tout_minus_tin",
    "const",
    "roof",
    "wall",
    "roof_lag2",
    "wall_lag2",
    "all_lag8",
    "stored_minus_tin",
    # How far blown air moves the reading, F: given to the fit (``learn_air``), not found by it.
    "air_heat_fast",
    "air_heat_slow",
    "air_cool_fast",
    "air_cool_slow",
    # Stored heat again, for the share of the time the equipment ran: what the blower adds to its pull.
    "stored_blowing",
)
N_COEF = len(FEATURES)
N_SUN = 5
_I_HEAT, _I_COOL, _I_AUX, _I_CONST, _I_STORED, _I_BLOWN = 0, 2, 4, 6, 12, 17
N_HOUSE = 13  # the house's own coefficients; those of the air near the sensors follow
N_AIR = 4
N_COEF_BEFORE_STORED = 12  # sums kept by versions without stored heat
# Sums kept by an earlier version hold the first so many columns: before stored
# heat, and before the blower's part in it.
N_COEF_EARLIER = (N_COEF_BEFORE_STORED, 17)

_STEP = timedelta(minutes=STEP_MINUTES)
_ZERO_SUN = (0.0,) * N_SUN
_STORED_KEEP_STEP = math.exp(-STEP_MINUTES / 60.0 / STORED_LAG_H)
_STORED_KEEP_HOUR = math.exp(-1.0 / STORED_LAG_H)


# ── Sun geometry ──────────────────────────────────────────────────────


def sun_position(t: datetime, lat: float, lon: float) -> tuple[float, float]:
    """``(elevation, azimuth)`` in degrees at aware instant ``t``.

    NOAA's low-precision formulas: about 0.5 degree, plenty for a heat-gain
    feature. Azimuth is clockwise from north.
    """
    utc = t.utctimetuple()  # a naive t is taken as UTC
    hour = utc.tm_hour + utc.tm_min / 60.0 + utc.tm_sec / 3600.0
    g = 2 * math.pi / 365 * (utc.tm_yday - 1 + (hour - 12) / 24)
    eqt = 229.18 * (
        0.000075
        + 0.001868 * math.cos(g)
        - 0.032077 * math.sin(g)
        - 0.014615 * math.cos(2 * g)
        - 0.040849 * math.sin(2 * g)
    )
    decl = (
        0.006918
        - 0.399912 * math.cos(g)
        + 0.070257 * math.sin(g)
        - 0.006758 * math.cos(2 * g)
        + 0.000907 * math.sin(2 * g)
        - 0.002697 * math.cos(3 * g)
        + 0.00148 * math.sin(3 * g)
    )
    ha = math.radians((hour * 60 + eqt + 4 * lon) / 4 - 180)
    la = math.radians(lat)
    cz = math.sin(la) * math.sin(decl) + math.cos(la) * math.cos(decl) * math.cos(ha)
    cz = max(-1.0, min(1.0, cz))
    zen = math.acos(cz)
    elev = 90 - math.degrees(zen)
    sz = math.sin(zen)
    if sz < 1e-6:
        return elev, 180.0
    ca = (math.sin(decl) - math.sin(la) * cz) / (math.cos(la) * sz)
    az = math.degrees(math.acos(max(-1.0, min(1.0, ca))))
    if ha > 0:
        az = 360 - az
    return elev, az


def clear_sky(elev: float) -> float:
    """Relative clear-sky beam irradiance, about 1.0 with the sun overhead."""
    if elev <= 0:
        return 0.0
    air_mass = 1 / max(math.sin(math.radians(elev)), 0.05)
    return 0.7 ** (air_mass**0.678) / 0.7


def cloud_factor(cloud: float | None) -> float:
    """Kasten-Czeplak attenuation; 1.0 when cloud cover is unknown."""
    if cloud is None:
        return 1.0
    c = max(0.0, min(1.0, float(cloud)))
    return 1 - 0.75 * c**3.4


def hour_value(day: DayInputs | None, t: datetime, attr: str):
    if day is None:
        return None
    idx = int((t - day.start).total_seconds() // 3600)
    values = getattr(day, attr)
    if 0 <= idx < len(values):
        return values[idx]
    return None


def sun_series_all(
    inputs: DayInputs,
    prev_inputs: DayInputs | None,
    lat: float,
    lon: float,
    azimuths: Iterable[int] = WALL_AZIMUTHS,
    cache: dict | None = None,
    hour_before: bool = False,
) -> dict[int, list[tuple]]:
    """Sun features for every step of the day, for each wall azimuth.

    ``hours * 12 + 1`` tuples of ``(roof, wall, roof_lag2, wall_lag2,
    all_lag8)``, entry ``i`` at ``start + 5 * i`` minutes. The lag filters
    start ``SUN_LEAD_IN_H`` before local midnight, using the previous day's
    cloud cover for its hours when that day is given and clear sky before
    that. The result depends on time and weather only, so every arm of a day
    gets the same series. ``cache`` (any dict) memoizes sun positions across
    calls. ``hour_before`` starts it an hour early, for ``fit_rows``.
    """
    prev_ok = prev_inputs is not None and _follows(prev_inputs, inputs)
    start = inputs.start

    def cloud_at(t: datetime) -> float | None:
        if t >= start:
            return hour_value(inputs, t, "cloud")
        return hour_value(prev_inputs, t, "cloud") if prev_ok else None

    lead = STEPS_PER_HOUR if hour_before else 0
    n_out = lead + inputs.hours * STEPS_PER_HOUR + 1
    return sun_path(start - _STEP * lead, n_out, lat, lon, azimuths, cloud_at, cache)


def sun_path(
    start: datetime,
    n_out: int,
    lat: float,
    lon: float,
    azimuths: Iterable[int],
    cloud_at: Callable[[datetime], float | None],
    cache: dict | None = None,
) -> dict[int, list[tuple]]:
    """``sun_series_all`` for any ``n_out`` steps from ``start``, with cloud cover from ``cloud_at``."""
    azs = tuple(azimuths)
    lead = SUN_LEAD_IN_H * STEPS_PER_HOUR
    a_fast = 1 - math.exp(-STEP_MINUTES / (SUN_LAG_FAST_H * 60))
    a_slow = 1 - math.exp(-STEP_MINUTES / (SUN_LAG_SLOW_H * 60))
    lag_r = 0.0
    lag_w = dict.fromkeys(azs, 0.0)
    lag_all = dict.fromkeys(azs, 0.0)
    out: dict[int, list[tuple]] = {az: [] for az in azs}
    for i in range(-lead, n_out):
        t = start + _STEP * i
        key = int(t.timestamp()) // 60
        pos = cache.get(key) if cache is not None else None
        if pos is None:
            pos = sun_position(t, lat, lon)
            if cache is not None:
                cache[key] = pos
        elev, az_sun = pos
        beam = clear_sky(elev) * cloud_factor(cloud_at(t)) if elev > 0 else 0.0
        if elev > 0:
            roof = beam * math.sin(math.radians(elev)) + 0.1 * beam
            cos_e = math.cos(math.radians(elev))
        else:
            roof = 0.0
            cos_e = 0.0
        lag_r += a_fast * (roof - lag_r)
        for az in azs:
            wall = beam * max(0.0, cos_e * math.cos(math.radians(az_sun - az))) if elev > 0 else 0.0
            lag_w[az] += a_fast * (wall - lag_w[az])
            lag_all[az] += a_slow * (roof + wall - lag_all[az])
            if i >= 0:
                out[az].append((roof, wall, lag_r, lag_w[az], lag_all[az]))
    return out


def sun_series(
    inputs: DayInputs,
    prev_inputs: DayInputs | None,
    lat: float,
    lon: float,
    wall_az: int,
    cache: dict | None = None,
    hour_before: bool = False,
) -> list[tuple]:
    """``sun_series_all`` for one wall azimuth."""
    return sun_series_all(inputs, prev_inputs, lat, lon, (wall_az,), cache, hour_before)[wall_az]


# ── Fit rows ──────────────────────────────────────────────────────────


def fit_valid(inputs: DayInputs) -> bool:
    """Section 5 valid-day thresholds, applied before a day enters the fit."""
    if inputs.covered_min < FIT_MIN_COVERED_MIN:
        return False
    have = sum(1 for v in inputs.outdoor if v is not None)
    return have >= FIT_MIN_OUTDOOR_FRAC * inputs.hours


def _follows(prev: DayInputs, day: DayInputs) -> bool:
    return (date.fromisoformat(day.date) - date.fromisoformat(prev.date)).days == 1


def stored_at_start(day: DayInputs, prev: DayInputs | None = None) -> float | None:
    """The stored heat at the start of ``day``: as carried, else from the day before it.

    Without either it starts at the day's own mean, which is what a house that
    has been living the same way for days has stored.
    """
    if day.stored_start is not None:
        return day.stored_start
    linked = prev is not None and _follows(prev, day)
    readings = [v for v in (prev.indoor if linked else day.indoor) if v is not None]
    if not readings:
        return stored_at_start(day) if linked else day.indoor_start
    if not linked:
        return sum(readings) / len(readings)
    return follow(stored_at_start(prev), readings)


def carry_stored(days: Iterable[DayInputs]) -> None:
    """Give each day what the days before it left stored. Over a day the house forgets only most of it."""
    prev = None
    for day in sorted(days, key=lambda d: d.date):
        if day.stored_start is None:
            level = stored_at_start(day, prev)
            day.stored_start = None if level is None else round(level, 2)
        prev = day


def follow(stored: float, hourly: Iterable[float | None], share: float = 1.0) -> float:
    """The stored heat after these hours of indoor temperature, or after ``share`` of each."""
    keep = _STORED_KEEP_HOUR**share
    for v in hourly:
        if v is not None:
            stored = v + (stored - v) * keep
    return stored


def fit_rows(
    inputs: DayInputs,
    sun: list[tuple],
    next_top: float | None = None,
    prev: DayInputs | None = None,
) -> list[tuple[list[float], float]]:
    """``(x, y)`` per usable stretch of ``ROW_SPAN_H`` hours ending in this day.

    One starts each hour: ``y`` is the change in indoor temperature from its
    first top of the hour to its last, in F/hr. With the day before (``prev``)
    and a ``sun`` that starts an hour early, the stretch across midnight is
    there too. Left out, the hours after an
    evening setback counted half, and the fit came out too warm.
    """
    level = stored_at_start(inputs, prev)
    if level is None:
        return []
    hours: list[list[float] | None] = []
    tops: list[float | None] = []
    moved: list[list[float] | None] = []
    lead = len(sun) - inputs.hours * STEPS_PER_HOUR - 1
    if lead == STEPS_PER_HOUR and prev is not None and _follows(prev, inputs):
        h = prev.hours - 1
        tin = prev.indoor[h] if h < len(prev.indoor) else None
        before = level if tin is None else tin + (level - tin) / _STORED_KEEP_HOUR
        hours.append(_hour_row(prev, h, sun[:lead], before, level))
        tops.append(prev.indoor_top[h] if h < len(prev.indoor_top) else None)
        moved.append(prev.air_top[h] if h < len(prev.air_top) else None)
    for h in range(inputs.hours):
        tin = inputs.indoor[h] if h < len(inputs.indoor) else None
        before, level = level, follow(level, (tin,))
        lit = sun[max(lead, 0) + h * STEPS_PER_HOUR :][:STEPS_PER_HOUR]
        hours.append(_hour_row(inputs, h, lit, before, level))
        tops.append(inputs.indoor_top[h] if h < len(inputs.indoor_top) else None)
        moved.append(inputs.air_top[h] if h < len(inputs.air_top) else None)
    tops.append(next_top)
    moved.append(inputs.air_top[inputs.hours] if len(inputs.air_top) > inputs.hours else None)
    rows = []
    for h in range(len(hours) - ROW_SPAN_H + 1):
        t0, t1 = tops[h], tops[h + ROW_SPAN_H]
        span = hours[h : h + ROW_SPAN_H]
        if t0 is None or t1 is None or any(x is None for x in span):
            continue
        a0, a1 = moved[h], moved[h + ROW_SPAN_H]
        air = [0.0] * N_AIR if a0 is None or a1 is None else [(b - a) / ROW_SPAN_H for a, b in zip(a0, a1, strict=True)]
        mean = [sum(v) / ROW_SPAN_H for v in zip(*span, strict=True)]
        rows.append((mean[:N_HOUSE] + air + mean[N_HOUSE:], (t1 - t0) / ROW_SPAN_H))
    return rows


def _hour_row(day: DayInputs, h: int, sun: list[tuple], before: float, after: float) -> list[float] | None:
    """The house's features over one hour, or None without its temperatures or its sun."""
    tout = day.outdoor[h] if h < len(day.outdoor) else None
    tin = day.indoor[h] if h < len(day.indoor) else None
    if tout is None or tin is None or len(sun) < STEPS_PER_HOUR:
        return None
    lit = [sum(s[j] for s in sun) / len(sun) for j in range(N_SUN)]
    fh, fc, fa = (min(ran[h], 60.0) / 60.0 for ran in (day.heat_min, day.cool_min, day.aux_min))
    if h < len(day.alone_min):
        # Too cold for the compressor: heating, but none of it the compressor's.
        fh = max(fh - day.alone_min[h] / 60.0, 0.0)
    held = (before + after) / 2 - tin
    return [fh, fh * tout, fc, fc * tout, fa, tout - tin, 1.0, *lit, held, _blowing(day, h) * held]


def _blowing(day: DayInputs, h: int) -> float:
    """The share of hour ``h`` the equipment ran, and its blower with it."""
    return min((day.heat_min[h] + day.cool_min[h]) / 60.0, 1.0)


def told_day(
    beta: list[float],
    day: DayInputs,
    sun: list[tuple],
    prev: DayInputs | None = None,
    next_top: float | None = None,
    stretch: int | None = None,
    leftover: list[tuple[int, float]] | None = None,
) -> tuple[float, int] | None:
    """How far ``beta`` strays over ``day``, told when the equipment ran: ``(squared F summed, tops compared)``.

    The house starts where it was at the day's first top of the hour and is
    followed to its last, never corrected on the way. That is what a forecast
    asks of the coefficients, and what a fit of two-hour changes cannot
    promise. With ``stretch`` it is set right again every so many hours, as
    forecasts that many hours long would be. ``sun`` starts at the day's
    start. None when the day cannot be followed from its start.
    """
    stored = stored_at_start(day, prev)
    tops = [*day.indoor_top[: day.hours], *[None] * (day.hours - len(day.indoor_top)), next_top]
    air = beta[N_HOUSE : N_HOUSE + N_AIR]

    def moved(h: int) -> float:
        """How far blown air has the reading from the house at top ``h``."""
        units = day.air_top[h] if h < len(day.air_top) else None
        return sum(f * u for f, u in zip(air, units, strict=False)) if units else 0.0

    if stored is None or tops[0] is None:
        return None
    temp = tops[0] - moved(0)
    keep = _STORED_KEEP_HOUR ** (1.0 / TOLD_SUBSTEPS)
    missed, n = 0.0, 0
    real = stored  # the stored heat as the readings had it
    for h in range(day.hours):
        x = _hour_row(day, h, sun[h * STEPS_PER_HOUR :][:STEPS_PER_HOUR], 0.0, 0.0)
        if x is None:
            break
        if stretch and h and h % stretch == 0 and tops[h] is not None:
            temp, stored = tops[h] - moved(h), real
        real = follow(real, (day.indoor[h],))
        tout = day.outdoor[h]
        drive = sum(beta[i] * x[i] for i in (0, 1, 2, 3, 4, 6, 7, 8, 9, 10, 11))
        # The rates are read at the reading, as they were fitted, and the stored heat follows it.
        apart = (moved(h) + moved(h + 1)) / 2
        pull = beta[_I_STORED] + beta[_I_BLOWN] * _blowing(day, h)
        for _ in range(TOLD_SUBSTEPS):
            reading = temp + apart
            temp += (drive + beta[5] * (tout - reading) + pull * (stored - reading)) / TOLD_SUBSTEPS
            reading = temp + apart
            stored = reading + (stored - reading) * keep
        if tops[h + 1] is not None:
            miss = temp + moved(h + 1) - tops[h + 1]
            missed += miss**2
            n += 1
            if leftover is not None and tops[h] is not None:
                leftover.append(((day.start + timedelta(hours=h)).astimezone(UTC).hour, -miss))
    return (missed, n) if n else None


def leftover_day(
    beta: list[float], day: DayInputs, sun: list[tuple], prev: DayInputs | None = None, next_top: float | None = None
) -> list[tuple[int, float]]:
    """What the house did in each hour of ``day`` beyond what ``beta`` said: ``(hour of the day in UTC, F)``.

    Each hour is followed from where the house really was at its start.
    """
    found: list[tuple[int, float]] = []
    told_day(beta, day, sun, prev, next_top, stretch=1, leftover=found)
    return found


# ── Linear algebra (pure Python) ─────────────────────────────


def solve(xtx: list[list[float]], xty: list[float], ridge: float = 1e-6) -> list[float] | None:
    """``(XtX + Lambda)^-1 Xty`` by Gaussian elimination with partial pivoting.

    ``Lambda`` is diagonal: ``ridge`` times each column's own ``XtX`` diagonal
    (scale-free), or times the mean diagonal for a column that is all zero
    (cooling in a winter-only fit), whose coefficient then solves to zero.
    Returns None when there is nothing to solve.
    """
    n = len(xty)
    diag = sum(xtx[i][i] for i in range(n)) / n if n else 0.0
    if diag <= 0:
        return None
    lam = [ridge * (xtx[i][i] if xtx[i][i] > 0 else diag) for i in range(n)]
    a = [[xtx[i][j] + (lam[i] if i == j else 0.0) for j in range(n)] + [xty[i]] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[piv][col]) < 1e-15:
            return None
        a[col], a[piv] = a[piv], a[col]
        p = a[col][col]
        for r in range(col + 1, n):
            f = a[r][col] / p
            if f:
                row_r, row_c = a[r], a[col]
                for c in range(col, n + 1):
                    row_r[c] -= f * row_c[c]
    beta = [0.0] * n
    for r in range(n - 1, -1, -1):
        s = a[r][n] - sum(a[r][c] * beta[c] for c in range(r + 1, n))
        beta[r] = s / a[r][r]
    return beta


class Sums:
    """Weighted least-squares sufficient statistics."""

    __slots__ = ("n", "xtx", "xty", "yty")

    def __init__(self) -> None:
        self.xtx = [[0.0] * N_COEF for _ in range(N_COEF)]
        self.xty = [0.0] * N_COEF
        self.yty = 0.0
        self.n = 0.0

    def add(self, x: list[float], y: float, w: float = 1.0) -> None:
        for i in range(N_COEF):
            wxi = w * x[i]
            if wxi == 0.0:
                continue
            row = self.xtx[i]
            for j in range(i, N_COEF):
                row[j] += wxi * x[j]
            self.xty[i] += wxi * y
        self.yty += w * y * y
        self.n += w

    def scale(self, f: float) -> None:
        for row in self.xtx:
            for j in range(N_COEF):
                row[j] *= f
        self.xty = [v * f for v in self.xty]
        self.yty *= f
        self.n *= f

    def full(self) -> list[list[float]]:
        """Symmetric matrix from the stored upper triangle."""
        m = [row[:] for row in self.xtx]
        for i in range(N_COEF):
            for j in range(i):
                m[i][j] = m[j][i]
        return m

    def plus(self, other: Sums) -> Sums:
        out = Sums()
        for i in range(N_COEF):
            for j in range(i, N_COEF):
                out.xtx[i][j] = self.xtx[i][j] + other.xtx[i][j]
        out.xty = [a + b for a, b in zip(self.xty, other.xty, strict=True)]
        out.yty = self.yty + other.yty
        out.n = self.n + other.n
        return out

    def blend(self, recent: Sums, weight: float) -> Sums:
        """These days at ``weight``, with ``recent`` (days among them) still counted in full."""
        rest, own = self.plus(Sums()), recent.plus(Sums())
        rest.scale(weight)
        own.scale(1.0 - weight)
        return rest.plus(own)

    def solve(self, air: list[float] | None = None, stored: tuple[float, float] | None = None) -> list[float] | None:
        """The coefficients that fit best, with those of the moved air given (``air``, zero when None).

        ``stored`` gives the pull of the stored heat as well, in still air and
        what the blower adds, and the rest is fitted around it. Fitted, it is
        one pull for both.
        """
        if self.n <= N_COEF:
            return None
        air = air or [0.0] * N_AIR
        full = self.full()
        left = [y - sum(f * row[N_HOUSE + j] for j, f in enumerate(air)) for y, row in zip(self.xty, full, strict=True)]
        i = _I_STORED
        if stored is not None:
            still, more = stored
            left = [y - still * row[i] - more * row[_I_BLOWN] for y, row in zip(left, full, strict=True)]
            beta = solve([row[:i] for row in full[:i]], left[:i])
            return None if beta is None else [*beta, still, *air, more]
        beta = solve([row[:N_HOUSE] for row in full[:N_HOUSE]], left[:N_HOUSE])
        if beta is not None and beta[i] < 0:
            # Stored heat cannot push the air away from itself. Little data can say so; fit it without.
            beta = solve([row[:i] for row in full[:i]], left[:i])
            beta = None if beta is None else [*beta, 0.0]
        return None if beta is None else [*beta, *air, 0.0]

    def rss(self, beta: list[float]) -> float:
        m = self.full()
        quad = sum(beta[i] * m[i][j] * beta[j] for i in range(N_COEF) for j in range(N_COEF))
        return self.yty - 2 * sum(b * v for b, v in zip(beta, self.xty, strict=True)) + quad

    def mode_hours(self, index: int) -> float:
        """Runtime hours of a mode: its fraction column times the intercept."""
        return self.xtx[index][_I_CONST]

    def to_dict(self) -> dict:
        return {
            "xtx": [self.xtx[i][j] for i in range(N_COEF) for j in range(i, N_COEF)],
            "xty": list(self.xty),
            "yty": self.yty,
            "n": self.n,
        }

    @classmethod
    def from_dict(cls, data: dict) -> Sums:
        out = cls()
        flat, xty = list(data.get("xtx", [])), list(data.get("xty", []))
        # Sums from an earlier version keep every column they had. The ones they
        # lack stay empty, which fits those to nothing until new days fill them.
        n = len(xty) if len(xty) in N_COEF_EARLIER else N_COEF
        if len(flat) == n * (n + 1) // 2:
            k = 0
            for i in range(n):
                for j in range(i, n):
                    out.xtx[i][j] = float(flat[k])
                    k += 1
        if len(xty) == n:
            out.xty = [float(v) for v in xty] + [0.0] * (N_COEF - n)
        out.yty = float(data.get("yty", 0.0))
        out.n = float(data.get("n", 0.0))
        return out


# ── The model the simulator runs ──────────────────────────────────────


class _HousePhysics:
    """What the house does, from the fitted coefficients. No thermostat, no power.

    Two things move within a run: the sun, read from a series, and the stored
    heat, which follows the simulated air. ``begin_run`` gives a run its own
    copy, so runs never share them.
    """

    beta: list[float]
    wall_az: int
    _series: list[tuple] | None = None
    _series_start: datetime | None = None
    _sun: tuple = _ZERO_SUN
    _stored: float | None = None
    # What the house lately does beyond the fit at each hour of the day (UTC), F/hr, and the hour's own.
    rhythm: list[float] | None = None
    _habit: float = 0.0

    def with_sun(self, series: list[tuple] | None, start: datetime, stored: float | None = None):
        """A copy that reads its sun features from ``series`` and starts with ``stored`` heat (one scenario)."""
        house = copy.copy(self)
        house._series = series
        house._series_start = start
        house._sun = series[0] if series else _ZERO_SUN
        house._stored = stored
        return house

    def begin_run(self, start: datetime, indoor: float, forecast: list[ForecastPoint]):
        """The copy a simulation runs on, from ``start`` with the house at ``indoor``."""
        house = copy.copy(self)
        if house._stored is None:
            house._stored = indoor
        return house

    def begin_step(self, time: datetime) -> None:
        self._habit = self.rhythm[time.astimezone(UTC).hour] if self.rhythm else 0.0
        if not self._series or self._series_start is None:
            self._sun = _ZERO_SUN
            return
        idx = round((time - self._series_start).total_seconds() / (STEP_MINUTES * 60))
        idx = max(0, min(len(self._series) - 1, idx))
        self._sun = self._series[idx]

    def end_step(self, indoor: float) -> None:
        """The air has moved to ``indoor``; the stored heat follows."""
        if self._stored is not None:
            self._stored = indoor + (self._stored - indoor) * _STORED_KEEP_STEP

    @property
    def stored(self) -> float | None:
        return self._stored

    def _forcing(self, outdoor_temp: float) -> tuple[float, float]:
        """What the compressor alone adds, heating and cooling, F/hr."""
        b = self.beta
        return b[0] + b[1] * outdoor_temp, b[2] + b[3] * outdoor_temp

    def passive_drift(self, outdoor_temp: float, indoor_temp: float | None = None, solar_condition=None) -> float:
        b = self.beta
        tin = outdoor_temp if indoor_temp is None else indoor_temp
        sun = self._sun
        return (
            b[5] * (outdoor_temp - tin)
            + b[6]
            + b[7] * sun[0]
            + b[8] * sun[1]
            + b[9] * sun[2]
            + b[10] * sun[3]
            + b[11] * sun[4]
            + (0.0 if self._stored is None else b[12] * (self._stored - tin))
            + self._habit
        )

    def _blown(self, outdoor_temp: float, indoor_temp: float | None) -> float:
        """What the blower adds to the stored heat's pull while the equipment runs, F/hr."""
        if self._stored is None:
            return 0.0
        return self.beta[_I_BLOWN] * (self._stored - (outdoor_temp if indoor_temp is None else indoor_temp))

    def heating_delta(self, outdoor_temp: float, indoor_temp: float | None = None) -> float:
        return (
            self._forcing(outdoor_temp)[0]
            + self.passive_drift(outdoor_temp, indoor_temp)
            + self._blown(outdoor_temp, indoor_temp)
        )

    def cooling_delta(self, outdoor_temp: float, indoor_temp: float | None = None) -> float:
        return (
            self._forcing(outdoor_temp)[1]
            + self.passive_drift(outdoor_temp, indoor_temp)
            + self._blown(outdoor_temp, indoor_temp)
        )

    def aux_heating_delta(self, outdoor_temp: float, indoor_temp: float | None = None) -> float:
        return self.heating_delta(outdoor_temp, indoor_temp) + self._strips()

    def aux_only_delta(self, outdoor_temp: float, indoor_temp: float | None = None) -> float:
        """Strips with the compressor locked out."""
        return self.passive_drift(outdoor_temp, indoor_temp) + self._blown(outdoor_temp, indoor_temp) + self._strips()

    def _strips(self) -> float:
        return self.beta[4]

    def coefficients(self) -> dict[str, float]:
        return {name: round(v, 5) for name, v in zip(FEATURES, self.beta, strict=True)}


class TwinHouseModel(_HousePhysics):
    """The fitted house in the shape ``ThermalSimulator`` reads, for the twin's days.

    Provides the rates, the differentials, ``heat_balance_point``,
    ``hvac_power_watts``, and the hooks of TWIN_STATS_SPEC 3.6.
    """

    def __init__(
        self,
        beta: list[float],
        wall_az: int,
        *,
        heat_differential: float = 1.0,
        cool_differential: float = 1.0,
        heat_balance_point: float | None = 25.0,
        aux_rule: dict | None = None,
        rated_power_watts: float = 3500.0,
        aux_power_watts: float = 10000.0,
        frost: dict | None = None,
        reading: dict | None = None,
        air: dict | None = None,
    ) -> None:
        self.air = air
        self.frost = frost
        self.reading = reading
        self.beta = [*beta, *[0.0] * (N_COEF - len(beta))]
        self.wall_az = wall_az
        self.heat_differential = heat_differential
        self.cool_differential = cool_differential
        self.heat_balance_point = heat_balance_point
        self.aux_rule = aux_rule
        self.rated_power_watts = rated_power_watts
        self.aux_power_watts = aux_power_watts

    def hvac_power_watts(self, mode: str, outdoor_temp: float, aux_active: bool = False) -> float:
        return self.rated_power_watts + (self.aux_power_watts if aux_active else 0.0)


class HouseModel(_HousePhysics, PerformanceModel):
    """The fitted house as the forecast and the plan use it, from this moment on.

    The rates are the fit's. Everything else a ``PerformanceModel`` answers
    (power draw, differentials, setpoints) comes from ``base``, and so does
    what the compressor or the strips deliver in a mode this house has not yet
    run enough to fit.
    """

    def __init__(
        self,
        beta: list[float],
        wall_az: int,
        base: PerformanceModel,
        *,
        now: datetime,
        stored: float,
        location: tuple[float, float],
        cloud_before: Callable[[datetime], float | None] = lambda _t: None,
        fitted: frozenset[str] = frozenset({"heat", "cool", "aux"}),
        cache: dict | None = None,
        air: dict | None = None,
        rhythm: list[float] | None = None,
    ) -> None:
        self.__dict__.update(base.__dict__)
        self._base = base
        self.beta = [*beta, *[0.0] * (N_COEF - len(beta))]
        self.wall_az = wall_az
        self._fitted = fitted
        self._now = now
        self._stored_now = stored
        self.air = air
        self.rhythm = rhythm
        self._location = location
        self._cloud_before = cloud_before
        self._positions = cache if cache is not None else {}
        self._paths: dict = {}
        # Asked about a day in general, outside any run: the sun of the last
        # one, and stored heat at rest with the air.
        day = self._sun_from(on_step(now) - timedelta(days=1), STEPS_PER_HOUR * 24, cloud_before)
        self._sun = tuple(sum(s[j] for s in day) / len(day) for j in range(N_SUN))
        self.resist_balance_point = self.free_running_outdoor(stored)

    def _sun_from(self, start: datetime, steps: int, cloud_at: Callable) -> list[tuple]:
        # On the clock's own five minutes, so sun positions are shared between cycles.
        return sun_path(start, steps, *self._location, (self.wall_az,), cloud_at, self._positions)[self.wall_az]

    def begin_run(self, start: datetime, indoor: float, forecast: list[ForecastPoint]):
        lit_from = on_step(start.astimezone(UTC))
        # A plan tries many schedules on one forecast: its sun is worked out once.
        key = (start, forecast[0].time, forecast[-1].time, len(forecast), tuple(p.cloud_cover for p in forecast))
        series = self._paths.get(key)
        if series is None:
            clouds = {int(p.time.timestamp()) // 3600: p.cloud_cover for p in forecast}
            now = self._now

            def cloud_at(t: datetime) -> float | None:
                ahead = clouds.get(int(t.timestamp()) // 3600) if t >= now else None
                return ahead if ahead is not None else self._cloud_before(t)

            steps = int((forecast[-1].time - lit_from).total_seconds() // (STEP_MINUTES * 60)) + STEPS_PER_HOUR + 1
            series = self._paths[key] = self._sun_from(lit_from, max(steps, 1), cloud_at)
        return self.with_sun(series, lit_from, self._stored_now)

    def _forcing(self, outdoor_temp: float) -> tuple[float, float]:
        heat, cool = super()._forcing(outdoor_temp)
        if "heat" not in self._fitted:
            heat = max(self._base.gross_hvac_rate("heat", outdoor_temp), 0.0)
        if "cool" not in self._fitted:
            cool = min(self._base.gross_hvac_rate("cool", outdoor_temp), 0.0)
        # Past the weather it was fitted in, a line can cross zero.
        return max(heat, 0.0), min(cool, 0.0)

    def _strips(self) -> float:
        if "aux" in self._fitted:
            return self.beta[4]
        base, usual = self._base, 32.0
        return max(base.gross_hvac_rate("aux_heat", usual) - base.gross_hvac_rate("heat", usual), 0.0)

    def passive_drift(self, outdoor_temp: float, indoor_temp: float | None = None, solar_condition=None) -> float:
        # A PerformanceModel asked without an indoor temperature answers for the house as it usually is.
        return super().passive_drift(outdoor_temp, self._stored_now if indoor_temp is None else indoor_temp)

    def gross_hvac_rate(self, mode: str, outdoor_temp: float, solar_condition: str | None = None) -> float:
        heat, cool = self._forcing(outdoor_temp)
        return {"heat": heat, "cool": cool, "aux_heat": heat + self._strips()}.get(mode, 0.0)

    def free_running_outdoor(self, indoor_temp: float) -> float | None:
        b = self.beta
        held_up = b[6] + sum(b[7 + j] * self._sun[j] for j in range(N_SUN))
        return indoor_temp - held_up / b[5]


def on_step(when: datetime) -> datetime:
    """The clock's last whole five minutes."""
    return when - timedelta(minutes=when.minute % STEP_MINUTES, seconds=when.second, microseconds=when.microsecond)


def physical(beta: list[float], usual: dict[str, float]) -> bool:
    """Whether a fit can be trusted with a forecast: heat leaks out, heating heats and cooling cools.

    ``usual`` is the mean outdoor temperature each fitted mode ran at.
    Weather the house has not run in says nothing about the fit.
    """
    checks = [beta[5] >= MIN_DRIFT_SLOPE]
    if "heat" in usual:
        checks.append(beta[0] + beta[1] * usual["heat"] > 0)
    if "cool" in usual:
        checks.append(beta[2] + beta[3] * usual["cool"] < 0)
    if "aux" in usual:
        checks.append(beta[4] > 0)
    return all(checks)


# ── Running fit ───────────────────────────────────────────────────────


def fold_of(day: str) -> int:
    return date.fromisoformat(day).toordinal() % 2


def learn_aux_rule(starts: list[list]) -> dict | None:
    """``{"runtime_min": R, "lockout_f": L}`` (and maybe ``"gap_f": G``) from real aux starts.

    ``starts`` rows are ``[comp_before_min, mean_outdoor, gap_f, staged_min]``;
    older rows have no gap or no count. With counts enough, ``"once"`` says
    whether the thermostat decides as its count reaches ``R`` and not again
    until the count starts over. A thermostat brings strips in two ways. After the
    compressor has run a while without getting there: ``R`` is the median
    compressor runtime before aux came on. Or at once, when the room is far
    below the setpoint: ``G`` is the smallest gap that did it, taken from the
    starts with next to no compressor runtime before them, and present only
    when there are enough of those. ``L`` is the 99th percentile outdoor
    temperature at aux start.
    """
    runs = [float(s[0]) for s in starts if s[0] is not None]
    outs = sorted(float(s[1]) for s in starts if s[1] is not None)
    if len(runs) < TWIN_AUX_MIN_STARTS or len(outs) < TWIN_AUX_MIN_STARTS:
        return None
    lockout = outs[int(TWIN_AUX_LOCKOUT_PCT * (len(outs) - 1))]
    quick = sorted(
        float(s[2])
        for s in starts
        if len(s) >= 3 and s[2] is not None and s[0] is not None and float(s[0]) <= TWIN_AUX_QUICK_MIN and s[2] > 0
    )
    slow = [r for r in runs if r > TWIN_AUX_QUICK_MIN]
    rule = {
        # Quick starts are the gap's doing, not the runtime's, so they stay out of the median when they can.
        "runtime_min": float(statistics.median(slow if len(slow) >= TWIN_AUX_MIN_GAP_STARTS else runs)),
        "lockout_f": round(lockout, 2),
    }
    if len(quick) >= TWIN_AUX_MIN_GAP_STARTS:
        rule["gap_f"] = round(quick[int(TWIN_AUX_GAP_PCT * (len(quick) - 1))], 2)
    rule["start_gap_f"] = _start_gap(starts)
    counted = [float(s[3]) for s in starts if len(s) >= 4 and s[3] is not None and float(s[3]) > TWIN_AUX_QUICK_MIN]
    if len(counted) >= TWIN_AUX_MIN_STARTS:
        # From what restarts the count, not only from the compressor's start: a raised setpoint does too.
        rule["runtime_min"] = float(statistics.median(counted))
        after = rule["runtime_min"] + TWIN_AUX_ONCE_SLACK_MIN
        late = [float(s[1]) for s in starts if len(s) >= 4 and s[3] is not None and s[1] is not None and s[3] > after]
        rule["once"] = sum(1 for c in counted if c > after) <= TWIN_AUX_ONCE_MAX_LATE * len(counted)
        if rule["once"] and len(late) >= TWIN_AUX_MIN_GAP_STARTS:
            rule["again_f"] = round(statistics.median(late), 1)
            rule["again_gap_f"] = min(TWIN_AUX_AGAIN_GAP_F, rule["start_gap_f"])
    return rule


def _start_gap(starts: list[list]) -> float:
    """How far below the setpoint the house was when the runtime brought strips in.

    A low percentile of the gaps at the starts that had compressor runtime
    behind them, when enough of them recorded one; else the default.
    """
    gaps = sorted(
        float(s[2])
        for s in starts
        if len(s) >= 3 and s[2] is not None and s[0] is not None and float(s[0]) > TWIN_AUX_QUICK_MIN and s[2] > 0
    )
    if len(gaps) < TWIN_AUX_MIN_STARTS:
        return AUX_START_GAP_F
    lo, hi = AUX_START_GAP_RANGE_F
    return round(max(lo, min(hi, gaps[int(TWIN_AUX_GAP_PCT * (len(gaps) - 1))])), 2)


def thermostat_rule(learned: dict | None, settings: dict | None) -> dict | None:
    """The strip rule with the thermostat's own thresholds over what was learned.

    ``settings`` holds what the owner read off the thermostat, any of:
    ``aux_max_outdoor_f`` (no strips above it), ``comp_min_outdoor_f`` (no
    compressor below it) and ``outdoor_night_offset_f`` (how far below the
    outdoor sensor the thermostat's weather reads after dark). A threshold
    that is set replaces the learned one, so a thermostat that was reset or
    changed is right from that day, not after a winter of relearning.
    """
    settings = settings or {}
    aux_max = settings.get("aux_max_outdoor_f")
    comp_min = settings.get("comp_min_outdoor_f")
    offset = settings.get("outdoor_night_offset_f")
    if aux_max is None and comp_min is None:
        return learned
    rule = dict(learned or {})
    if aux_max is not None:
        rule["lockout_f"] = float(aux_max)
        rule.setdefault("runtime_min", AUX_DEFAULT_RUNTIME_MIN)
        rule.setdefault("start_gap_f", AUX_START_GAP_F)
    if comp_min is not None:
        rule["comp_min_f"] = float(comp_min)
    if offset:
        rule["night_offset_f"] = float(offset)
    return rule


def _median(values: list[float]) -> float:
    values = sorted(values)
    return values[len(values) // 2]


def _usual_start(rows: list[list] | None) -> tuple[float, int] | None:
    """How far short of the setpoint the compressor usually starts, F, and from how many starts."""
    gaps = [float(r[0]) for r in rows or [] if r and r[0] is not None and 0.0 < float(r[0]) < 3.0]
    if len(gaps) < READING_MIN_RUNS:
        return None
    lo, hi = READING_GAP_RANGE_F
    return round(min(max(_median(gaps), lo), hi), 2), len(gaps)


def learn_reading(events: dict[str, list[list]] | None) -> dict | None:
    """How this thermostat runs its equipment, from ``RunTracker`` events, or None.

    Each part is learned when there is enough of its own evidence and left
    out otherwise, so the simulator keeps its default for that part:

    * ``on_f``, ``off_f`` (with ``runs``): the compressor starts at the usual
      gap below the setpoint and stops at the usual point. The stop is read off the last sample of a run, moved on by half
      of what the reading was gaining per sample.
    * ``cool_on_f``, ``cool_off_f``: where it starts cooling, above that
      setpoint, and stops, below it. The stop is the mean and not the usual
      one: some cooling runs end at the setpoint and some, drying the house,
      1.5°F past it, and a forecast does best in between.
    * ``release_f``: set when its strips usually go off ahead of the
      compressor, to the gap they go off at. Absent, strips stay until the
      call for heat ends.
    """
    events = events or {}
    out: dict = {}
    heat = _usual_start(events.get("starts"))
    if heat is not None:
        out["on_f"], out["runs"] = heat
        stops = [
            -float(r[0]) + 0.5 * max(float(r[1]), 0.0)
            for r in events.get("stops") or []
            if len(r) > 1 and r[0] is not None and r[1] is not None and -1.0 < float(r[0]) < 1.5
        ]
        lo, hi = READING_OFF_RANGE_F
        out["off_f"] = round(min(max(_median(stops), lo), hi), 1) if len(stops) >= READING_MIN_RUNS else 0.0
        # It cannot stop below where it starts.
        out["off_f"] = max(out["off_f"], round(0.2 - out["on_f"], 2))
    cool = _usual_start(events.get("cool_starts"))
    if cool is not None:
        out["cool_on_f"] = cool[0]
        stops = [
            0.5 * max(float(r[1]), 0.0) - float(r[0])
            for r in events.get("cool_stops") or []
            if len(r) > 1 and r[0] is not None and r[1] is not None and -2.5 < float(r[0]) < 1.5
        ]
        if len(stops) >= READING_MIN_RUNS:
            lo, hi = READING_OFF_RANGE_F
            off = round(min(max(sum(stops) / len(stops), lo), hi), 1)
            out["cool_off_f"] = max(off, round(0.2 - cool[0], 2))
    ends = [r for r in events.get("strips") or [] if len(r) > 1 and r[0] is not None]
    staged = [max(float(r[0]), 0.0) for r in ends if r[1]]
    if len(ends) >= READING_MIN_STRIP_ENDS and len(staged) * 2 > len(ends):
        out["release_f"] = round(_median(staged), 2)
    return out or None


def frost_rows(inputs: DayInputs, next_top: float | None = None) -> list[list]:
    """``[date, outdoor, indoor, rise, humidity]`` for the day's compressor-only hours in the frost band.

    ``rise`` is the indoor change over the hour (F), as in ``fit_rows``.
    """
    humidity = inputs.humidity
    if not humidity:
        return []
    tops = list(inputs.indoor_top) if inputs.indoor_top else [None] * inputs.hours
    tops = tops[: inputs.hours] + [None] * max(0, inputs.hours - len(tops))
    tops.append(next_top)
    rows = []
    for h in range(inputs.hours):
        t0, t1 = tops[h], tops[h + 1]
        tout = inputs.outdoor[h] if h < len(inputs.outdoor) else None
        tin = inputs.indoor[h] if h < len(inputs.indoor) else None
        rh = humidity[h] if h < len(humidity) else None
        if t0 is None or t1 is None or tout is None or tin is None or rh is None:
            continue
        if not (FROST_LO_F <= tout < FROST_HI_F):
            continue
        if inputs.heat_min[h] < FROST_MIN_RUN_FRAC * 60.0 or inputs.aux_min[h] > 0 or inputs.cool_min[h] > 0:
            continue
        rows.append([inputs.date, round(tout, 2), round(tin, 2), round(t1 - t0, 3), round(rh, 1)])
    return rows


def learn_frost(rows: list[list]) -> dict | None:
    """``{"lo", "hi", "rh", "wet_f", "dry_f", "hours"}`` from ``frost_rows``, or None.

    Regresses the hourly rise on outdoor, indoor and whether the hour was
    humid. The humid coefficient is the frost effect. It is split so the band
    as a whole keeps the rate the main fit gave it: humid hours get the
    effect less its share, dry hours give that share back.
    """
    wet = [r for r in rows if r[4] >= FROST_RH]
    dry = [r for r in rows if r[4] < FROST_RH]
    if len(wet) < FROST_MIN_HOURS or len(dry) < FROST_MIN_HOURS:
        return None
    xtx = [[0.0] * 4 for _ in range(4)]
    xty = [0.0] * 4
    for _day, tout, tin, rise, rh in rows:
        x = [1.0, tout, tin, 1.0 if rh >= FROST_RH else 0.0]
        for i in range(4):
            xty[i] += x[i] * rise
            for j in range(4):
                xtx[i][j] += x[i] * x[j]
    beta = solve(xtx, xty)
    if beta is None:
        return None
    effect = max(-FROST_CAP_F, beta[3])
    if effect > -FROST_MIN_EFFECT_F:
        return None
    share = len(wet) / len(rows)
    return {
        "lo": FROST_LO_F,
        "hi": FROST_HI_F,
        "rh": FROST_RH,
        "wet_f": round(effect * (1 - share), 3),
        "dry_f": round(-effect * share, 3),
        "hours": [len(wet), len(dry)],
    }


class TwinFit:
    """Running two-fold fit of the twin house model, plus aux starts."""

    def __init__(self, lat: float, lon: float) -> None:
        self.lat = float(lat)
        self.lon = float(lon)
        self.sums: list[dict[int, Sums]] = [{az: Sums() for az in WALL_AZIMUTHS} for _ in range(2)]
        self.days = [0.0, 0.0]  # decayed count of valid days per fold
        self.dates: list[str] = []
        self.last_date: str | None = None
        self.aux_starts: list[list] = []
        # Compressor-only hours in the frost band (``frost_rows``), and the days they came from.
        self.frost_hours: list[list] = []
        self.frost_dates: list[str] = []
        # The thermostat's heating runs by kind (``HeatRunTracker``), each row led by its date.
        self.heat_runs: dict[str, list[list]] = {}
        self.run_dates: list[str] = []
        self._cache: dict = {}
        self._wall_az: int | None = None
        # The house's own recent days (``use_recent``), and what was worked
        # out from them: (wall azimuth, sums by fold, weight of the rest).
        self._recent_days: list[DayInputs] = []
        self._recent: tuple[int, list[Sums], float] | None = None
        self._recent_rows: dict[tuple, list] = {}
        self._air: dict[bool, tuple[dict | None, list[float]]] = {}
        # Set when the sums were kept by a version without stored heat. Days
        # added since know it, and an export imported again replaces them (``relearn``).
        self.before_stored_heat = False
        # Their replacement while it holds too little to take over, and the
        # days it still lacked when it did (``relearn``).
        self._renewing: TwinFit | None = None
        self.owed: set[str] = set()
        # How each pull of the stored heat did over whole days (``stored_pull``):
        # by the half the day is in and the length followed (``TOLD_STRETCHES_H``),
        # squared F for the fit's own figure and then each of ``STORED_PULLS``;
        # the days followed; and which they were.
        self.pull_missed: list[list[list[float]]] = [
            [[0.0] * (len(STORED_PULLS) + 1) for _ in TOLD_STRETCHES_H] for _ in range(2)
        ]
        self.pull_days = [0, 0]
        self.pull_dates: list[str] = []
        # The leftover of each followed day by hour of the day in UTC (``daily_rhythm``):
        # its sum and the days behind it, older days faded, and the newest day in them.
        self.rhythm: list[list[float]] = [[0.0, 0.0] for _ in range(24)]
        self.rhythm_date: str | None = None
        self._pinned: dict[tuple, list[float] | None] = {}

    # -- accumulation ------------------------------------------------------

    def _decay(self) -> float:
        return 0.5 ** (1.0 / TWIN_FIT_HALF_LIFE_DAYS)

    def add_day(
        self,
        inputs: DayInputs,
        prev_inputs: DayInputs | None = None,
        next_top: float | None = None,
        follow_through: bool = True,
    ) -> bool:
        """Fold one finished day into the statistics. False if skipped.

        Days may arrive in any order: a day newer than any seen decays the
        stored sums by its age difference; an older one is added at its own
        decayed weight. A date already added is ignored.

        The day is first followed through with the other half's fit
        (``note_pull``). ``follow_through`` False leaves that to the caller,
        who has more days coming for that fit to learn from.
        """
        self.note_frost(inputs, next_top)
        self.note_runs(inputs)
        if follow_through:
            self.note_pull(inputs, prev_inputs, next_top)
        if inputs.date in self.dates:
            return False
        self._note_date(inputs.date)
        self.owed.discard(inputs.date)
        self.aux_starts = (self.aux_starts + self._starts_of(inputs))[-TWIN_AUX_MAX_STARTS:]
        if not fit_valid(inputs):
            return False

        d = date.fromisoformat(inputs.date)
        weight = 1.0
        if self.last_date is None or d > date.fromisoformat(self.last_date):
            if self.last_date is not None:
                f = self._decay() ** (d - date.fromisoformat(self.last_date)).days
                for fold in self.sums:
                    for s in fold.values():
                        s.scale(f)
                self.days = [n * f for n in self.days]
            self.last_date = inputs.date
        else:
            weight = self._decay() ** (date.fromisoformat(self.last_date) - d).days

        series = sun_series_all(inputs, prev_inputs, self.lat, self.lon, WALL_AZIMUTHS, self._cache, hour_before=True)
        fold = fold_of(inputs.date)
        added = False
        for az, sun in series.items():
            rows = fit_rows(inputs, sun, next_top, prev_inputs)
            for x, y in rows:
                self.sums[fold][az].add(x, y, weight)
            added = added or bool(rows)
        if added:
            self.days[fold] += weight
        self._wall_az = None
        self._recent = None
        self._air = {}
        self._pinned = {}
        if len(self._cache) > 50000:
            self._cache.clear()
        return added

    def note_pull(self, inputs: DayInputs, prev: DayInputs | None = None, next_top: float | None = None) -> bool:
        """Follow ``inputs`` through with each pull of the stored heat, on the half of the days it is not in.

        False when it was followed before, or cannot be yet. The half that
        fits never saw the day, so what is counted is how each pull forecasts.
        """
        fold = fold_of(inputs.date)
        if inputs.date in self.pull_dates or not fit_valid(inputs) or not self.fold_ready(1 - fold):
            return False
        if prev is not None and not _follows(prev, inputs):
            prev = None
        recent = inputs.source != "import"
        sun = sun_series(inputs, prev, self.lat, self.lon, self.wall_az, self._cache)
        found = []
        for pull in (None, *STORED_PULLS):
            beta = self._solve(1 - fold, recent, self._air_of(not recent)[1], pull=pull)
            runs = [None if beta is None else told_day(beta, inputs, sun, prev, next_top, n) for n in TOLD_STRETCHES_H]
            if any(missed is None for missed in runs):
                return False
            found.append([missed[0] / missed[1] for missed in runs])
        before = self.stored_pull()
        self.pull_missed[fold] = [
            [a + b for a, b in zip(kept, by_pull, strict=True)]
            for kept, by_pull in zip(self.pull_missed[fold], zip(*found, strict=True), strict=True)
        ]
        self.pull_days[fold] += 1
        self.pull_dates = sorted([*self.pull_dates, inputs.date])[-TWIN_FIT_MAX_DATES:]
        if self.stored_pull() != before:
            self._air = {}  # learned beside the fit, which has just changed
        beta = self._solve(1 - fold, recent, self._air_of(not recent)[1])
        if beta is not None:
            self._note_rhythm(inputs.date, leftover_day(beta, inputs, sun, prev, next_top))
        return True

    def _note_rhythm(self, day: str, leftover: list[tuple[int, float]]) -> None:
        """Add one day's leftover by hour. Days may come in any order: an older one counts as faded as it is."""
        keep = 0.5 ** (1.0 / RHYTHM_HALF_LIFE_DAYS)
        d, weight = date.fromisoformat(day), 1.0
        if self.rhythm_date is None or d > date.fromisoformat(self.rhythm_date):
            if self.rhythm_date is not None:
                fade = keep ** (d - date.fromisoformat(self.rhythm_date)).days
                self.rhythm = [[total * fade, n * fade] for total, n in self.rhythm]
            self.rhythm_date = day
        else:
            weight = keep ** (date.fromisoformat(self.rhythm_date) - d).days
        for hour, off in leftover:
            self.rhythm[hour][0] += weight * off
            self.rhythm[hour][1] += weight

    def daily_rhythm(self, today: date | None = None) -> list[float] | None:
        """What the house lately does beyond the fit at each hour of the day (UTC), F/hr, or None with too few days.

        Each hour is the mean of itself and its neighbours over the recent
        days, faded to ``today``: a house not followed for weeks has no habit left.
        """
        if self.rhythm_date is None:
            return None
        age = max((today - date.fromisoformat(self.rhythm_date)).days, 0) if today is not None else 0
        fade = 0.5 ** (age / RHYTHM_HALF_LIFE_DAYS)
        out = []
        for hour in range(24):
            near = [self.rhythm[(hour + k) % 24] for k in (-1, 0, 1)]
            days = sum(n for _, n in near)
            if self.rhythm[hour][1] * fade < RHYTHM_MIN_WEIGHT:
                out.append(0.0)
            else:
                out.append(max(-RHYTHM_CAP_F, min(RHYTHM_CAP_F, sum(total for total, _ in near) / days)))
        return out if any(out) else None

    def note_pulls(self, days: Iterable[DayInputs]) -> int:
        """``note_pull`` for days in date order, each linked to its neighbours. Returns how many were followed."""
        ordered = sorted(days, key=lambda x: x.date)
        n = 0
        for i, d in enumerate(ordered):
            if d.date in self.pull_dates:
                continue
            prev = ordered[i - 1] if i > 0 else None
            nxt = ordered[i + 1] if i + 1 < len(ordered) else None
            next_top = nxt.indoor_top[0] if nxt is not None and _follows(d, nxt) and nxt.indoor_top else None
            n += self.note_pull(d, prev, next_top)
        return n

    def stored_pull(self, fold: int | None = None) -> tuple[float, float] | None:
        """The pull of the stored heat that followed whole days best, or None for the fit's own figure.

        For one half of the days (``fold``) it is judged on that half's days,
        which the other half's fit followed: a day graded with it had no say.
        """
        folds = (0, 1) if fold is None else (fold,)
        if sum(self.pull_days[f] for f in folds) < STORED_PULL_MIN_DAYS * len(folds):
            return None
        missed = [0.0] * (len(STORED_PULLS) + 1)
        for n in range(len(TOLD_STRETCHES_H)):
            by_pull = [sum(self.pull_missed[f][n][i] for f in folds) for i in range(len(missed))]
            # Beside the fit's own miss at this length, so a short forecast counts as much as a long one.
            missed = [a + b / max(by_pull[0], 1e-9) for a, b in zip(missed, by_pull, strict=True)]
        best = min(range(len(missed)), key=missed.__getitem__)
        return STORED_PULLS[best - 1] if best else None

    def note_frost(self, inputs: DayInputs, next_top: float | None = None) -> bool:
        """Keep the day's frost-band hours. Separate from the fit, so a day
        the fit already holds can still give them (an export imported again
        after humidity was added). False if the day was already taken or has none."""
        if inputs.date in self.frost_dates or inputs.signal != "house" or not fit_valid(inputs):
            return False
        rows = frost_rows(inputs, next_top)
        if not rows:
            return False
        self.frost_dates.append(inputs.date)
        self.frost_hours.extend(rows)
        if len(self.frost_hours) > FROST_MAX_ROWS:
            self.frost_hours = sorted(self.frost_hours, key=lambda r: r[0])[-FROST_MAX_ROWS:]
            kept = {r[0] for r in self.frost_hours}
            self.frost_dates = [d for d in self.frost_dates if d in kept]
        return True

    def note_runs(self, inputs: DayInputs) -> bool:
        """Keep the day's thermostat runs. Like frost hours, apart from the
        fit: a day the fit already holds still gives its runs once."""
        found = inputs.heat_runs
        if inputs.date in self.run_dates:
            # Kept before cooling runs were: a day given again adds those.
            found = {
                k: v
                for k, v in found.items()
                if k in RunTracker.COOL.values() and all(r[0] != inputs.date for r in self.heat_runs.get(k) or [])
            }
        if not found:
            return False
        if inputs.date not in self.run_dates:
            self.run_dates.append(inputs.date)
        self._air = {}
        for kind, rows in found.items():
            if kind in AIR_KINDS.values() and inputs.source == "import":
                kind += IMPORTED
            kept = self.heat_runs.setdefault(kind, [])
            kept.extend([inputs.date, *row] for row in rows)
            if len(kept) > READING_MAX_ROWS:
                self.heat_runs[kind] = sorted(kept, key=lambda r: r[0])[-READING_MAX_ROWS:]
        oldest = min((rows[0][0] for rows in self.heat_runs.values() if rows), default="")
        self.run_dates = [d for d in self.run_dates if d >= oldest][-4 * READING_MAX_ROWS :]
        return True

    def reading(self) -> dict | None:
        """How the thermostat runs its heating (``learn_reading``)."""
        return learn_reading({kind: [r[1:] for r in rows] for kind, rows in self.heat_runs.items()})

    def air(self, imported: bool = False) -> dict[str, dict] | None:
        """How far the sensors read from the house while air is blown (``engine/moving_air.py``).

        The house's own sensors, or those of an imported export: beside a
        register and in a hallway the same run reads quite differently.
        """
        return self._air_of(imported)[0]

    def _air_of(self, imported: bool) -> tuple[dict | None, list[float]]:
        """``air`` and the same as coefficients for the fit.

        What a run does to the house and what it does to the air near the
        sensors are told apart by going back and forth between the two.
        """
        if imported not in self._air:
            learned, given = None, [0.0] * N_AIR
            tail = IMPORTED if imported else ""
            runs = {k: [r[1:] for r in self.heat_runs.get(k + tail) or []] for k in AIR_KINDS.values()}
            for _ in range(AIR_ROUNDS if any(runs.values()) else 0):
                beta = self._solve(None, not imported, given)
                if beta is None:
                    break

                def forcing(mode: str, outdoor: float, b: list[float] = beta) -> float:
                    i = _I_HEAT if mode == "heat" else _I_COOL
                    return b[i] + b[i + 1] * outdoor

                learned = learn_air(runs, forcing) or {}
                given = [f for mode in FITTED for f in learned.get(mode, {}).get("f", [0.0] * N_TAUS)]
            self._air[imported] = (learned or None, given)
        return self._air[imported]

    @staticmethod
    def _starts_of(inputs: DayInputs) -> list[list]:
        """``[comp_before_min, mean_outdoor, gap_f, staged_min, date]`` for the day's strip runs."""
        return [
            [float(run[3]), run[2], *(list(run[4:6]) + [None, None])[:2], inputs.date]
            for run in inputs.aux_runs
            if len(run) >= 4 and run[3] is not None
        ]

    def renew_strip_starts(self, days: Iterable[DayInputs]) -> int:
        """Take the strip starts of ``days`` over the ones held for them. Returns how many it holds after.

        A history imported again brings what an earlier version did not keep
        with each start: the thermostat's count toward it. Starts held from
        before they carried a date cannot be matched to a day, and go once the
        history gives counted ones. A house updated to the version that learns
        from the count kept its old starts through the import and never
        learned from it.
        """
        days = sorted(days, key=lambda d: d.date)
        rows = [s for d in days for s in self._starts_of(d)]
        if not any(s[3] is not None for s in rows):
            return len(self.aux_starts)
        dates = {d.date for d in days}
        kept = [s for s in self.aux_starts if len(s) >= 5 and s[4] not in dates]
        self.aux_starts = sorted(kept + rows, key=lambda s: s[4])[-TWIN_AUX_MAX_STARTS:]
        return len(self.aux_starts)

    def note_frost_days(self, days: Iterable[DayInputs]) -> int:
        """``note_frost`` for days in date order, each linked to the next."""
        ordered = sorted(days, key=lambda x: x.date)
        n = 0
        for i, d in enumerate(ordered):
            nxt = ordered[i + 1] if i + 1 < len(ordered) else None
            next_top = None
            if nxt is not None and (date.fromisoformat(nxt.date) - date.fromisoformat(d.date)).days == 1:
                next_top = nxt.indoor_top[0] if nxt.indoor_top else None
            n += self.note_frost(d, next_top)
            self.note_runs(d)
        return n

    def _note_date(self, day: str) -> None:
        self.dates.append(day)
        if len(self.dates) > TWIN_FIT_MAX_DATES:
            self.dates = sorted(self.dates)[-TWIN_FIT_MAX_DATES:]

    def add_days(self, days: Iterable[DayInputs]) -> int:
        """Add days in date order, linking each to its neighbours."""
        ordered = sorted(days, key=lambda x: x.date)
        carry_stored(ordered)
        n = 0
        for i, d in enumerate(ordered):
            prev = ordered[i - 1] if i > 0 else None
            nxt = ordered[i + 1] if i + 1 < len(ordered) else None
            next_top = None
            if nxt is not None and (date.fromisoformat(nxt.date) - date.fromisoformat(d.date)).days == 1:
                next_top = nxt.indoor_top[0] if nxt.indoor_top else None
            n += self.add_day(d, prev, next_top, follow_through=False)
        self.note_pulls(ordered)
        return n

    def relearn(self, days: Iterable[DayInputs]) -> int:
        """Replace sums kept without stored heat with ones made from ``days``. Returns how many it took.

        A history can come in several files. Each adds to the replacement,
        which takes over once it holds enough (``_covers``). One winter's file
        that took over on its own cost a house its other year and all its cooling.
        """
        fresh = self._renewing or TwinFit(self.lat, self.lon)
        n = fresh.add_days(days)
        if not fresh._covers(self):
            self._renewing = fresh
            return 0
        self.sums, self.days, self.last_date = fresh.sums, fresh.days, fresh.last_date
        self.pull_missed, self.pull_days, self.pull_dates = fresh.pull_missed, fresh.pull_days, fresh.pull_dates
        self.rhythm, self.rhythm_date = fresh.rhythm, fresh.rhythm_date
        self._pinned = {}
        self.owed = {*self.dates} - {*fresh.dates}
        self.dates = fresh.dates
        self._wall_az = self._recent = self._renewing = None
        self._air = {}
        self.before_stored_heat = False
        return n

    def _covers(self, old: TwinFit) -> bool:
        """Half the days ``old`` holds, and half its hours of each mode it knows."""
        gap = 0
        if old.last_date and self.last_date:
            gap = max((date.fromisoformat(old.last_date) - date.fromisoformat(self.last_date)).days, 0)
        aged = self._decay() ** gap
        if sum(self.days) * aged < sum(old.days) / 2:
            return False
        for i, enough in ((_I_HEAT, TWIN_FIT_MIN_MODE_H), (_I_COOL, TWIN_FIT_MIN_MODE_H), (_I_AUX, LIVE_MIN_AUX_H)):
            had, has = (sum(fold[WALL_AZIMUTHS[0]].mode_hours(i) for fold in f.sums) for f in (old, self))
            if had >= enough and has * aged < had / 2:
                return False
        return True

    # -- reading -----------------------------------------------------------

    @property
    def wall_az(self) -> int:
        """Azimuth with the lowest residual on both folds combined."""
        if self._wall_az is None:
            best, best_rss = WALL_AZIMUTHS[0], math.inf
            for az in WALL_AZIMUTHS:
                both = self.sums[0][az].plus(self.sums[1][az])
                beta = both.solve()
                if beta is None:
                    continue
                rss = both.rss(beta)
                if rss < best_rss:
                    best, best_rss = az, rss
            self._wall_az = best
        return self._wall_az

    def mode_hours(self, fold: int, mode: str) -> float:
        s = self.sums[fold][WALL_AZIMUTHS[0]]
        return s.mode_hours(_I_HEAT if mode == "heat" else _I_COOL)

    def fold_ready(self, fold: int) -> bool:
        return self.days[fold] >= TWIN_FIT_MIN_DAYS - 1e-6

    def use_recent(self, days: Iterable[DayInputs]) -> None:
        """Take the house's own recent days, which may count for more than the rest.

        Imported days are left out: they read the house with other sensors.
        """
        self._air = {}
        self._pinned = {}
        held = [d for d in days if d.signal == "house" and fit_valid(d)]
        self._recent_days = sorted((d for d in held if d.source != "import"), key=lambda d: d.date)
        self._recent = None
        # A home updated from a version that never followed its days through has these to start from.
        self.note_pulls(held)

    def _recent_fit(self) -> tuple[list[Sums], float]:
        """The recent days' own sums by fold, and the weight the rest gets beside them."""
        az = self.wall_az
        if self._recent is None or self._recent[0] != az:
            sums, counts = [Sums(), Sums()], [0, 0]
            rows_kept: dict[tuple, list] = {}
            for i, d in enumerate(self._recent_days):
                around = [self._recent_days[j] if 0 <= j < len(self._recent_days) else None for j in (i - 1, i + 1)]
                gaps = [
                    None if o is None else abs((date.fromisoformat(o.date) - date.fromisoformat(d.date)).days)
                    for o in around
                ]
                prev = around[0] if gaps[0] == 1 else None
                nxt = around[1] if gaps[1] == 1 else None
                next_top = nxt.indoor_top[0] if nxt is not None and nxt.indoor_top else None
                # A closed day does not change: its rows are worked out once.
                before = None if prev is None else (tuple(prev.indoor), tuple(prev.cloud))
                key = (d.date, az, next_top, tuple(d.indoor_top), tuple(d.indoor), before)
                rows = self._recent_rows.get(key)
                if rows is None:
                    sun = sun_series(d, prev, self.lat, self.lon, az, self._cache, hour_before=True)
                    rows = fit_rows(d, sun, next_top, prev)
                rows_kept[key] = rows
                fold = fold_of(d.date)
                for x, y in rows:
                    sums[fold].add(x, y)
                counts[fold] += bool(rows)
            weight = self._choose_weight(az, sums) if min(counts) >= RECENT_MIN_DAYS else 1.0
            self._recent = (az, sums, weight)
            self._recent_rows = rows_kept
        return self._recent[1], self._recent[2]

    def _choose_weight(self, az: int, recent: list[Sums]) -> float:
        """The weight for older days that best predicts each fold's recent days from the other fold."""
        missed: list[tuple[float, float]] = []
        for weight in RECENT_WEIGHTS:
            total = 0.0
            for fold in (0, 1):
                beta = self.sums[1 - fold][az].blend(recent[1 - fold], weight).solve()
                if beta is None:
                    break
                total += max(recent[fold].rss(beta), 0.0)
            else:
                missed.append((weight, math.sqrt(total)))
        if not missed or missed[0][0] != 1.0:
            return 1.0
        best = min(m for _w, m in missed)
        return next(w for w, m in missed if m <= best * RECENT_SLACK)

    @property
    def older_weight(self) -> float:
        """What an older day counts for beside a recent one: 1 when they are treated alike."""
        return self._recent_fit()[1]

    def coefficients(self, fold: int | None = None, recent: bool = True) -> list[float] | None:
        """Fitted coefficients for one fold, or both combined (``None``).

        ``recent`` False weighs every day by its age alone.
        """
        return self._solve(fold, recent, self._air_of(not recent)[1])

    def _solve(
        self, fold: int | None, recent: bool, air: list[float], pull: tuple[float, float] | None | bool = True
    ) -> list[float] | None:
        """The coefficients of one half of the days or of all (``fold`` None).

        ``pull`` is the stored heat's: True for the one that followed whole
        days best (``stored_pull``), a figure to try that one, None to fit it.
        """
        if pull is True:
            pull = self.stored_pull(fold)
        key = (fold, recent, tuple(air), pull)
        if key not in self._pinned:
            az = self.wall_az
            s = self.sums[0][az].plus(self.sums[1][az]) if fold is None else self.sums[fold][az]
            if recent:
                own, weight = self._recent_fit()
                if weight < 1.0:
                    s = s.blend(own[0].plus(own[1]) if fold is None else own[fold], weight)
            self._pinned[key] = s.solve(air, pull)
        found = self._pinned[key]
        return None if found is None else list(found)

    def aux_rule(self, thermostat: dict | None = None) -> dict | None:
        """The strip rule: learned from the starts, with ``thermostat`` settings over it."""
        return thermostat_rule(learn_aux_rule(self.aux_starts), thermostat)

    def frost(self, fold: int | None = None) -> dict | None:
        """The frost adjustment from one fold's hours, or all of them (``None``)."""
        rows = self.frost_hours if fold is None else [r for r in self.frost_hours if fold_of(r[0]) == fold]
        return learn_frost(rows)

    def model_for(self, day: DayInputs, base=None, thermostat: dict | None = None) -> TwinHouseModel | None:
        """The model that simulates every arm of ``day``: the other fold's fit.

        None when that fold has fewer than ``TWIN_FIT_MIN_DAYS`` valid days,
        or has seen under ``TWIN_FIT_MIN_MODE_H`` of runtime in the mode that
        carries most of this day's runtime. ``base`` (the active
        ``PerformanceModel``, optional) supplies differentials, balance point
        and watts. ``thermostat`` is the thermostat's own thresholds
        (``thermostat_rule``), for the days it ran with them.
        """
        other = 1 - fold_of(day.date)
        if not self.fold_ready(other):
            return None
        if day.heat_h > 0 or day.cool_h > 0:
            mode = "heat" if day.heat_h >= day.cool_h else "cool"
            if self.mode_hours(other, mode) < TWIN_FIT_MIN_MODE_H:
                return None
        # An imported day was read with the export's sensors, like the rest of the export.
        beta = self.coefficients(other, recent=day.source != "import")
        if beta is None:
            return None
        return TwinHouseModel(
            beta,
            self.wall_az,
            heat_differential=getattr(base, "heat_differential", 1.0) if base is not None else 1.0,
            cool_differential=getattr(base, "cool_differential", 1.0) if base is not None else 1.0,
            heat_balance_point=getattr(base, "heat_balance_point", 25.0) if base is not None else 25.0,
            aux_rule=self.aux_rule(thermostat),
            rated_power_watts=getattr(base, "rated_power_watts", 3500.0) if base is not None else 3500.0,
            aux_power_watts=getattr(base, "aux_power_watts", 10000.0) if base is not None else 10000.0,
            frost=self.frost(other),
            reading=self.reading(),
            air=self.air(day.source == "import"),
        )

    def live_model(
        self,
        base: PerformanceModel,
        now: datetime,
        stored: float,
        cloud_before: Callable[[datetime], float | None] = lambda _t: None,
    ) -> HouseModel | None:
        """The house from ``now`` on, for the forecast and the plan, or None before it can be told.

        Made from both folds: nothing is graded with it. What the house has
        not done enough of to fit, it takes from ``base``.
        """
        if sum(self.days) < TWIN_FIT_MIN_DAYS - 1e-6:
            return None
        beta = self.coefficients()
        if beta is None:
            return None
        both = self.sums[0][WALL_AZIMUTHS[0]].plus(self.sums[1][WALL_AZIMUTHS[0]])
        # Runtime against the constant column is hours; its product with outdoors, degree hours.
        usual = {
            mode: both.xtx[i + 1][_I_CONST] / both.xtx[i][_I_CONST]
            for mode, i in (("heat", _I_HEAT), ("cool", _I_COOL))
            if both.mode_hours(i) >= TWIN_FIT_MIN_MODE_H
        }
        if both.mode_hours(_I_AUX) >= LIVE_MIN_AUX_H:
            usual["aux"] = usual.get("heat", 0.0)
        if not physical(beta, usual):
            return None
        if len(self._cache) > 50000:
            self._cache.clear()
        return HouseModel(
            beta,
            self.wall_az,
            base,
            now=now.astimezone(UTC),
            stored=stored,
            location=(self.lat, self.lon),
            cloud_before=cloud_before,
            fitted=frozenset(usual),
            cache=self._cache,
            air=self.air(),
            rhythm=self.daily_rhythm(now.astimezone(UTC).date()),
        )

    def sun_for(self, day: DayInputs, prev: DayInputs | None) -> list[tuple]:
        """The day's sun series at the current wall azimuth."""
        return sun_series(day, prev, self.lat, self.lon, self.wall_az, self._cache)

    def summary(self) -> dict:
        beta = self.coefficients()
        return {
            "wall_az": self.wall_az,
            "days": [round(n, 1) for n in self.days],
            "older_weight": self.older_weight,
            "stored_pull": self.stored_pull(),
            "stored_pull_days": sum(self.pull_days),
            "daily_rhythm": [round(v, 3) for v in self.daily_rhythm() or []] or None,
            "before_stored_heat": self.before_stored_heat,
            "days_needed": int(math.ceil(sum(max(0.0, TWIN_FIT_MIN_DAYS - n) for n in self.days))),
            "heat_h": [round(self.mode_hours(f, "heat"), 1) for f in (0, 1)],
            "cool_h": [round(self.mode_hours(f, "cool"), 1) for f in (0, 1)],
            "aux_rule": self.aux_rule(),
            # Strip starts held, and how many carry the thermostat's count toward them.
            "strip_starts": [len(self.aux_starts), sum(1 for s in self.aux_starts if len(s) >= 4 and s[3] is not None)],
            "frost": self.frost(),
            "reading": self.reading(),
            "air": self.air(),
            "coefficients": None if beta is None else dict(zip(FEATURES, (round(b, 4) for b in beta), strict=True)),
        }

    # -- persistence -------------------------------------------------------

    def _totals(self) -> dict:
        return {
            "sums": [{str(az): s.to_dict() for az, s in fold.items()} for fold in self.sums],
            "days": list(self.days),
            "dates": list(self.dates),
            "last_date": self.last_date,
        }

    def to_dict(self) -> dict:
        # The ledger keeps the recent days themselves and hands them over again.
        # Their sums are stored for a fit frozen at a checkpoint, whose days go.
        own, weight = self._recent_fit()
        return {
            "recent": {"az": self.wall_az, "weight": weight, "sums": [s.to_dict() for s in own]}
            if weight < 1.0
            else None,
            "before_stored_heat": self.before_stored_heat,
            "renewing": self._renewing._totals() if self._renewing is not None else None,
            "owed": sorted(self.owed),
            "pull": {
                "tried": [list(pull) for pull in STORED_PULLS],
                "stretches": list(TOLD_STRETCHES_H),
                "missed": self.pull_missed,
                "days": self.pull_days,
                "dates": self.pull_dates,
                "rhythm": self.rhythm,
                "rhythm_date": self.rhythm_date,
            },
            "lat": self.lat,
            "lon": self.lon,
            **self._totals(),
            "aux_starts": [list(s) for s in self.aux_starts],
            "frost_hours": [list(r) for r in self.frost_hours],
            "frost_dates": list(self.frost_dates),
            "heat_runs": {k: [list(r) for r in v] for k, v in self.heat_runs.items()},
            "run_dates": list(self.run_dates),
        }

    @classmethod
    def from_dict(cls, data: dict, lat: float | None = None, lon: float | None = None) -> TwinFit:
        out = cls(
            lat if lat is not None else float(data.get("lat", 0.0)),
            lon if lon is not None else float(data.get("lon", 0.0)),
        )
        sums = data.get("sums") or []
        for f, fold in enumerate(sums[:2]):
            for az in WALL_AZIMUTHS:
                if str(az) in fold:
                    out.sums[f][az] = Sums.from_dict(fold[str(az)])
        kept = [s for fold in sums[:2] for s in fold.values()]
        out.before_stored_heat = bool(data.get("before_stored_heat")) or any(
            len(s.get("xty") or []) in N_COEF_EARLIER for s in kept
        )
        days = list(data.get("days", [0.0, 0.0]))
        out.days = [float(v) for v in (days + [0.0, 0.0])[:2]]
        out.dates = [str(d) for d in data.get("dates", [])]
        out.last_date = data.get("last_date")
        out.owed = {str(d) for d in data.get("owed") or []}
        pull = data.get("pull")
        # Kept for other pulls than are tried now, it says nothing: the held days are followed again.
        if (
            isinstance(pull, dict)
            and pull.get("tried") == [list(tried) for tried in STORED_PULLS]
            and pull.get("stretches") == list(TOLD_STRETCHES_H)
        ):
            out.pull_missed = [[[float(v) for v in row] for row in half] for half in pull["missed"]]
            out.pull_days = [int(v) for v in pull["days"]]
            out.pull_dates = [str(d) for d in pull.get("dates") or []]
            kept = pull.get("rhythm")
            if isinstance(kept, list) and len(kept) == 24 and pull.get("rhythm_date"):
                out.rhythm = [[float(total), float(n)] for total, n in kept]
                out.rhythm_date = str(pull["rhythm_date"])
            else:
                out.pull_dates = []  # followed before the leftover was kept: the held days are followed again
        if data.get("renewing"):
            out._renewing = cls.from_dict(data["renewing"], lat=out.lat, lon=out.lon)
        out.aux_starts = [list(s) for s in data.get("aux_starts", [])][-TWIN_AUX_MAX_STARTS:]
        out.frost_hours = [list(r) for r in data.get("frost_hours", [])][-FROST_MAX_ROWS:]
        out.frost_dates = [str(d) for d in data.get("frost_dates", [])]
        stored = data.get("heat_runs")
        out.heat_runs = (
            {k: [list(r) for r in v][-READING_MAX_ROWS:] for k, v in stored.items()} if isinstance(stored, dict) else {}
        )
        out.run_dates = [str(d) for d in data.get("run_dates", [])]
        recent = data.get("recent")
        if isinstance(recent, dict) and len(recent.get("sums") or []) == 2:
            out._recent = (
                int(recent.get("az", 0)),
                [Sums.from_dict(s) for s in recent["sums"]],
                float(recent.get("weight", 1.0)),
            )
        return out
