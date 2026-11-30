"""HVAC energy accounting: today, a lifetime meter that always counts, strip heat."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from custom_components.heatpump_optimizer.savings_tracker import SavingsTracker

T0 = datetime(2026, 11, 18, 22, 0, tzinfo=timezone.utc)


def _run(tracker, start, minutes, watts, **kwargs):
    for i in range(minutes // 5):
        tracker.record_interval(start + timedelta(minutes=5 * i), 5.0, watts, **kwargs)


class TestEnergyMeter:
    def test_today_and_total(self):
        tracker = SavingsTracker()
        _run(tracker, T0, 60, 3000.0, power_measured=True)
        assert tracker.today()["kwh"] == pytest.approx(3.0)
        assert tracker.today()["energy_source"] == "measured"
        assert tracker.total_kwh == pytest.approx(3.0)

    def test_today_resets_at_local_midnight_total_does_not(self):
        tracker = SavingsTracker()
        _run(tracker, T0, 60, 3000.0)
        _run(tracker, T0 + timedelta(days=1), 60, 1500.0)
        assert tracker.today()["kwh"] == pytest.approx(1.5)
        assert tracker.total_kwh == pytest.approx(4.5)

    def test_counts_whatever_the_optimizer_is_doing(self):
        # The old meter stopped during learning; a meter must not.
        tracker = SavingsTracker()
        _run(tracker, T0, 30, 2000.0)
        assert tracker.total_kwh == pytest.approx(1.0)

    def test_estimated_and_mixed_sources(self):
        tracker = SavingsTracker()
        _run(tracker, T0, 30, 2000.0)
        assert tracker.today()["energy_source"] == "estimated"
        _run(tracker, T0 + timedelta(minutes=30), 30, 2000.0, power_measured=True)
        assert tracker.today()["energy_source"] == "mixed"

    def test_strip_heat_above_the_heat_pump(self):
        tracker = SavingsTracker()
        _run(tracker, T0, 60, 13000.0, aux_heat_active=True, hp_baseline_watts=3000.0)
        assert tracker.today()["aux_kwh"] == pytest.approx(10.0)

    def test_round_trip(self):
        tracker = SavingsTracker()
        _run(tracker, T0, 60, 3000.0, power_measured=True)
        again = SavingsTracker.from_dict(tracker.to_dict())
        assert again.today() == tracker.today()
        assert again.total_kwh == tracker.total_kwh


class TestMeterCheck:
    def test_agreement_within_the_uncertainties(self):
        from custom_components.heatpump_optimizer.coordinator_dashboard import meter_check

        out = meter_check({"kwh": 40.0, "band": 0.2, "days": 30, "key": "schedule"}, {"saved_kwh": 35.0, "uncertainty_kwh": 3.0, "days": 28, "saved_pct": 6.0}, None)
        assert out["agrees"] is True
        out = meter_check({"kwh": 40.0, "band": 0.05}, {"saved_kwh": 10.0, "uncertainty_kwh": 2.0}, None)
        assert out["agrees"] is False

    def test_unknown_without_both(self):
        from custom_components.heatpump_optimizer.coordinator_dashboard import meter_check

        assert meter_check(None, {"saved_kwh": 5.0}, None)["agrees"] is None
        assert meter_check({"kwh": 5.0, "band": 0.1}, None, {"active": False})["ab_trial"] == {"active": False}
