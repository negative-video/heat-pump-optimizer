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

# Outdoor bin edges, F. Heating bins: <15, 15-25, ... 55+. Cooling: <75 ... 90+.
HEAT_EDGES: tuple[float, ...] = (15.0, 25.0, 35.0, 45.0, 55.0)
COOL_EDGES: tuple[float, ...] = (75.0, 80.0, 85.0, 90.0)

# A bin with less runtime than this is fitted together with its neighbour.
MIN_BIN_HOURS = 20.0
# Strip heat and side loads need this many hours on before they get a term.
MIN_STRIP_HOURS = 5.0
MIN_SIDE_HOURS = 10.0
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
        b = bins[bisect_right(edges, outdoor)]
        return b.kw * 1000.0 if b.kw is not None else None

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
        out.append(HourRow(r.ts, r.day, r.hod, kwh, r.heat_h, r.cool_h, r.aux_h, r.outdoor, r.side))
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


def fit_power(rows: list[HourRow], *, find_meter_shift: bool = True) -> PowerFit | None:
    """Fit compressor draw by outdoor bin, strip draw and side loads.

    None when there is too little to go on.
    """
    shifts: dict[str, int] = {}
    if find_meter_shift:
        shifts = find_shifts(rows)
        rows = apply_shifts(rows, shifts)
    rows = clean_days(rows)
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
    if not columns:
        return None

    weights = [1.0] * len(rows)
    result = None
    residuals: list[float] = []
    for _ in range(ROBUST_PASSES + 1):
        result = _weighted_ls(columns, y, weights)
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


# ── Strip hours nobody saw, from the meter ───────────────────────────

# Smaller excesses than this share of the strip size are not called strips:
# a kettle, a hair dryer and the fit's own noise all live down there.
STRIP_INFER_MIN_SHARE = 0.35
# The excess must also stand this many robust standard deviations clear of
# the day's other hours.
STRIP_INFER_NOISE_K = 3.0
# A day needs this many hours on record to set its baseline.
STRIP_INFER_MIN_HOURS = 12


def infer_strip_hours(rows: list[HourRow], fit: PowerFit, strip_kw: float | None = None) -> dict[int, float]:
    """Estimate strip heat in the hours whose ``aux_h`` is None, from the meter.

    For homes with no strip-heat signal, or hours when the signal was down.
    Each day's baseline is the median of what its hours used beyond the
    fitted compressor and side loads. An unseen hour that used clearly
    more than baseline plus compressor is credited with strip time: the
    excess over the strip size, never more than the compressor heated for.

    This is an estimate and stays one. A clothes dryer run in a cold hour
    while the heat is on looks the same from here; the thresholds keep small
    loads out, not large ones. ``strip_kw`` defaults to the fitted size.

    Returns hour start -> strip hours, with an entry (possibly 0.0) for
    every unseen hour it could judge.
    """
    strip_kw = strip_kw if strip_kw else fit.strip_kw
    if not strip_kw or strip_kw <= 0:
        return {}
    rows = apply_shifts(rows, fit.shifts)

    def beyond(r: HourRow, strips: float) -> float | None:
        """kWh the hour used beyond what the fit explains, given its strip hours."""
        if r.kwh is None:
            return None
        used = r.kwh - strips * strip_kw
        for mode, hours in (("heat", r.heat_h), ("cool", r.cool_h)):
            if hours > 0:
                watts = fit.watts(mode, r.outdoor) if r.outdoor is not None else None
                watts = watts if watts is not None else fit.watts(mode, None)
                if watts is None:
                    return None
                used -= hours * watts / 1000.0
        for name, hours in r.side.items():
            kw = (fit.side.get(name) or {}).get("kw")
            if kw:
                used -= hours * kw
        return used

    by_day: dict[str, list[HourRow]] = defaultdict(list)
    for r in rows:
        by_day[r.day].append(r)

    out: dict[int, float] = {}
    for day_rows in by_day.values():
        unseen = [r for r in day_rows if r.aux_h is None and r.heat_h > 0]
        if not unseen:
            continue
        # Every hour of the day sets the baseline, the unseen ones counted as
        # strip-free. In a cold spell there may be no other kind, and strip
        # hours are few enough that the median does not notice them.
        known = sorted(v for v in (beyond(r, r.aux_h or 0.0) for r in day_rows) if v is not None)
        if len(known) < STRIP_INFER_MIN_HOURS:
            continue
        baseline = known[len(known) // 2]
        spread = sorted(abs(v - baseline) for v in known)[len(known) // 2] / 0.6745
        threshold = max(STRIP_INFER_MIN_SHARE * strip_kw, STRIP_INFER_NOISE_K * spread)
        for r in unseen:
            raw = beyond(r, 0.0)
            if raw is None:
                continue
            excess = raw - baseline
            out[r.ts] = round(min(r.heat_h, excess / strip_kw), 3) if excess >= threshold else 0.0
    return out
