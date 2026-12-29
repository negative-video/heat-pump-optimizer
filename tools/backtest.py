#!/usr/bin/env python3
"""Does this checkout predict the real house at least as well as the released version?

Passing tests say the code does what was meant. They do not say that what was
meant is better: giving every day of the week its own schedule was the obvious
fix for an early Friday, passed its tests, and predicted 20 months of a real
thermostat worse than what it replaced. This runs both versions over that
history and fails when the checkout is worse.

Usage:
    python3 tools/backtest.py                    # this checkout against origin/main
    python3 tools/backtest.py --repo PATH --against REF

The history is Beestat exports in docs/internal/, which are private and stay on
the owner's computer. Exit status: 0 no worse, 1 worse, 2 no history here.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
HISTORY = "Beestat*.csv"
# Worse by less than this share is not told apart from chance.
SLACK = 0.03
RECENT_DAYS = 90
SCORES = {
    "schedule": "thermostat setpoint wrong, minutes a day",
    "schedule_recent": f"the same, last {RECENT_DAYS} days",
    "twin_daily_error": "heat pump energy a day, share off",
    "twin_gain": "heat pump energy in all, share off",
    "twin_indoor": "indoor temperature, F off",
}


def score(repo: Path, files: list[str]) -> dict[str, float]:
    """The scores of the code in ``repo``, lower is better. Runs in a process of its own."""
    sys.path[:0] = [str(repo), str(repo / "tests")]
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo

    import conftest  # noqa: F401  (stands in for Home Assistant)

    from custom_components.heatpump_optimizer.engine import twin
    from custom_components.heatpump_optimizer.engine.thermostat_schedule import expected_entries
    from custom_components.heatpump_optimizer.learning.twin_ledger import TwinLedger, accuracy

    tz = ZoneInfo("America/New_York")
    by_date = {}
    for name in files:
        with open(name, newline="", encoding="utf-8") as handle:
            by_date.update({d.date: d for d in twin.parse_beestat_csv(handle, tz) if d.setpoints})
    days = [by_date[d] for d in sorted(by_date)]

    wrong = []
    for i, day in enumerate(days):
        before = days[max(0, i - 60) : i]
        if len(before) < 14:
            continue
        # A forecast made as the day begins, from what the thermostat did before it.
        start = datetime.fromisoformat(day.start_utc)
        first = twin.row_at(day.setpoints, 0)
        entries = expected_entries(before, start, start + timedelta(minutes=day.minutes), tz, tuple(first[1:4]))
        real = twin.schedule_entries(day.setpoints, start, day.minutes)
        off = 0
        for minute in range(7, day.minutes, 15):
            when = start + timedelta(minutes=minute)
            a, b = (next((e for e in side if e.start_time <= when < e.end_time), None) for side in (entries, real))
            off += 15 * bool(a and b and a.mode == b.mode and abs(a.target_temp - b.target_temp) >= 0.5)
        wrong.append(off)

    ledger = TwinLedger(tz, 40.0, -83.0)  # the test house's: the real one stays private
    ledger.add_imported(days)
    found = accuracy([r for r in ledger.records.values() if r.get("simulated")])
    return {
        "schedule": sum(wrong) / len(wrong),
        "schedule_recent": sum(wrong[-RECENT_DAYS:]) / len(wrong[-RECENT_DAYS:]),
        "twin_daily_error": found["daily_error"],
        "twin_gain": abs(found["gain"] - 1.0),
        "twin_indoor": found["indoor_mae"],
    }


def worse(released: dict[str, float], checkout: dict[str, float]) -> list[str]:
    """The scores on which the checkout does worse than the released version."""
    found = []
    for name, label in SCORES.items():
        was, now = released[name], checkout[name]
        # A total that is right to within the slack is right.
        if now > was * (1 + SLACK) and not (name == "twin_gain" and now <= SLACK):
            found.append(f"{label}: {now:.3g}, released version {was:.3g}")
    return found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--repo", type=Path, default=REPO, help="checkout to judge (default: this one)")
    parser.add_argument("--against", default="origin/main", help="the version to beat (default: the released one)")
    parser.add_argument("--history", type=Path, default=REPO / "docs" / "internal", help="folder with the exports")
    parser.add_argument("--score", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    files = sorted(str(p) for p in args.history.resolve().glob(HISTORY))
    if not files:
        print("no thermostat history on this computer, nothing to compare")
        return 2
    if args.score:
        print(json.dumps(score(args.repo.resolve(), files)))
        return 0

    def run(repo: Path) -> dict[str, float]:
        command = [sys.executable, __file__, "--score", "--repo", str(repo), "--history", str(args.history)]
        done = subprocess.run(command, capture_output=True, text=True)
        if done.returncode:
            raise SystemExit(f"could not score {repo}:\n{done.stderr[-1500:]}")
        return json.loads(done.stdout.splitlines()[-1])

    with tempfile.TemporaryDirectory() as folder:
        archive = subprocess.run(
            ["git", "-C", str(args.repo), "archive", args.against], capture_output=True, check=True
        ).stdout
        subprocess.run(["tar", "-x", "-C", folder], input=archive, check=True)
        released = run(Path(folder))
    checkout = run(args.repo.resolve())
    for name, label in SCORES.items():
        print(f"  {label}: {checkout[name]:.3g} (released {released[name]:.3g})")
    problems = worse(released, checkout)
    if problems:
        print("FAIL: worse than the released version on real history")
        for problem in problems:
            print("  " + problem)
        return 1
    print("PASS: no worse than the released version on real history")
    return 0


if __name__ == "__main__":
    sys.exit(main())
