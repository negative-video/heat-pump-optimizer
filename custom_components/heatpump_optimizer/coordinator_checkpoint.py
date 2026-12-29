"""Checkpoints on the coordinator: apply one to the learners, take one back, report it.

See learning/checkpoints.py for what a checkpoint is. Applying one:

* keeps what was known of the house (``_house_facts``) and the learners
  themselves, so the checkpoint can be taken back;
* starts the thermal model again, since drift and response are undated sums
  that cannot be split at a date;
* starts a new era in the twin, which keeps the old house's model to run
  beside the new one;
* points the dated records (energy days, runtime days, power hours) at the
  new era without deleting anything;
* keeps every history replay from reaching back past the change.
"""

from __future__ import annotations

import copy
import logging
from datetime import date, datetime, time
from typing import Any

from homeassistant.util import dt as dt_util

from .learning.aux_heat_learner import AuxHeatLearner
from .learning.checkpoints import CROSS_MIN_DAYS, Checkpoint, CheckpointLog, compare_facts, degree_day_change
from .learning.energy_baseline import MIN_BASELINE_DAYS, SOURCE_MEASURED
from .learning.performance_profiler import PerformanceProfiler
from .learning.power_fit import PowerFit
from .learning.strip_signal import DuctStripDetector

_LOGGER = logging.getLogger(__name__)

_CHART_MODES = ("resist", "heat_1", "cool_1")
# The house's own figures are compared once the new model has this many days
# and this share of the old model's coverage.
FACT_MIN_DAYS = 14
FACT_MIN_SHARE = 0.9
_METER_FACTS = {"kwh_per_hdd": "heat", "kwh_per_cdd": "cool"}
_EQUIPMENT_FACTS = ("heat_kw", "cool_kw", "strip_kw", "aux_threshold")


class CheckpointMixin:
    """Checkpoint handling for the coordinator."""

    def _init_checkpoints(self) -> None:
        self.checkpoints = CheckpointLog()

    # -- history replays stop at the change --------------------------------

    def _history_days(self, days: float) -> float:
        """How far back a history replay may reach: never past the current era's first day."""
        start = self.checkpoints.era_start if getattr(self, "checkpoints", None) is not None else None
        if start is None:
            return days
        midnight = datetime.combine(date.fromisoformat(start), time.min, tzinfo=dt_util.now().tzinfo)
        since = (dt_util.now() - midnight).total_seconds() / 86400.0
        return max(0.0, min(float(days), since))

    # -- what is known of the house right now ------------------------------

    def _house_facts(self) -> dict[str, Any]:
        """The house's own figures as learned today, for a before-and-after comparison."""
        facts: dict[str, Any] = {"confidence": None, "chart": {}, "power": {}}
        try:
            facts["confidence"] = round(self.profiler.confidence(), 3)
            facts["time_constant_h"] = self._thermal_profile().as_dict().get("time_constant_hours")
            chart = self._build_profiler_chart_data()
            facts["chart"] = {
                mode: {"trendline": chart[mode].get("trendline"), "temp_range": chart[mode].get("temp_range")}
                for mode in _CHART_MODES
                if chart.get(mode)
            }
        except Exception:  # noqa: BLE001 - a fact that cannot be read is left out
            _LOGGER.warning("House facts: thermal model unreadable", exc_info=True)
        learner = getattr(self, "aux_heat_learner", None)
        if learner is not None and learner.is_learned:
            facts["aux_threshold"] = round(learner.threshold_f, 1)
        try:
            fit = self.energy_baseline.fit()
            if fit.source == SOURCE_MEASURED:
                if fit.heating_days >= MIN_BASELINE_DAYS:
                    facts["kwh_per_hdd"] = round(fit.kwh_per_hdd, 3)
                if fit.cooling_days >= MIN_BASELINE_DAYS:
                    facts["kwh_per_cdd"] = round(fit.kwh_per_cdd, 3)
        except Exception:  # noqa: BLE001
            _LOGGER.warning("House facts: energy baseline unreadable", exc_info=True)
        power = getattr(self, "power_fit", None)
        if power is not None:
            facts["power"] = {
                "heat": {str(k): v for k, v in power.table("heat").items()},
                "cool": {str(k): v for k, v in power.table("cool").items()},
                "strip_kw": power.strip_kw,
            }
        return facts

    # -- apply ---------------------------------------------------------------

    def _point_records_at(self, era_start: str | None, power_era: str | None, drop_scores: bool) -> None:
        """Tell the dated stores which day the current house began."""
        self.energy_baseline.set_era(era_start)
        self.dashboard_archive.start_era(era_start, drop_scores=drop_scores)
        self.power_hours.set_era(power_era)

    def _fresh_thermal_model(self) -> None:
        """Start drift and response again, as a new install would."""
        self.profiler = PerformanceProfiler()
        self._confidence_threshold_reached = False
        self._last_model_alert = False
        self._last_profiler_status = "pending"
        self._history_bootstrap_completed = False
        self._history_bootstrap_result = None
        self._bootstrap_retry_count = 0
        if getattr(self, "_bootstrap_retry_unsub", None) is not None:
            self._bootstrap_retry_unsub()
            self._bootstrap_retry_unsub = None

    async def async_add_checkpoint(
        self,
        kind: str,
        label: str = "",
        day: str | None = None,
        work_days: int = 0,
        note: str = "",
    ) -> dict[str, Any]:
        """Record that the house or its equipment changed, and start learning it again.

        Raises ``CheckpointError`` when the checkpoint cannot be recorded;
        nothing has been touched in that case.
        """
        today = dt_util.now().date().isoformat()
        day = day or today
        self.checkpoints.check(day, kind, work_days, today)

        previous = self.checkpoints.latest
        ledger = self.twin_ledger
        old_model = self._get_active_model()  # before the thermal model starts again
        restore = {
            "strip_estimates": dict(self.strip_estimates),
            "power_review": list(self.power_review),
            "profiler": self.profiler.to_dict(),
            "aux_heat_learner": self.aux_heat_learner.to_dict(),
            "duct_strip_detector": self.duct_strip_detector.to_dict(),
            "power_fit": self.power_fit.to_dict() if getattr(self, "power_fit", None) is not None else None,
            "power_era": self.power_hours.era_start,
            # Forecast scores are dropped at a checkpoint; undo brings them back.
            "scores": list(self.dashboard_archive._samples),
            "twin": {
                # Runs of the days since the change, as they stand now.
                "records": copy.deepcopy({d: r for d, r in ledger.records.items() if d >= day}),
                "era_start": ledger.era_start,
                "era_checkpoint": ledger.era_checkpoint,
                "watts_frozen_before": ledger.watts_frozen_before,
                "prior": ledger.prior,
                "prior_fit": ledger.prior_fit.to_dict() if ledger.prior_fit is not None else None,
            },
        }
        cp = self.checkpoints.add(
            day,
            kind,
            label,
            today=today,
            work_days=work_days,
            note=note,
            created=dt_util.utcnow().isoformat(),
            before=self._house_facts(),
            restore=restore,
        )
        cp.window_closed = cp.era_start <= today
        _LOGGER.warning("Checkpoint %s (%s, %s): relearning the house from %s", cp.id, cp.kind, cp.label, cp.era_start)

        # The thermal model: undated sums, so it starts again.
        self._fresh_thermal_model()

        # When backup heat comes on depends on the house and the equipment
        # both. What the compressor draws depends on the equipment alone.
        old_aux = self.aux_heat_learner
        self.aux_heat_learner = AuxHeatLearner(default_hp_watts=self._power_default_watts)
        if not cp.resets_equipment:
            self.aux_heat_learner._learned_hp_watts = old_aux._learned_hp_watts
            self.aux_heat_learner._hp_sample_count = old_aux._hp_sample_count

        if cp.resets_equipment:
            self.duct_strip_detector = DuctStripDetector()
            self.power_fit = None
            hub = getattr(self, "sensor_hub", None)
            if hub is not None:
                hub.set_power_fit(None)
            self.strip_estimates = {d: h for d, h in self.strip_estimates.items() if d >= cp.era_start}
            self.power_review = [d for d in self.power_review if str(d.get("d", "")) >= cp.era_start]
            self._power_rows_signature = None

        # The twin keeps the old house's model beside the new one.
        self.twin_ledger.start_era(cp.date, cp.era_start, freeze_watts=cp.resets_equipment, base_model=old_model)
        self._twin_summary_cache = None

        self._point_records_at(
            cp.era_start, cp.era_start if cp.resets_equipment else self.power_hours.era_start, drop_scores=True
        )
        self._link_energy_baseline()

        # A trial that straddles the change would compare two different houses.
        if self.ab_trial.is_active:
            self.ab_trial.stop("the house changed (checkpoint)")

        await self._persist_state()
        await self._async_save_power_fit()

        # Give the fresh model whatever history there is since the change.
        try:
            await self._try_history_bootstrap()
        except Exception:  # noqa: BLE001
            _LOGGER.error("History replay after the checkpoint failed", exc_info=True)
        # Days since the change lost the old model's runs; run them again now.
        self._schedule_twin_catch_up()
        await self.async_request_refresh()
        return {
            "checkpoint": cp.summary(),
            "combined_with_previous": bool(
                previous is not None
                and (date.fromisoformat(cp.date) - date.fromisoformat(previous.era_start)).days < 30
            ),
        }

    # -- take back -----------------------------------------------------------

    async def async_remove_checkpoint(self) -> dict[str, Any]:
        """Take the latest checkpoint back, restoring what the learners knew before it.

        Days since the checkpoint are kept; what the fresh model learned in
        the meantime is not, since it cannot be merged into the old sums.
        """
        cp: Checkpoint | None = self.checkpoints.remove_latest()
        if cp is None:
            return {"removed": None}
        saved = cp.restore or {}
        # A replay still waiting to retry would add days the restored model already holds.
        if getattr(self, "_bootstrap_retry_unsub", None) is not None:
            self._bootstrap_retry_unsub()
            self._bootstrap_retry_unsub = None
        self._bootstrap_retry_count = 0
        try:
            if saved.get("profiler"):
                self.profiler = PerformanceProfiler.from_dict(saved["profiler"])
                self._history_bootstrap_completed = True
            if saved.get("aux_heat_learner"):
                self.aux_heat_learner = AuxHeatLearner.from_dict(
                    saved["aux_heat_learner"], default_hp_watts=self._power_default_watts
                )
            if cp.resets_equipment:
                if saved.get("duct_strip_detector"):
                    self.duct_strip_detector = DuctStripDetector.from_dict(saved["duct_strip_detector"])
                fit = PowerFit.from_dict(saved.get("power_fit"))
                if fit is not None:
                    self._install_power_fit(fit, reprice=False)
                self._power_rows_signature = None
                # Days dropped at the checkpoint come back; days since are kept.
                if isinstance(saved.get("strip_estimates"), dict):
                    self.strip_estimates = {**saved["strip_estimates"], **self.strip_estimates}
                if isinstance(saved.get("power_review"), list):
                    have = {str(d.get("d", "")) for d in self.power_review}
                    self.power_review = sorted(
                        [d for d in saved["power_review"] if str(d.get("d", "")) not in have] + self.power_review,
                        key=lambda d: str(d.get("d", "")),
                    )
        except Exception:  # noqa: BLE001 - whatever cannot be restored relearns
            _LOGGER.warning("Checkpoint %s: some learned state could not be restored", cp.id, exc_info=True)

        self.twin_ledger.undo_era(saved.get("twin"))
        self._twin_summary_cache = None
        earlier = self.checkpoints.latest
        self._point_records_at(
            earlier.era_start if earlier is not None else None, saved.get("power_era"), drop_scores=False
        )
        if isinstance(saved.get("scores"), list):
            self.dashboard_archive._samples = saved["scores"] + self.dashboard_archive._samples
        self._link_energy_baseline()
        try:
            self._reprice_stored_days()
        except Exception:  # noqa: BLE001
            _LOGGER.warning("Re-pricing after removing a checkpoint failed", exc_info=True)
        _LOGGER.warning("Checkpoint %s removed; the model from before it is back", cp.id)
        await self._persist_state()
        await self._async_save_power_fit()
        self._schedule_twin_catch_up()
        await self.async_request_refresh()
        return {"removed": cp.summary(), "restored": bool(saved.get("profiler"))}

    def _checkpoint_day_rolled(self, today: str) -> None:
        """A work window that has ended: what was learned during the work is not the finished house."""
        cp = self.checkpoints.latest
        if cp is None or cp.window_closed or today < cp.era_start:
            return
        cp.window_closed = True
        _LOGGER.warning("Checkpoint %s: the work is done, learning the finished house from %s", cp.id, cp.era_start)
        self._fresh_thermal_model()

    # -- report --------------------------------------------------------------

    def checkpoint_payload(self) -> dict[str, Any] | None:
        """The panel's ``checkpoint`` section: None until the house has changed."""
        log = getattr(self, "checkpoints", None)
        cp = log.latest if log is not None else None
        if cp is None:
            return None
        today = dt_util.now().date()
        days = [
            {"date": d.date, "kwh": d.kwh, "hdd": d.hdd, "cdd": d.cdd} for d in self.energy_baseline.days if d.usable
        ]
        fit = self.twin_ledger.fit.summary()
        earlier = log.items[-2] if len(log.items) > 1 else None
        since = max(0, (today - date.fromisoformat(cp.era_start)).days)
        meter = degree_day_change(days, cp.date, cp.era_start)
        # A model that has only begun to relearn reads differently from the
        # old one on an unchanged house. Its figures wait until it has caught up.
        now_conf = self.profiler.confidence()
        relearned = since >= FACT_MIN_DAYS and now_conf >= FACT_MIN_SHARE * float(cp.before.get("confidence") or 0.0)
        facts = []
        for row in compare_facts(cp.before, self._house_facts(), equipment=cp.resets_equipment):
            if row["key"] in _METER_FACTS:
                ready = int((meter.get(_METER_FACTS[row["key"]]) or {}).get("days_after") or 0) >= CROSS_MIN_DAYS
            else:
                ready = relearned or row["key"] in _EQUIPMENT_FACTS
            if ready:
                facts.append(row)
        return {
            **cp.summary(),
            "days": since,
            "in_work_window": today.isoformat() < cp.era_start,
            "combined_with_previous": bool(
                earlier is not None and (date.fromisoformat(cp.date) - date.fromisoformat(earlier.era_start)).days < 30
            ),
            "history": [c.summary() for c in log.items[:-1]],
            "facts": facts,
            "meter": meter,
            "relearning": {
                "facts_ready": relearned,
                "facts_days_needed": max(0, FACT_MIN_DAYS - since),
                "model_pct": round(now_conf, 3),
                "twin_days_needed": fit.get("days_needed"),
            },
            "can_undo": bool(cp.restore),
        }
