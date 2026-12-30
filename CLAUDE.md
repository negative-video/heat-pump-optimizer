# Heat Pump Optimizer — Development Rules

## Python Command
ALWAYS use `python3`, never bare `python`. macOS may not have `python` on PATH.

## Version Management
Two files must stay in sync — ALWAYS update both when bumping:
- `custom_components/heatpump_optimizer/const.py` line 4: `VERSION = "x.y.z"`
- `custom_components/heatpump_optimizer/manifest.json`: `"version": "x.y.z"`

Panel.js cache bust uses VERSION automatically via `__init__.py`.

## Translation Sync
`strings.json` and `translations/en.json` must have identical content.
After editing `strings.json`, ALWAYS copy it to `translations/en.json`.

## Config Flow Migration
`config_flow.py` `VERSION = N` requires migration handlers in `__init__.py`
`async_migrate_entry()` for all versions 1..N-1. When bumping `config_flow.py`
VERSION, add a migration block.

## Testing
- Run `python3 -m pytest tests/ -x -q` before committing
- Run `python3 tools/validate.py` for structural checks (versions, translations, imports)
- About 2,200 tests run in ~2 minutes — always run the full suite, never skip failures

## Lessons, and what holds them
A mistake found once gets a check that fails on the old code, in the same change as its
fix: a test, a guard in `tests/test_guards.py`, or a check in `tests_ha/`. Run it on the
old code and see it fail. A note is only for what a check cannot hold.

- **Better is measured, not argued.** A change to what is learned or predicted has to
  beat the released version on real history: `python3 tools/backtest.py`. Look at the
  days it got worse, not only the average. The tag hook runs it.
- **A forecast miss has a cause.** Read `docs/dev/house-physics.md` before changing the
  house model or the simulated thermostat: what was measured, and how to measure it.
- **Every home updates from an older version.** `test-house-upgrade` updates a lived-in
  house and compares what was learned before and after.
- **With control off, the plan is not what happens.** Anything published about now or
  next asks who is in charge first (`_target_setpoint`, `_describe_next_action`,
  `_published_phase`).
- **A job that changes the twin ledger holds `_twin_job()`** for the whole of it.
- **Nothing fails or drops stored data quietly.** Use `note_fault` from `faults.py`.
- **Fixed means seen working.** Say what ran where. Passing tests is not the live house.

## Import Rules
- `coordinator.py` imports all 44+ modules — it is the import bottleneck
- Every new `.py` module must be importable via the coordinator chain
- Use relative imports (`from .xxx import`) within the integration

## Release Process
Use the `/release` command. Never manually push tags without running full validation.
The automated hooks run `tools/validate.py` before every commit. Before every tag they
also run the release lock, pytest, the history replay and the backtest. Do not bypass them.

HACS offers `main` to homes as soon as it moves, so changes go to a branch first.
`tools/release_lock.py` refuses a commit until every GitHub check has passed on it, and
`.githooks/pre-push` asks it before a push to `main` or of a version tag. Turn that on
once per clone: `git config core.hooksPath .githooks`.

`tests_ha/` is the test house: GitHub runs the integration in a real Home Assistant with
made-up devices. It has to run the Home Assistant version the live house runs
(`tests_ha/requirements.txt`). A new feature needs a check there that fails when the
feature never gets a real value. The repository is public: no real history, addresses,
names or passwords in it.

Tests use synthetic history. Before a release that touches learning, sensors or
forecasting, also run the local checks. The first two are gitignored and need `tools/.env`:
- `python3 tools/replay_check.py` — replays the house's real recorder history through
  this checkout and fails on an unphysical model. The tag hook runs it when it exists.
- `python3 tools/forecast_sanity.py` — checks the live model and its published forecast.
- `python3 tools/backtest.py` — fails when this checkout predicts the history in
  `docs/internal/` (private, local only) worse than the released version: the thermostat's
  schedule, the twin, and the forecast the panel shows, through the real coordinator
  (`tools/forecast_backtest.py`). The tag hook runs it. A new learner the forecast uses has
  to be fed in `House.cycle` there, or its effect is not scored.

## Architecture
- 44+ Python modules across 5 packages: `adapters/`, `controllers/`, `engine/`, `learning/`, root
- All tests mock HA via `conftest.py` — pytest runs without Home Assistant installed
- Frontend: `frontend/panel.js` — custom web component registered as sidebar panel

## Dashboard Rules
The panel shows the owner their house. It does not ask for blind trust, and it
does not make them read the software's homework. Apply these to every card.

- **House or software?** A fact about the house (power draw by outdoor
  temperature, heating hours, time constant, cost of a degree) is the product:
  show it, as a chart where it has a shape. A fact about the model (bias,
  forecast error, twin error, sample counts, audit tables) goes one click down,
  in that tab's "How we know" drawer.
- **Evidence rides with the claim.** A modeled figure carries one plain line
  saying how well it is checked ("the twin is within 10% of your meter over 19
  days"). The proof stays reachable; it is never the headline.
- **Nothing to say, nothing shown.** A card whose answer is "within noise",
  "not enough data" or all zeros is left out, or moved to the drawer, until it
  has a result. A result smaller than the model's own error reads "too small to
  tell yet", never as a number.
- **Say it once.** A figure appears in one place. No tile repeating a chart
  footer, no tab repeating another tab.
- **One unit per figure.** Money when a rate is set, otherwise kWh. The other
  units live in the drawer.
- **Tables are for the drawer.** If the main view needs more than a handful of
  rows, it wants a chart or a filter (only mornings a warm-up ran).
- **Finished setup shrinks.** Progress that is done collapses to a line.

After a panel change, render it against the live payload and read every tab,
not only the tests.
