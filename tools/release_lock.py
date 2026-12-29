#!/usr/bin/env python3
"""Refuse a version until GitHub's checks have passed on that exact commit.

    python3 tools/release_lock.py            # the commit checked out here
    python3 tools/release_lock.py v0.16.0    # any commit, branch or tag
    python3 tools/release_lock.py --wait     # wait for checks still running

Every check named in REQUIRED has to have run on the commit and passed. One
that failed, never started or is still running refuses it, and so does not
being able to ask GitHub. Reads GitHub's public interface; no login needed.

Exit status: 0 every check passed, 1 refused.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

REPOSITORY = "negative-video/heat-pump-optimizer"
# The jobs in .github/workflows. tests/test_release_gate.py keeps the two in step.
REQUIRED = (
    "lint",
    "test (3.12)",
    "test (3.13)",
    "test-house (America/New_York)",
    "test-house (Asia/Tokyo)",
    "test-house (Europe/Berlin)",
    "test-house-alarm",
    "test-house-upgrade",
    "validate-custom",
    "validate-hacs",
    "validate-hassfest",
)
# GitHub allows 60 questions an hour without a login.
WAIT_STEP_S = 75
WAIT_LIMIT_S = 45 * 60


def verdict(runs: list[dict]) -> tuple[dict[str, str], bool]:
    """``(problems by check, whether waiting could still help)`` for a commit's check runs."""
    problems: dict[str, str] = {}
    pending = False
    for name in REQUIRED:
        mine = [r for r in runs if r.get("name") == name and (r.get("app") or {}).get("slug") == "github-actions"]
        if not mine:
            problems[name] = "has not run on this commit"
            pending = True
            continue
        # A check that was run again counts by its latest run.
        latest = max(mine, key=lambda r: (r.get("started_at") or "", r.get("id") or 0))
        if latest.get("status") != "completed":
            problems[name] = "is still running"
            pending = True
        elif latest.get("conclusion") != "success":
            problems[name] = f"ended in {latest.get('conclusion')}"
    failed = any("ended in" in why for why in problems.values())
    return problems, pending and not failed


def fetch_runs(sha: str) -> list[dict]:
    url = f"https://api.github.com/repos/{REPOSITORY}/commits/{sha}/check-runs?per_page=100"
    request = Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "release-lock"})
    with urlopen(request, timeout=30) as response:
        return json.loads(response.read())["check_runs"]


def commit_of(ref: str, repo: Path) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() or None


def check(ref: str, repo: Path, *, wait: bool = False) -> int:
    sha = commit_of(ref, repo)
    if sha is None:
        print(f"Release lock: there is no commit called {ref}")
        return 1
    deadline = time.monotonic() + WAIT_LIMIT_S
    while True:
        try:
            problems, pending = verdict(fetch_runs(sha))
        except Exception as err:  # noqa: BLE001 - not knowing is a refusal
            problems, pending = {"GitHub": f"could not be asked ({err})"}, True
        if not problems:
            print(f"Release lock: all {len(REQUIRED)} checks passed on {sha[:7]}")
            return 0
        if not (wait and pending and time.monotonic() < deadline):
            break
        time.sleep(WAIT_STEP_S)
    print(f"Release lock: {sha[:7]} cannot be released")
    for name, why in problems.items():
        print(f"  {name} {why}")
    if pending:
        print("Push the commit to a branch other than main, then run: python3 tools/release_lock.py --wait")
    return 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("ref", nargs="?", default="HEAD", help="the commit, branch or tag (default: HEAD)")
    parser.add_argument("--wait", action="store_true", help="wait for checks that have not finished")
    parser.add_argument("--repo", type=Path, default=Path.cwd(), help="the checkout to look the commit up in")
    args = parser.parse_args()
    return check(args.ref, args.repo, wait=args.wait)


if __name__ == "__main__":
    sys.exit(main())
