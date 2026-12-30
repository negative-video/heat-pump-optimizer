---
name: release
description: Full pre-release validation, version bump, tag, and push
disable-model-invocation: true
argument-hint: [patch|minor|major|x.y.z]
---

# Release Workflow for Heat Pump Optimizer

Execute the following release workflow. The user may provide a version bump type
(patch/minor/major) or an explicit version string like "0.2.0". Default to patch
if no argument is given.

IMPORTANT: Use `python3` for all commands, never bare `python`.

## Step 1: Pre-flight Validation
Run `python3 tools/validate.py` and show the output. If any check FAILS, STOP
and report the issue. Do not proceed until all checks pass.

## Step 2: Full Test Suite
Run `python3 -m pytest tests/ -x -q --tb=short`. If any test fails, STOP and
report the failure with details. Do not proceed.

## Step 2b: Real-History and Live-Forecast Checks
These need private files that only the owner's computer has. Where they can run,
run all three and STOP on a failure:
- `python3 tools/replay_check.py` pulls the last ten days of the house's
  recorder history and runs the integration's real history replay on it. It
  fails when the model that comes out is not physical. v0.6.0 passed every
  test and failed this.
- `python3 tools/backtest.py` fails when this version predicts the owner's
  history worse than the released one, the published forecast included. It
  takes about three minutes.
- `python3 tools/forecast_sanity.py` checks the model the live install has
  now, and its published forecast.

## Step 3: Check Working Tree
Run `git status`. If there are uncommitted changes, STOP and ask the user
whether to include them in the release commit or abort.

## Step 4: Determine New Version
Read the current version from `custom_components/heatpump_optimizer/const.py`.
Calculate the new version based on the user's argument ($ARGUMENTS):
- **patch**: increment third number (0.1.29 -> 0.1.30)
- **minor**: increment second number, reset third (0.1.29 -> 0.2.0)
- **major**: increment first number, reset others (0.1.29 -> 1.0.0)
- **explicit**: use the version string as provided (e.g., "0.2.0")

Show the user: "Current version: X.Y.Z -> New version: A.B.C" and ask for
confirmation before proceeding.

## Step 5: Update Version Files
Update BOTH files:
1. `custom_components/heatpump_optimizer/const.py` — change `VERSION = "old"` to `VERSION = "new"`
2. `custom_components/heatpump_optimizer/manifest.json` — change `"version": "old"` to `"version": "new"`

## Step 6: Re-validate
Run `python3 tools/validate.py` again to confirm the version bump was applied
correctly to both files. If it fails, STOP.

## Step 7: Ask User to Confirm Commit
Show the user a summary of what will be committed and tagged. Ask for explicit
confirmation before proceeding. Do NOT commit or push without their approval.

## Step 8: Commit on a Release Branch and Let GitHub Check It
HACS offers whatever is on `main` to homes at once, so nothing goes there
before GitHub's checks have passed on that exact commit. Ask before this push:
"Ready to push vA.B.C to a release branch for GitHub to check. Proceed?"
```
git switch -c release-A.B.C
git add custom_components/heatpump_optimizer/const.py custom_components/heatpump_optimizer/manifest.json
git commit -m "Bump version to A.B.C"
git push -u origin release-A.B.C
```
Then wait, in the background (15 to 25 minutes):
```
python3 tools/release_lock.py --wait
```
If a check failed, STOP and report it. Fix it on the branch, push, and wait
again. Never move on without a pass, and never work around the lock.

## Step 9: Tag
On its own, not in the same command as a commit. The hook asks the lock again
and runs the full test suite and the history replay on this commit.
```
git tag vA.B.C
```

## Step 10: Ask User to Confirm Release
Tell the user: "GitHub's checks passed. Ready to push vA.B.C to main, where
HACS offers it as an update. Proceed?" Do NOT push without explicit approval.

## Step 11: Release
`main` has to move to the commit that was checked, so fast-forward only. If
that is refused, main has something the branch does not: rebase the branch,
and go back to step 8.
```
git switch main
git merge --ff-only release-A.B.C
git push --atomic origin main vA.B.C
```

## Step 12: Verify
Run `git log --oneline -3` and `git for-each-ref refs/tags --sort=-creatordate --count=5`.
Delete the release branch here and on GitHub.
Report: "Released vA.B.C successfully."
