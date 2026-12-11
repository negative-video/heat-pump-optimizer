"""What the heat pump draws, learned from a whole-home energy meter.

A whole-home meter sees everything in the house, so one hour says little.
Many hours do: within a day, the hours the compressor ran use more than the
hours it did not, and that difference per hour of runtime is its draw.

    kWh[hour] = day + hour-of-day
              + P_heat[outdoor bin] * heating hours
              + P_cool[outdoor bin] * cooling hours
              + P_strip * strip hours
              + P_side[load] * hours that load was on

``day`` soaks up whatever is constant through a day (plug loads, habits, a
load nobody meters); ``hour-of-day`` soaks up the household routine, so a
morning recovery is not charged for the kettle. Both are removed by
subtracting means, and the rest is least squares with large residuals
down-weighted, so one hour of clothes dryer does not bend the curve.

The meter's clock is not trusted. Utilities publish late, revise, pad
unpublished hours with zeros and sometimes stamp hours an hour off; each
month is tried shifted an hour either way and keeps the shift that lines up
with the runtime.

Pure Python: no Home Assistant imports, no numpy.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

# Outdoor bin edges, F. Heating bins: <15, 15-25, ... 55+. Cooling: <75 ... 90+.
HEAT_EDGES: tuple[float, ...] = (15.0, 25.0, 35.0, 45.0, 55.0)
COOL_EDGES: tuple[float, ...] = (75.0, 80.0, 85.0, 90.0)

# A bin with less runtime than this is fitted together with its neighbour.
MIN_BIN_HOURS = 20.0
# Strip heat and side loads need this many hours on before they get a term.
MIN_STRIP_HOURS = 5.0
MIN_SIDE_HOURS = 10.0
# A side load also has to switch within days, by about this many hours'
# worth: one that is always on tells the meter nothing a day's baseline does
# not, and its term would hang on a restart's half hour.
MIN_SIDE_VARIATION = 5.0
# Two side loads that switch together this closely cannot be told apart; the
# first keeps the term for both.
SIDE_SAME_CORRELATION = 0.98
# Below this much runtime in all, or this few days, there is nothing to fit:
# hour-of-day habits cannot be told from the heat pump in a couple of days.
MIN_RUNTIME_HOURS = 30.0
MIN_DAYS = 7

# A day is used when the meter has most of its hours and it is not mostly
# zeros (an unpublished stretch arrives as zeros). Hours left out because
# they might hide strip heat do not count against the day, but enough must
# remain to say what the day's own level was.
MIN_DAY_HOURS = 20
MAX_ZERO_HOURS = 6
MIN_USABLE_HOURS = 8

# A month's meter is shifted only on clear evidence.
SHIFTS = (-1, 0, 1)
MIN_SHIFT_RUNTIME_HOURS = 20.0
MIN_SHIFT_GAIN = 0.1

# Fitted draws outside these are not believed (kW).
COMPRESSOR_KW_RANGE = (0.5, 8.0)
STRIP_KW_RANGE = (2.0, 25.0)

# Huber: residuals past this many robust standard deviations are down-weighted.
HUBER_K = 1.5
ROBUST_PASSES = 2
DEMEAN_PASSES = 6


@dataclass
class HourRow:
    """One clock hour of the house."""

    ts: int  # epoch seconds at the start of the hour
    day: str  # local date, "YYYY-MM-DD"
    hod: int  # local hour of day, 0-23
    kwh: float | None  # whole-home energy used in the hour
    heat_h: float = 0.0  # hours the compressor heated (strip time included)
    cool_h: float = 0.0  # hours it cooled
    aux_h: float | None = 0.0  # hours strip heat ran; None when unknown
    outdoor: float | None = None  # mean outdoor F
    side: dict[str, float] = field(default_factory=dict)  # side load -> hours on
    # True when ``aux_h`` is the thermostat's own count of strip time. The
    # meter's review leaves those hours alone; a duct probe's or a sensor's
    # word it checks.
    aux_trusted: bool = False


@dataclass
class BinValue:
    """Fitted draw for one outdoor bin."""

    lo: float | None
    hi: float | None
    mean_temp: float | None  # runtime-weighted mean outdoor F in the bin
    hours: float  # runtime in the bin
    kw: float | None = None
    se: float | None = None  # approximate standard error, kW
    # "fitted": own term. "merged": fitted together with a neighbour.
    # "borrowed": no runtime here, value taken from the nearest bin.
    # "rejected": fitted value was not physical. None: nothing to say.
    source: str | None = None


@dataclass
class PowerFit:
    """Result of one fit."""

    heat: list[BinValue]
    cool: list[BinValue]
    strip_kw: float | None
    strip_se: float | None
    strip_hours: float
    side: dict[str, dict[str, float | None]]  # name -> {"kw", "se", "hours"}
    hours: int
    days: int
    r2: float | None
    shifts: dict[str, int]  # month "YYYY-MM" -> hours the meter was moved later

    def table(self, mode: str) -> dict[int, float]:
        """Watts by outdoor temperature for ``PerformanceModel.set_power_table``.

        One knot per bin that had runtime, at the bin's mean temperature.
        Empty when the mode was not fitted.
        """
        out: dict[int, float] = {}
        for b in self.heat if mode == "heat" else self.cool:
            if b.kw is not None and b.mean_temp is not None and b.source in ("fitted", "merged"):
                out[int(round(b.mean_temp))] = round(b.kw * 1000.0, 1)
        return out

    def watts(self, mode: str, outdoor: float | None) -> float | None:
        """Compressor draw in watts at this outdoor temperature, None if unknown."""
        bins = self.heat if mode == "heat" else self.cool
        edges = HEAT_EDGES if mode == "heat" else COOL_EDGES
        known = [b for b in bins if b.kw is not None]
        if not known:
            return None
        if outdoor is None:
            total = sum(b.hours for b in known)
            if total <= 0:
                return known[0].kw * 1000.0
            return sum(b.kw * b.hours for b in known) / total * 1000.0
        knots = self._knots(mode)
        if knots:
            return _interpolate(knots, outdoor) * 1000.0
        b = bins[bisect_right(edges, outdoor)]
        return b.kw * 1000.0 if b.kw is not None else None

    def _knots(self, mode: str) -> list[tuple[float, float]]:
        """(mean outdoor F, kW) for each band that had runtime, coldest first.

        The same points ``table`` hands the planner, so the live estimate,
        the stored days and the plan are all costed from one curve.
        """
        bins = self.heat if mode == "heat" else self.cool
        return sorted(
            (b.mean_temp, b.kw)
            for b in bins
            if b.kw is not None and b.mean_temp is not None and b.source in ("fitted", "merged")
        )

    def day_watts(self, mode: str, minutes_by_hour: list[float], outdoor_by_hour: list[float | None]) -> float | None:
        """One day's average compressor draw in watts, weighted by when it ran.

        Hours with runtime but no fitted value (or no outdoor reading) take
        the fit's overall mean. None when the mode was not fitted at all.
        """
        fallback = self.watts(mode, None)
        if fallback is None:
            return None
        total = energy = 0.0
        for h, minutes in enumerate(minutes_by_hour):
            if minutes <= 0:
                continue
            outdoor = outdoor_by_hour[h] if h < len(outdoor_by_hour) else None
            watts = self.watts(mode, outdoor) if outdoor is not None else None
            energy += minutes * (watts if watts is not None else fallback)
            total += minutes
        return energy / total if total > 0 else fallback

    @property
    def strip_watts(self) -> float | None:
        return None if self.strip_kw is None else self.strip_kw * 1000.0

    @classmethod
    def from_dict(cls, data: dict | None) -> PowerFit | None:
        """Rebuild a stored fit; None when there is nothing usable."""
        if not isinstance(data, dict) or "heat" not in data or "cool" not in data:
            return None
        try:

            def bins(items: list[dict]) -> list[BinValue]:
                return [
                    BinValue(
                        b.get("lo"),
                        b.get("hi"),
                        b.get("mean_temp"),
                        float(b.get("hours", 0.0)),
                        b.get("kw"),
                        b.get("se"),
                        b.get("source"),
                    )
                    for b in items
                ]

            heat, cool = bins(data["heat"]), bins(data["cool"])
            if len(heat) != len(HEAT_EDGES) + 1 or len(cool) != len(COOL_EDGES) + 1:
                return None
            return cls(
                heat=heat,
                cool=cool,
                strip_kw=data.get("strip_kw"),
                strip_se=data.get("strip_se"),
                strip_hours=float(data.get("strip_hours", 0.0)),
                side=dict(data.get("side") or {}),
                hours=int(data.get("hours", 0)),
                days=int(data.get("days", 0)),
                r2=data.get("r2"),
                shifts=dict(data.get("shifts") or {}),
            )
        except (TypeError, ValueError, AttributeError):
            return None

    def to_dict(self) -> dict:
        def bins(values: list[BinValue]) -> list[dict]:
            return [
                {
                    "lo": b.lo,
                    "hi": b.hi,
                    "mean_temp": None if b.mean_temp is None else round(b.mean_temp, 1),
                    "hours": round(b.hours, 1),
                    "kw": None if b.kw is None else round(b.kw, 3),
                    "se": None if b.se is None else round(b.se, 3),
                    "source": b.source,
                }
                for b in values
            ]

        return {
            "heat": bins(self.heat),
            "cool": bins(self.cool),
            "strip_kw": None if self.strip_kw is None else round(self.strip_kw, 3),
            "strip_se": None if self.strip_se is None else round(self.strip_se, 3),
            "strip_hours": round(self.strip_hours, 1),
            "side": self.side,
            "hours": self.hours,
            "days": self.days,
            "r2": None if self.r2 is None else round(self.r2, 3),
            "shifts": self.shifts,
        }


# ── Cleaning ─────────────────────────────────────────────────────────


def _usable(row: HourRow) -> bool:
    if row.kwh is None or row.kwh < 0:
        return False
    running = row.heat_h > 0 or row.cool_h > 0
    if running and row.outdoor is None:
        return False
    return not (row.heat_h > 0 and row.aux_h is None)


def clean_days(rows: list[HourRow]) -> list[HourRow]:
    """Keep the hours of days that are complete enough to compare within."""
    by_day: dict[str, list[HourRow]] = defaultdict(list)
    for row in rows:
        by_day[row.day].append(row)
    kept: list[HourRow] = []
    for day in sorted(by_day):
        day_rows = by_day[day]
        # Zeros are judged on the day as published, before unusable hours go.
        zeros = sum(1 for r in day_rows if r.kwh is not None and r.kwh == 0)
        usable = [r for r in day_rows if _usable(r)]
        hidden = sum(1 for r in day_rows if r.kwh is not None and r.heat_h > 0 and r.aux_h is None)
        if len(usable) + hidden < MIN_DAY_HOURS or len(usable) < MIN_USABLE_HOURS or zeros > MAX_ZERO_HOURS:
            continue
        kept.extend(usable)
    return kept


def _interpolate(knots: list[tuple[float, float]], x: float) -> float:
    """Straight lines between the knots, flat beyond the first and last."""
    if x <= knots[0][0]:
        return knots[0][1]
    if x >= knots[-1][0]:
        return knots[-1][1]
    for (x0, y0), (x1, y1) in zip(knots, knots[1:], strict=False):
        if x0 <= x <= x1:
            return y0 if x1 <= x0 else y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return knots[-1][1]


# ── Meter clock ──────────────────────────────────────────────────────


def _corr(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 3:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx <= 0 or syy <= 0:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / (sxx * syy) ** 0.5


def _day_demean(values: list[float], days: list[str]) -> list[float]:
    sums: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    for v, d in zip(values, days, strict=True):
        sums[d][0] += v
        sums[d][1] += 1.0
    return [v - sums[d][0] / sums[d][1] for v, d in zip(values, days, strict=True)]


def find_shifts(rows: list[HourRow]) -> dict[str, int]:
    """Hours to move each month's meter readings later, from -1 to +1.

    A month keeps 0 unless a shift lines the meter up with the runtime
    clearly better.
    """
    raw = {r.ts: r.kwh for r in rows}
    by_month: dict[str, list[HourRow]] = defaultdict(list)
    for r in rows:
        by_month[r.day[:7]].append(r)
    shifts: dict[str, int] = {}
    for month, month_rows in sorted(by_month.items()):
        runtime_total = sum(r.heat_h + r.cool_h for r in month_rows)
        if runtime_total < MIN_SHIFT_RUNTIME_HOURS:
            shifts[month] = 0
            continue
        scores: dict[int, float] = {}
        for shift in SHIFTS:
            xs: list[float] = []
            ys: list[float] = []
            days: list[str] = []
            for r in month_rows:
                kwh = raw.get(r.ts - shift * 3600)
                if kwh is None:
                    continue
                xs.append(r.heat_h + r.cool_h + (r.aux_h or 0.0))
                ys.append(kwh)
                days.append(r.day)
            scores[shift] = _corr(_day_demean(xs, days), _day_demean(ys, days))
        best = max(SHIFTS, key=lambda s: scores[s])
        shifts[month] = best if scores[best] - scores[0] >= MIN_SHIFT_GAIN else 0
    return shifts


def apply_shifts(rows: list[HourRow], shifts: dict[str, int]) -> list[HourRow]:
    """Rows with each month's meter readings moved by its shift."""
    raw = {r.ts: r.kwh for r in rows}
    out: list[HourRow] = []
    for r in rows:
        shift = shifts.get(r.day[:7], 0)
        kwh = r.kwh if shift == 0 else raw.get(r.ts - shift * 3600)
        out.append(HourRow(r.ts, r.day, r.hod, kwh, r.heat_h, r.cool_h, r.aux_h, r.outdoor, r.side, r.aux_trusted))
    return out


# ── Bins ─────────────────────────────────────────────────────────────


def _group_bins(hours: list[float]) -> list[list[int]]:
    """Group neighbouring bins until each group has enough runtime.

    Bins with no runtime stay out of every group.
    """
    groups = [[i] for i, h in enumerate(hours) if h > 0]

    def total(group: list[int]) -> float:
        return sum(hours[i] for i in group)

    while len(groups) > 1:
        thin = [g for g in groups if total(g) < MIN_BIN_HOURS]
        if not thin:
            break
        g = min(thin, key=total)
        at = groups.index(g)
        neighbours = [n for n in (at - 1, at + 1) if 0 <= n < len(groups)]
        into = max(neighbours, key=lambda n: total(groups[n]))
        lo, hi = sorted((at, into))
        groups[lo : hi + 1] = [groups[lo] + groups[hi]]
    return groups


# ── Least squares ────────────────────────────────────────────────────


def _two_way_demean(values: list[float], days: list[str], hods: list[int]) -> list[float]:
    """Remove day means and hour-of-day means (alternating, until settled)."""
    out = list(values)
    for _ in range(DEMEAN_PASSES):
        out = _day_demean(out, days)
        sums = [[0.0, 0.0] for _ in range(24)]
        for v, h in zip(out, hods, strict=True):
            sums[h][0] += v
            sums[h][1] += 1.0
        out = [v - sums[h][0] / sums[h][1] for v, h in zip(out, hods, strict=True)]
    return out


def _solve(a: list[list[float]], b: list[list[float]]) -> list[list[float]] | None:
    """Solve ``a x = b`` for several right-hand sides by Gaussian elimination."""
    n = len(a)
    m = [row[:] + rhs[:] for row, rhs in zip(a, b, strict=True)]
    width = len(m[0])
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-12:
            return None
        m[col], m[pivot] = m[pivot], m[col]
        p = m[col][col]
        for r in range(n):
            if r == col:
                continue
            f = m[r][col] / p
            if f:
                for c in range(col, width):
                    m[r][c] -= f * m[col][c]
    return [[m[r][c] / m[r][r] for c in range(n, width)] for r in range(n)]


def _weighted_ls(
    columns: list[list[float]], y: list[float], weights: list[float]
) -> tuple[list[float], list[list[float]]] | None:
    """Coefficients and ``inv(X'WX)`` for weighted least squares."""
    p = len(columns)
    a = [[0.0] * p for _ in range(p)]
    rhs = [0.0] * p
    for i in range(p):
        ci = columns[i]
        wi = [w * v for w, v in zip(weights, ci, strict=True)]
        rhs[i] = sum(v * t for v, t in zip(wi, y, strict=True))
        for j in range(i, p):
            a[i][j] = a[j][i] = sum(v * t for v, t in zip(wi, columns[j], strict=True))
    # One solve gives the coefficients and the inverse.
    b = [[rhs[i]] + [1.0 if i == j else 0.0 for j in range(p)] for i in range(p)]
    solved = _solve(a, b)
    if solved is None:
        return None
    return [row[0] for row in solved], [row[1:] for row in solved]


# ── The fit ──────────────────────────────────────────────────────────


def _empty_bins(edges: tuple[float, ...]) -> list[BinValue]:
    bounds = [None, *edges, None]
    return [BinValue(bounds[i], bounds[i + 1], None, 0.0) for i in range(len(edges) + 1)]


def _in_range(value: float, bounds: tuple[float, float]) -> bool:
    return bounds[0] <= value <= bounds[1]


def _drop_unusable_side_loads(columns: list[list[float]], names: list[tuple]) -> tuple[list[list[float]], list[tuple]]:
    """Leave out side loads that barely switch, or that switch with one already kept.

    ``columns`` are already demeaned by day and hour of day. A fish tank and
    a refrigerator are both always on: their columns are flat but for the odd
    partial hour, and identical to each other, which no fit can separate.
    """
    kept_columns: list[list[float]] = []
    kept_names: list[tuple] = []
    side_kept: list[tuple[list[float], float]] = []
    for column, name in zip(columns, names, strict=True):
        if name[0] == "side":
            power = sum(v * v for v in column)
            if power < MIN_SIDE_VARIATION:
                continue
            if any(
                abs(sum(a * b for a, b in zip(column, other, strict=True)))
                >= SIDE_SAME_CORRELATION * (power * other_power) ** 0.5
                for other, other_power in side_kept
            ):
                continue
            side_kept.append((column, power))
        kept_columns.append(column)
        kept_names.append(name)
    return kept_columns, kept_names


def fit_power(
    rows: list[HourRow], *, find_meter_shift: bool = True, leave_out: set[int] | None = None
) -> PowerFit | None:
    """Fit compressor draw by outdoor bin, strip draw and side loads.

    ``leave_out`` are hour starts the meter's review found did not match
    their strip heat (``StripCheck.odd``). None when there is too little to
    go on.
    """
    shifts: dict[str, int] = {}
    if find_meter_shift:
        shifts = find_shifts(rows)
        rows = apply_shifts(rows, shifts)
    rows = clean_days(rows)
    if leave_out:
        rows = [r for r in rows if r.ts not in leave_out]
    if not rows:
        return None

    heat = _empty_bins(HEAT_EDGES)
    cool = _empty_bins(COOL_EDGES)
    temp_sums = {"heat": [0.0] * len(heat), "cool": [0.0] * len(cool)}
    where: list[tuple[int | None, int | None]] = []
    for r in rows:
        hb = cb = None
        if r.heat_h > 0 and r.outdoor is not None:
            hb = bisect_right(HEAT_EDGES, r.outdoor)
            heat[hb].hours += r.heat_h
            temp_sums["heat"][hb] += r.heat_h * r.outdoor
        if r.cool_h > 0 and r.outdoor is not None:
            cb = bisect_right(COOL_EDGES, r.outdoor)
            cool[cb].hours += r.cool_h
            temp_sums["cool"][cb] += r.cool_h * r.outdoor
        where.append((hb, cb))
    for mode, bins in (("heat", heat), ("cool", cool)):
        for i, b in enumerate(bins):
            if b.hours > 0:
                b.mean_temp = temp_sums[mode][i] / b.hours

    days = [r.day for r in rows]
    runtime = sum(b.hours for b in heat) + sum(b.hours for b in cool)
    if runtime < MIN_RUNTIME_HOURS or len(set(days)) < MIN_DAYS:
        return None

    hods = [r.hod for r in rows]

    # Columns: one per group of bins, then strips, then side loads.
    names: list[tuple[str, object]] = []
    raw_columns: list[list[float]] = []
    for mode, bins, pick in (("heat", heat, 0), ("cool", cool, 1)):
        for group in _group_bins([b.hours for b in bins]):
            members = set(group)
            hours_of = (lambda r: r.heat_h) if mode == "heat" else (lambda r: r.cool_h)
            raw_columns.append([hours_of(r) if w[pick] in members else 0.0 for r, w in zip(rows, where, strict=True)])
            names.append((mode, group))

    strip_hours = sum(r.aux_h or 0.0 for r in rows)
    if strip_hours >= MIN_STRIP_HOURS:
        raw_columns.append([r.aux_h or 0.0 for r in rows])
        names.append(("strip", None))

    side_hours: dict[str, float] = defaultdict(float)
    for r in rows:
        for name, value in r.side.items():
            side_hours[name] += value
    for name in sorted(side_hours):
        if MIN_SIDE_HOURS <= side_hours[name] <= len(rows) - MIN_SIDE_HOURS:
            raw_columns.append([r.side.get(name, 0.0) for r in rows])
            names.append(("side", name))

    y = _two_way_demean([float(r.kwh) for r in rows], days, hods)
    columns = [_two_way_demean(c, days, hods) for c in raw_columns]
    # A column the fixed effects explain entirely carries no information.
    keep = [i for i, c in enumerate(columns) if sum(v * v for v in c) > 1e-9]
    columns = [columns[i] for i in keep]
    names = [names[i] for i in keep]
    columns, names = _drop_unusable_side_loads(columns, names)
    if not columns:
        return None

    weights = [1.0] * len(rows)
    result = None
    residuals: list[float] = []
    for _ in range(ROBUST_PASSES + 1):
        result = _weighted_ls(columns, y, weights)
        if result is None and any(kind == "side" for kind, _ in names):
            # Appliance terms must never cost the heat pump its fit.
            keep = [i for i, (kind, _) in enumerate(names) if kind != "side"]
            columns = [columns[i] for i in keep]
            names = [names[i] for i in keep]
            result = _weighted_ls(columns, y, weights) if columns else None
        if result is None:
            return None
        beta = result[0]
        residuals = [yi - sum(b * c[i] for b, c in zip(beta, columns, strict=True)) for i, yi in enumerate(y)]
        ordered = sorted(abs(r) for r in residuals)
        scale = ordered[len(ordered) // 2] / 0.6745
        if scale <= 0:
            break
        limit = HUBER_K * scale
        weights = [1.0 if abs(r) <= limit else limit / abs(r) for r in residuals]
    assert result is not None
    beta, inverse = result

    n_days = len(set(days))
    dof = len(rows) - len(columns) - n_days - 23
    sse = sum(w * r * r for w, r in zip(weights, residuals, strict=True))
    sst = sum(v * v for v in y)
    sigma2 = sse / dof if dof > 0 else None
    r2 = 1.0 - sum(r * r for r in residuals) / sst if sst > 0 else None

    def se_of(i: int) -> float | None:
        if sigma2 is None or inverse[i][i] < 0:
            return None
        return (sigma2 * inverse[i][i]) ** 0.5

    strip_kw = strip_se = None
    side: dict[str, dict[str, float | None]] = {}
    for i, (kind, detail) in enumerate(names):
        value, se = beta[i], se_of(i)
        if kind in ("heat", "cool"):
            bins = heat if kind == "heat" else cool
            group = detail if isinstance(detail, list) else []
            ok = _in_range(value, COMPRESSOR_KW_RANGE)
            for b in group:
                bins[b].kw = value if ok else None
                bins[b].se = se if ok else None
                bins[b].source = ("fitted" if len(group) == 1 else "merged") if ok else "rejected"
        elif kind == "strip":
            if _in_range(value, STRIP_KW_RANGE):
                strip_kw, strip_se = value, se
        else:
            side[str(detail)] = {
                "kw": round(value, 3),
                "se": None if se is None else round(se, 3),
                "hours": round(side_hours[str(detail)], 1),
            }

    # Bins with no runtime take the nearest fitted bin's value.
    for bins in (heat, cool):
        known = [i for i, b in enumerate(bins) if b.kw is not None]
        for i, b in enumerate(bins):
            if b.kw is None and b.source is None and known:
                nearest = min(known, key=lambda k: abs(k - i))
                b.kw, b.source = bins[nearest].kw, "borrowed"

    return PowerFit(
        heat=heat,
        cool=cool,
        strip_kw=strip_kw,
        strip_se=strip_se,
        strip_hours=strip_hours,
        side=side,
        hours=len(rows),
        days=n_days,
        r2=r2,
        shifts=shifts,
    )


# ── The meter's review of strip heat ─────────────────────────────────
#
# The meter arrives late but it cannot be fooled: an hour of strip heat is
# several kWh that have to show up somewhere. Once a day's readings are in,
# every heating hour is checked against them. A signal's "strips ran" with
# no energy behind it is thrown out, an hour nothing was watching is filled
# in, and a large gap in an hour the signal called clear is reported.
#
# What the house used without the heat pump is taken from hours that cannot
# hide strips (little heating, or mild outside): the day's own when it has
# enough, else the neighbouring days' as well. A day's median will not do.
# On the coldest days most hours have strips in them, and a median over
# those hides exactly what is being looked for. Only where it is cold for
# weeks on end, with no such hours in reach, is the day's own level used:
# the centre of its tightest half of hours, which sits with the strip-free
# ones until strips are in most of the day.

# An hour can hide strip heat when the compressor heated for at least this
# much of it and it was no warmer than this outside.
REVIEW_SAFE_HEAT_H = 0.25
REVIEW_SAFE_OUTDOOR_F = 50.0
# A day's own safe hours set its baseline when there are this many; otherwise
# neighbouring days lend theirs, out to this many days either side.
REVIEW_MIN_SAFE_HOURS = 8
REVIEW_MAX_WINDOW_DAYS = 7
# The pooled noise figure needs this many safe hours behind it.
REVIEW_MIN_NOISE_HOURS = 24
# Smaller excesses than this share of the strip size are not called strips:
# a kettle, a hair dryer and the fit's own noise all live down there.
REVIEW_MIN_SHARE = 0.20
# The excess must also stand this many robust standard deviations clear of
# the house's safe hours, all days pooled. One day's own spread is too few
# hours to trust, and a meter that reports whole kWh makes it look large.
REVIEW_NOISE_K = 3.0
# A flagged hour is thrown out when the meter shows less than this share of
# the energy the flag claims.
REVIEW_REJECT_SHARE = 0.5
# An hour a signal called clear is relabelled only for an excess this large,
# as a share of the strip size. Less is reported, not acted on: an oven or a
# dryer looks the same from here.
REVIEW_MISSED_SHARE = 0.5
# An hour of the day takes its routine offset from safe hours when it has
# this many, else from all days when it has ``REVIEW_PROFILE_MIN``, else none.
REVIEW_PROFILE_SAFE_MIN = 20
REVIEW_PROFILE_MIN = 5
# A day needs this many metered hours to be reviewed.
STRIP_INFER_MIN_HOURS = 12
# An hour with strip heat should use about what the strips draw. One that is
# off by this share of the strip size (and clear of the noise) is set aside.
REVIEW_ODD_SHARE = 0.3
# Any other hour this far (kWh, and clear of the noise) from what the fit and
# the household's routine expect is set aside too: a dryer, an oven, a car.
REVIEW_ODD_KWH = 2.5
# The review and the fit take turns until they agree, at most this often.
REVIEW_PASSES = 3
# Strip time is only added where strips have been known to run: no warmer
# than nearly all of the strip time on record, plus a margin. It takes this
# many known strip hours to draw that line.
REVIEW_KNOWN_MIN_HOURS = 20.0
REVIEW_KNOWN_SHARE = 0.98
REVIEW_KNOWN_MARGIN_F = 3.0


@dataclass
class StripCheck:
    """What the meter makes of one heating hour."""

    ts: int
    day: str
    flagged: float | None  # strip hours the signal reported; None when nothing was watching
    meter: float  # strip hours the meter supports
    excess_kwh: float  # used beyond the baseline and the fitted compressor
    # "confirmed", "rejected", "missed", "possible", "found", "clear",
    # "unchecked" (too short a run for the meter to judge) or "trusted".
    verdict: str
    strips: float  # strip hours to count for the hour
    # kWh beyond what those strip hours explain, when it stands out: something
    # else large ran in the hour (a dryer, an oven).
    extra_kwh: float = 0.0
    # True when the hour's energy and its strip hours do not match either way.
    # Such an hour is left out of the fit, so it cannot move the strip size.
    odd: bool = False


def _median(sorted_values: list[float]) -> float:
    n = len(sorted_values)
    mid = n // 2
    return sorted_values[mid] if n % 2 else (sorted_values[mid - 1] + sorted_values[mid]) / 2.0


def _beyond(row: HourRow, fit: PowerFit) -> float | None:
    """kWh the hour used beyond the fitted compressor and side loads, strips not counted."""
    if row.kwh is None:
        return None
    used = row.kwh
    for mode, hours in (("heat", row.heat_h), ("cool", row.cool_h)):
        if hours > 0:
            watts = fit.watts(mode, row.outdoor) if row.outdoor is not None else None
            watts = watts if watts is not None else fit.watts(mode, None)
            if watts is None:
                return None
            used -= hours * watts / 1000.0
    for name, hours in row.side.items():
        kw = (fit.side.get(name) or {}).get("kw")
        if kw:
            used -= hours * kw
    return used


def _cannot_hide_strips(row: HourRow) -> bool:
    if (row.aux_h or 0.0) >= 0.1:
        return False
    return not (row.heat_h >= REVIEW_SAFE_HEAT_H and (row.outdoor is None or row.outdoor <= REVIEW_SAFE_OUTDOOR_F))


def _ordinal(day: str) -> int:
    return date.fromisoformat(day).toordinal()


def _shorth(sorted_values: list[float]) -> tuple[float, float]:
    """(centre, robust spread) of the tightest half of the values.

    For values whose stragglers all lie to one side. A median moves toward
    them; this stays inside the main cluster until they are the majority.
    """
    n = len(sorted_values)
    if n < 2:
        return (sorted_values[0] if n else 0.0), 0.0
    size = n // 2 + 1
    start = min(range(n - size + 1), key=lambda i: sorted_values[i + size - 1] - sorted_values[i])
    half = sorted_values[start : start + size]
    # The tightest half of a normal sample spans about 1.35 standard deviations.
    return _median(half), (half[-1] - half[0]) / 1.349


def review_strips(rows: list[HourRow], fit: PowerFit, strip_kw: float | None = None) -> dict[int, StripCheck]:
    """Check every heating hour's strip heat against the meter.

    ``strip_kw`` defaults to the fitted size. Returns hour start -> check,
    for each heating hour of a day complete enough to judge.

    This stays an estimate where it adds strip time: a clothes dryer run in a
    cold hour while the heat is on looks the same from here. Three things
    keep it honest. The thresholds keep small loads out. Strip time is only
    added at outdoor temperatures where strips are known to run. And an hour
    that uses far more than its strips explain is marked ``odd`` and kept
    out of the fit, so it cannot move the strip size. Where the review
    removes a flag it is on firm ground: energy that is not on the meter was
    not used.
    """
    return _review(rows, fit, strip_kw)[0]


def _review(
    rows: list[HourRow], fit: PowerFit, strip_kw: float | None = None
) -> tuple[dict[int, StripCheck], set[int]]:
    """The strip checks, and every hour to leave out of the next fit.

    The second value holds the hours, running or not, whose energy is far
    from what the fit and the household's routine expect. Hours with nothing
    running are included so that trimming does not favour either side of the
    comparison the fit makes.
    """
    strip_kw = strip_kw if strip_kw else fit.strip_kw
    has_strips = bool(strip_kw and strip_kw > 0)
    raw: dict[int, float] = {}
    by_day: dict[str, list[HourRow]] = defaultdict(list)
    for r in apply_shifts(rows, fit.shifts):
        if r.kwh is None or r.kwh < 0:
            continue
        by_day[r.day].append(r)
    for day in list(by_day):
        day_rows = by_day[day]
        zeros = sum(1 for r in day_rows if r.kwh == 0)
        if len(day_rows) < STRIP_INFER_MIN_HOURS or zeros > MAX_ZERO_HOURS:
            del by_day[day]
            continue
        kept = []
        for r in day_rows:
            value = _beyond(r, fit)
            if value is not None:
                raw[r.ts] = value
                kept.append(r)
        if len(kept) < STRIP_INFER_MIN_HOURS:
            del by_day[day]
            continue
        by_day[day] = kept
    days = sorted(by_day)
    if not days:
        return {}, set()

    ordinals = [_ordinal(day) for day in days]

    def safe_values(i: int, offsets: list[float]) -> list[float]:
        return [raw[r.ts] - offsets[r.hod] for r in by_day[days[i]] if _cannot_hide_strips(r)]

    def centre(i: int, offsets: list[float]) -> tuple[float, bool]:
        """(level of what the day used with no heat pump running, whether safe hours set it)."""
        values = safe_values(i, offsets)
        lo = hi = i
        for width in range(1, REVIEW_MAX_WINDOW_DAYS + 1):
            if len(values) >= REVIEW_MIN_SAFE_HOURS:
                break
            while lo > 0 and ordinals[i] - ordinals[lo - 1] <= width:
                lo -= 1
                values.extend(safe_values(lo, offsets))
            while hi < len(days) - 1 and ordinals[hi + 1] - ordinals[i] <= width:
                hi += 1
                values.extend(safe_values(hi, offsets))
        if len(values) >= REVIEW_MIN_SAFE_HOURS:
            return _median(sorted(values)), True
        return _shorth(sorted(raw[r.ts] - offsets[r.hod] for r in by_day[days[i]]))[0], False

    # The household's routine by hour of day: how far each hour usually sits
    # from its day's level. Hours that cannot hide strips say it best; an
    # hour of the day that never has enough of those uses every day's, where
    # strip mornings are stragglers again.
    safe_by_hod: list[list[float]] = [[] for _ in range(24)]
    all_by_hod: list[list[float]] = [[] for _ in range(24)]
    for i, day in enumerate(days):
        level, _ = centre(i, [0.0] * 24)
        for r in by_day[day]:
            all_by_hod[r.hod].append(raw[r.ts] - level)
            if _cannot_hide_strips(r):
                safe_by_hod[r.hod].append(raw[r.ts] - level)
    profile = [0.0] * 24
    for hod in range(24):
        if len(safe_by_hod[hod]) >= REVIEW_PROFILE_SAFE_MIN:
            profile[hod] = _median(sorted(safe_by_hod[hod]))
        elif len(all_by_hod[hod]) >= REVIEW_PROFILE_MIN:
            profile[hod] = _shorth(sorted(all_by_hod[hod]))[0]

    levels = [centre(i, profile) for i in range(len(days))]

    # How far a strip-free hour strays, pooled over the house's safe hours.
    strays: list[float] = []
    for i, (level, from_safe) in enumerate(levels):
        if from_safe:
            strays.extend(abs(v - level) for v in safe_values(i, profile))
    if len(strays) < REVIEW_MIN_NOISE_HOURS:
        # Nowhere mild enough: the tightest half of each day stands in.
        strays = []
        for i, day in enumerate(days):
            level = levels[i][0]
            near = sorted(abs(raw[r.ts] - profile[r.hod] - level) for r in by_day[day])
            strays.extend(near[: len(near) // 2 + 1])
        spread = _median(sorted(strays)) / 0.3186 if strays else 0.0
    else:
        spread = _median(sorted(strays)) / 0.6745
    out: dict[int, StripCheck] = {}
    if has_strips:
        assert strip_kw is not None
        out = _check_strips(days, by_day, raw, profile, [level for level, _ in levels], spread, strip_kw)

    # Every other hour far from what the fit and the routine expect.
    aside = {ts for ts, check in out.items() if check.odd}
    odd_at = max(REVIEW_ODD_KWH, REVIEW_NOISE_K * spread)
    for i, day in enumerate(days):
        level = levels[i][0]
        for r in by_day[day]:
            check = out.get(r.ts)
            if check is not None and check.strips > 0:
                continue
            if abs(raw[r.ts] - profile[r.hod] - level) >= odd_at:
                aside.add(r.ts)
                if check is not None:
                    check.odd = True
    return out, aside


def _check_strips(
    days: list[str],
    by_day: dict[str, list[HourRow]],
    raw: dict[int, float],
    profile: list[float],
    day_levels: list[float],
    spread: float,
    strip_kw: float,
) -> dict[int, StripCheck]:
    """Judge each heating hour's strip heat. See ``review_strips``."""
    threshold = max(REVIEW_MIN_SHARE * strip_kw, REVIEW_NOISE_K * spread)

    out: dict[int, StripCheck] = {}
    outdoor_at: dict[int, float | None] = {}
    for i, day in enumerate(days):
        heating = [r for r in by_day[day] if r.heat_h > 0]
        if not heating:
            continue
        level = day_levels[i]
        for r in heating:
            excess = raw[r.ts] - profile[r.hod] - level
            meter = min(r.heat_h, excess / strip_kw) if excess >= threshold else 0.0
            flagged = r.aux_h
            if flagged is None:
                verdict, strips = ("found" if meter > 0 else "clear"), meter
            elif r.aux_trusted:
                verdict, strips = "trusted", flagged
            elif flagged > 0 and REVIEW_REJECT_SHARE * flagged * strip_kw >= threshold:
                # Long enough a run that even half its energy would stand clear of the noise.
                if excess < REVIEW_REJECT_SHARE * flagged * strip_kw:
                    verdict, strips = "rejected", min(meter, flagged)
                else:
                    verdict, strips = "confirmed", flagged
            elif flagged > 0:
                verdict, strips = "unchecked", flagged
            elif excess >= max(threshold, REVIEW_MISSED_SHARE * strip_kw):
                verdict, strips = "missed", meter
            elif meter > 0:
                verdict, strips = "possible", 0.0
            else:
                verdict, strips = "clear", 0.0
            out[r.ts] = StripCheck(r.ts, r.day, flagged, round(meter, 3), round(excess, 3), verdict, round(strips, 3))
            outdoor_at[r.ts] = r.outdoor

    # A few flagged minutes at the edge of a run the meter threw out go with it.
    for check in out.values():
        if check.verdict != "unchecked":
            continue
        near = [out.get(check.ts - 3600), out.get(check.ts + 3600)]
        if any(n is not None and n.verdict == "rejected" for n in near) and not any(
            n is not None and n.verdict == "confirmed" for n in near
        ):
            check.verdict, check.strips = "rejected", 0.0

    # Strip time the meter would add has to fall where strips are known to
    # run. A big load in a mild hour is something else.
    warmest = _warmest_known_strips(out, outdoor_at)
    if warmest is not None:
        for check in out.values():
            outdoor = outdoor_at.get(check.ts)
            if check.verdict in ("missed", "found") and check.strips > 0 and outdoor is not None and outdoor > warmest:
                check.verdict, check.strips = "possible", 0.0

    # An hour with strips should use about what strips draw.
    odd_at = max(REVIEW_ODD_SHARE * strip_kw, REVIEW_NOISE_K * spread)
    for check in out.values():
        if check.strips <= 0:
            continue
        unexplained = check.excess_kwh - check.strips * strip_kw
        if abs(unexplained) >= odd_at:
            check.odd = True
            check.extra_kwh = round(max(0.0, unexplained), 3)
    return out


def _warmest_known_strips(checks: dict[int, StripCheck], outdoor_at: dict[int, float | None]) -> float | None:
    """The outdoor temperature nearly all known strip time ran below, plus a margin.

    Known means the thermostat's own count, or a flag the meter confirmed.
    None until there is enough of it.
    """
    known = sorted(
        (outdoor_at[c.ts], c.strips)
        for c in checks.values()
        if c.verdict in ("trusted", "confirmed") and c.strips > 0 and outdoor_at.get(c.ts) is not None
    )
    total = sum(h for _, h in known)
    if total < REVIEW_KNOWN_MIN_HOURS:
        return None
    seen = 0.0
    for outdoor, hours in known:
        seen += hours
        if seen >= REVIEW_KNOWN_SHARE * total:
            return outdoor + REVIEW_KNOWN_MARGIN_F
    return known[-1][0] + REVIEW_KNOWN_MARGIN_F


def infer_strip_hours(rows: list[HourRow], fit: PowerFit, strip_kw: float | None = None) -> dict[int, float]:
    """Strip heat in the hours whose ``aux_h`` is None, estimated from the meter.

    For homes with no strip-heat signal, or hours when the signal was down.
    Returns hour start -> strip hours, with an entry (possibly 0.0) for
    every unseen hour it could judge. See ``review_strips``.
    """
    return {ts: c.strips for ts, c in review_strips(rows, fit, strip_kw).items() if c.flagged is None}


def strip_labels(review: dict[int, StripCheck]) -> dict[int, float]:
    """Hour start -> strip hours, for the hours where the review changes or supplies the label."""
    return {ts: c.strips for ts, c in review.items() if c.flagged is None or c.verdict in ("rejected", "missed")}


def with_strip_labels(rows: list[HourRow], labels: dict[int, float]) -> list[HourRow]:
    """Rows with the reviewed strip hours in place of the signal's."""
    if not labels:
        return rows
    return [
        HourRow(
            r.ts, r.day, r.hod, r.kwh, r.heat_h, r.cool_h, min(r.heat_h, labels[r.ts]), r.outdoor, r.side, r.aux_trusted
        )
        if r.ts in labels
        else r
        for r in rows
    ]


def review_days(
    rows: list[HourRow], fit: PowerFit, review: dict[int, StripCheck], strip_kw: float | None = None
) -> list[dict]:
    """One line per metered day: where the house's energy went, and what the review changed.

    ``kwh`` is the whole house. ``heat_pump`` is the compressor at its fitted
    draw, ``strips`` the strip heat left standing after the review, ``other``
    the rest. ``flagged_h`` is what the signal reported; ``rejected_h`` was
    thrown out, ``added_h`` was found by the meter, ``possible_h`` is excess
    the meter saw but did not count as strips, and ``extra`` is the kWh in
    strip hours beyond what the strips explain.
    """
    strip_kw = strip_kw if strip_kw else fit.strip_kw
    by_day: dict[str, list[HourRow]] = defaultdict(list)
    for r in apply_shifts(rows, fit.shifts):
        if r.kwh is not None and r.kwh >= 0:
            by_day[r.day].append(r)
    out: list[dict] = []
    for day in sorted(by_day):
        day_rows = by_day[day]
        if len(day_rows) < MIN_DAY_HOURS or sum(1 for r in day_rows if r.kwh == 0) > MAX_ZERO_HOURS:
            continue
        total = sum(r.kwh or 0.0 for r in day_rows)
        compressor = strips_h = flagged = rejected = added = possible = extra = 0.0
        heat_h = cool_h = 0.0
        temps: list[float] = []
        for r in day_rows:
            if r.outdoor is not None:
                temps.append(r.outdoor)
            for mode, hours in (("heat", r.heat_h), ("cool", r.cool_h)):
                if hours > 0:
                    watts = fit.watts(mode, r.outdoor) if r.outdoor is not None else None
                    watts = watts if watts is not None else fit.watts(mode, None)
                    compressor += hours * (watts or 0.0) / 1000.0
            heat_h += r.heat_h
            cool_h += r.cool_h
            check = review.get(r.ts)
            was = r.aux_h or 0.0
            flagged += was
            if check is None:
                strips_h += was
                continue
            strips_h += check.strips
            extra += check.extra_kwh
            if check.verdict == "rejected":
                rejected += max(0.0, was - check.strips)
            elif check.verdict in ("missed", "found"):
                added += check.strips
            elif check.verdict == "possible":
                possible += check.meter
        strips_kwh = strips_h * strip_kw if strip_kw else 0.0
        out.append(
            {
                "d": day,
                "kwh": round(total, 1),
                "heat_pump": round(compressor, 1),
                "strips": round(strips_kwh, 1),
                "other": round(total - compressor - strips_kwh, 1),
                "out": round(sum(temps) / len(temps), 1) if temps else None,
                "heat_h": round(heat_h, 2),
                "cool_h": round(cool_h, 2),
                "strips_h": round(strips_h, 2),
                "flagged_h": round(flagged, 2),
                "rejected_h": round(rejected, 2),
                "added_h": round(added, 2),
                "possible_h": round(possible, 2),
                "extra": round(extra, 1),
            }
        )
    return out


def _same_labels(a: dict[int, float], b: dict[int, float], within: float = 0.01) -> bool:
    return a.keys() == b.keys() and all(abs(a[ts] - b[ts]) <= within for ts in a)


def fit_and_review(
    rows: list[HourRow], labels: dict[int, float] | None = None, strip_kw: float | None = None
) -> tuple[PowerFit | None, dict[int, float], list[dict]]:
    """Fit, let the meter review the hours, and fit again on what it found.

    The review corrects strip hours and sets aside hours that do not match
    what the fit knows (a dryer running over the strips, say); the fit is
    then made again without them, and the two repeat until they agree.

    ``rows`` carry the strip hours as the signals reported them. ``labels``
    are the last review's corrections, so the first fit already stands on
    them. ``strip_kw`` is the configured size, used until one is fitted.
    Returns the fit, the corrections now in force and the daily summary.
    """
    labels = dict(labels or {})
    fit = fit_power(with_strip_labels(rows, labels))
    if fit is None and labels:
        fit = fit_power(rows)
    if fit is None:
        return None, labels, []
    fresh, aside = labels, set()
    review: dict[int, StripCheck] = {}
    for _ in range(REVIEW_PASSES):
        review, odd = _review(rows, fit, fit.strip_kw or strip_kw)
        found = strip_labels(review)
        if _same_labels(found, fresh):
            found = fresh  # a hair's difference is the fit's rounding, not news
        if found == fresh and odd == aside:
            break
        fresh, aside = found, odd
        refit = fit_power(with_strip_labels(rows, fresh), leave_out=aside)
        if refit is None:
            break
        fit = refit
    # Strip hours the meter supplied were sized with ``size`` in the first
    # place, so a strip size fitted mostly on them only repeats it back.
    unseen = {r.ts for r in rows if r.aux_h is None}
    supplied = sum(h for ts, h in fresh.items() if ts in unseen)
    if fit.strip_kw is not None and supplied > 0.5 * fit.strip_hours:
        fit.strip_kw = fit.strip_se = None
    size = fit.strip_kw or strip_kw
    return fit, fresh, review_days(rows, fit, review, size)
