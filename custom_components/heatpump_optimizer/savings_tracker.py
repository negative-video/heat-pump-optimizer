"""HVAC energy accounting and the meter check.

The twin is the savings story (learning/twin_ledger.py): a model fitted to the
house, graded against it, comparing runs of itself. This module keeps what
the meter says, so the twin's figures can be checked against it:

* **HVAC energy.** The power sensor (or rated watts without one) integrated
  every interval: today, and a lifetime meter that always counts, for Home
  Assistant's Energy dashboard.
* **Strip heat today.** The draw above the learned heat pump baseline while
  the strips run.
* **The meter check.** Metered kWh against a degree-day regression of the
  user's own optimizer-off days (learning/energy_baseline.py): today, over
  30 days, and summed over the days the optimizer ran.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from .learning.energy_baseline import LABEL_OPTIMIZED, MIN_DEGREE_DAYS_FOR_FIT, EnergyBaseline

_LOGGER = logging.getLogger(__name__)


class SavingsTracker:
    """HVAC energy today and in total, and the measured savings from the regression."""

    def __init__(self) -> None:
        self._day: str | None = None  # local date the "today" figures belong to
        self._today_kwh = 0.0
        self._today_measured_kwh = 0.0
        self._today_aux_kwh = 0.0
        self._total_kwh = 0.0
        self._total_aux_kwh = 0.0  # the strip-heat part of the total
        self._energy_baseline: EnergyBaseline | None = None
        # The regression's verdict summed over the days the optimizer ran.
        self._measured_saved_kwh = 0.0
        self._measured_days = 0

    def set_energy_baseline(self, baseline: EnergyBaseline) -> None:
        self._energy_baseline = baseline

    # ── Energy ──────────────────────────────────────────────────────

    def record_interval(
        self,
        now_local: datetime,
        interval_minutes: float,
        power_watts: float | None,
        *,
        aux_heat_active: bool = False,
        hp_baseline_watts: float = 0.0,
        power_measured: bool = False,
    ) -> None:
        """Integrate one interval of HVAC power. ``now_local`` is local time, for the day boundary."""
        day = now_local.date().isoformat()
        if day != self._day:
            self._day = day
            self._today_kwh = self._today_measured_kwh = self._today_aux_kwh = 0.0
        if power_watts is None or power_watts <= 0:
            return
        kwh = power_watts * interval_minutes / 60.0 / 1000.0
        self._today_kwh += kwh
        self._total_kwh += kwh
        if power_measured:
            self._today_measured_kwh += kwh
        if aux_heat_active and power_watts > hp_baseline_watts:
            aux_kwh = (power_watts - hp_baseline_watts) * interval_minutes / 60.0 / 1000.0
            self._today_aux_kwh += aux_kwh
            self._total_aux_kwh += aux_kwh

    def today(self) -> dict[str, Any]:
        measured = self._today_measured_kwh
        if self._today_kwh <= 0:
            source = "none"
        elif measured >= 0.99 * self._today_kwh:
            source = "measured"
        elif measured > 0:
            source = "mixed"
        else:
            source = "estimated"
        return {
            "kwh": round(self._today_kwh, 3),
            "aux_kwh": round(self._today_aux_kwh, 3),
            "energy_source": source,
        }

    @property
    def total_kwh(self) -> float:
        return self._total_kwh

    @property
    def total_aux_kwh(self) -> float:
        """Lifetime strip-heat energy, the part of ``total_kwh`` above the compressor's draw."""
        return self._total_aux_kwh

    @property
    def total_compressor_kwh(self) -> float:
        return max(0.0, self._total_kwh - self._total_aux_kwh)

    # ── The meter check ─────────────────────────────────────────────

    def measured_savings_today(self) -> dict[str, Any] | None:
        """Metered energy so far today against the regression; None before it has a fit."""
        return self._energy_baseline.today_estimate() if self._energy_baseline is not None else None

    def measured_savings_window(self, days: int = 30) -> dict[str, Any] | None:
        """Metered energy against the regression over recent whole days."""
        return self._energy_baseline.window_summary(days=days) if self._energy_baseline is not None else None

    def record_measured_day(self, record: Any) -> None:
        """Add one finished day the optimizer ran to the measured total (an energy-baseline day listener)."""
        baseline = self._energy_baseline
        if baseline is None or record is None:
            return
        if getattr(record, "label", None) != LABEL_OPTIMIZED or not record.usable:
            return
        if record.degree_days < MIN_DEGREE_DAYS_FOR_FIT:
            return
        fit = baseline.fit()
        if not fit.is_usable:
            return
        saved = fit.expected_kwh(record.cdd, record.hdd) - record.kwh
        self._measured_saved_kwh += saved
        self._measured_days += 1

    def measured_total(self) -> dict[str, Any]:
        return {"kwh": round(self._measured_saved_kwh, 2), "days": self._measured_days}

    # ── Persistence ─────────────────────────────────────────────────

    def to_dict(self) -> dict[str, Any]:
        return {
            "day": self._day,
            "today_kwh": self._today_kwh,
            "today_measured_kwh": self._today_measured_kwh,
            "today_aux_kwh": self._today_aux_kwh,
            "total_kwh": self._total_kwh,
            "total_aux_kwh": self._total_aux_kwh,
            "measured_saved_kwh": self._measured_saved_kwh,
            "measured_days": self._measured_days,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SavingsTracker:
        tracker = cls()
        tracker._day = data.get("day")
        tracker._today_kwh = float(data.get("today_kwh", 0.0))
        tracker._today_measured_kwh = float(data.get("today_measured_kwh", 0.0))
        tracker._today_aux_kwh = float(data.get("today_aux_kwh", 0.0))
        # Earlier versions kept the lifetime meter as cumulative_kwh_actual,
        # and their measured lifetime saving as cumulative_kwh_saved.
        tracker._total_kwh = float(data.get("total_kwh", data.get("cumulative_kwh_actual", 0.0)))
        tracker._total_aux_kwh = float(data.get("total_aux_kwh", 0.0))
        tracker._measured_saved_kwh = float(data.get("measured_saved_kwh", data.get("cumulative_kwh_saved", 0.0)))
        tracker._measured_days = int(data.get("measured_days", 0))
        return tracker
