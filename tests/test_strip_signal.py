"""Strip heat detection: the duct probe detector and thermostat attributes."""

from __future__ import annotations

import os

from conftest import CC, load_module

mod = load_module(
    "custom_components.heatpump_optimizer.learning.strip_signal",
    os.path.join(CC, "learning", "strip_signal.py"),
)
DuctStripDetector = mod.DuctStripDetector
strip_from_thermostat = mod.strip_from_thermostat
thermostat_strip_attribute = mod.thermostat_strip_attribute

STEP = 300.0  # the coordinator samples every five minutes


def _run(det, start, temps, outdoor=33.0, heating=True):
    """Feed one heating run; returns the answers."""
    return [det.update(start + i * STEP, t, heating, outdoor) for i, t in enumerate(temps)]


def _teach(det, level=79.0, outdoor=33.0, runs=4):
    """Several compressor-only runs settle the learned level."""
    t = 0.0
    for _ in range(runs):
        _run(det, t, [60.0, 74.0, level - 1, level, level, level + 0.5, level], outdoor)
        t += 7 * STEP
        det.update(t, 62.0, False, outdoor)
        t += 3600.0
    return t


class TestDuctDetector:
    def test_reference_house_morning(self):
        """Compressor at 79 F, strips lift the duct to 102 F and hold it there."""
        det = DuctStripDetector()
        t = _teach(det)
        assert det.is_learned
        assert abs(det.compressor_level_f(33.0) - 79.0) < 1.5
        answers = _run(det, t, [58.0, 75.0, 78.0, 79.0, 79.5, 95.0, 102.0, 103.0, 102.5, 103.0])
        assert answers[:5] == [False] * 5
        # On from the first sample above the level, and still on once the rise has stopped.
        assert answers[5:] == [True] * 5

    def test_old_thresholds_would_have_missed_it(self):
        """Strips that hold 102 F never reach 110 F; the level is what gives them away."""
        det = DuctStripDetector()
        t = _teach(det)
        answers = _run(det, t, [79.0, 79.0, 102.0, 102.0, 102.0, 102.0])
        assert sum(1 for a in answers if a) == 4

    def test_turns_off_when_duct_falls_back(self):
        det = DuctStripDetector()
        t = _teach(det)
        answers = _run(det, t, [79.0, 79.0, 103.0, 103.0, 88.0, 80.0, 79.0])
        assert answers == [False, False, True, True, True, False, False]

    def test_not_heating_is_never_strips(self):
        det = DuctStripDetector()
        t = _teach(det)
        assert det.update(t, 120.0, False, 33.0) is False

    def test_dead_probe_gives_no_answer(self):
        det = DuctStripDetector()
        t = _teach(det)
        assert det.update(t, -558.0, True, 33.0) is None
        assert det.update(t + STEP, None, True, 33.0) is None
        # And a dead reading never becomes part of the learned level.
        assert abs(det.compressor_level_f(33.0) - 79.0) < 1.5

    def test_unlearned_uses_the_run_itself(self):
        """Before anything is learned, a step up within a settled run still counts."""
        det = DuctStripDetector()
        answers = _run(det, 0.0, [58.0, 75.0, 78.0, 78.5, 79.0, 101.0, 103.0])
        assert answers[0] is None  # nothing to compare with yet
        assert answers[-2:] == [True, True]

    def test_very_hot_duct_counts_without_learning(self):
        det = DuctStripDetector()
        assert det.update(0.0, 120.0, True, 20.0) is True

    def test_same_timestamp_is_not_counted_twice(self):
        det = DuctStripDetector()
        t = _teach(det)
        first = det.update(t, 79.0, True, 33.0)
        before = det.to_dict()
        assert det.update(t, 110.0, True, 33.0) is first
        assert det.to_dict() == before

    def test_level_is_kept_per_outdoor_band(self):
        """Warmer weather gives warmer compressor-only air; that is not strips."""
        det = DuctStripDetector()
        t = _teach(det, level=76.0, outdoor=22.0)
        t = _teach_from(det, t, level=88.0, outdoor=52.0)
        assert abs(det.compressor_level_f(22.0) - 76.0) < 1.5
        assert abs(det.compressor_level_f(52.0) - 88.0) < 1.5
        # 88 F on a mild day is the compressor; 100 F on a cold one is strips.
        assert _run(det, t, [88.0, 88.0, 88.5], outdoor=52.0)[-1] is False
        assert _run(det, t + 7200.0, [76.0, 76.0, 100.0], outdoor=22.0)[-1] is True

    def test_roundtrip(self):
        det = DuctStripDetector()
        _teach(det)
        again = DuctStripDetector.from_dict(det.to_dict())
        assert again.is_learned
        assert again.compressor_level_f(33.0) == det.compressor_level_f(33.0)

    def test_from_dict_tolerates_junk(self):
        assert not DuctStripDetector.from_dict(None).is_learned
        assert not DuctStripDetector.from_dict({"bands": {"x": [1, 2]}}).is_learned
        assert not DuctStripDetector.from_dict({"bands": {"3": [-558.0] * 20}}).is_learned


def _teach_from(det, t, level, outdoor, runs=4):
    """Like _teach, but the level drifts up a few degrees per run, as a season does."""
    for _ in range(runs):
        _run(det, t, [60.0, 74.0, level - 1, level, level, level + 0.5, level], outdoor)
        t += 7 * STEP
        det.update(t, 62.0, False, outdoor)
        t += 3600.0
    return t


class TestThermostatAttributes:
    def test_ecobee_equipment_list(self):
        assert strip_from_thermostat({"equipment_running": "auxHeat1,fan"}) is True
        assert strip_from_thermostat({"equipment_running": "compHeat1,fan"}) is False
        assert strip_from_thermostat({"equipment_running": ""}) is False

    def test_equipment_list_beats_the_stale_flag(self):
        """The cloud Ecobee left aux_heat "off" while auxHeat1 ran."""
        assert strip_from_thermostat({"equipment_running": "auxHeat1", "aux_heat": "off"}) is True

    def test_bool_attribute(self):
        assert strip_from_thermostat({"aux": True}) is True
        assert strip_from_thermostat({"aux": False}) is False

    def test_legacy_flags_only_say_yes(self):
        assert strip_from_thermostat({"aux_heat": "on"}) is True
        assert strip_from_thermostat({"aux_heat": "off"}) is None
        assert strip_from_thermostat({"hvac_action": "emergency_heating"}) is True

    def test_plain_thermostat_says_nothing(self):
        attrs = {"hvac_action": "heating", "current_temperature": 63}
        assert strip_from_thermostat(attrs) is None
        assert thermostat_strip_attribute(attrs) is None
        assert strip_from_thermostat(None) is None

    def test_names_the_attribute(self):
        assert thermostat_strip_attribute({"equipment_running": "fan"}) == "equipment_running"
        assert thermostat_strip_attribute({"aux": False}) == "aux"


class TestReplay:
    def _history(self):
        """Three mornings: compressor at 79 F, then strips to 102 F on the first and third."""
        samples = []
        t = 0.0
        for day in range(3):
            temps = [58.0, 75.0, 78.0, 79.0, 79.0, 79.5] + ([96.0, 102.0, 102.5, 102.0] if day != 1 else [79.0, 79.5, 79.0, 79.0])
            for duct in temps:
                samples.append((t, duct, True, 33.0))
                t += STEP
            for _ in range(6):
                samples.append((t, 62.0, False, 33.0))
                t += STEP
        return samples

    def test_first_morning_is_found_without_a_learned_level(self):
        """Read twice: the level learned from the whole stretch applies from the start."""
        replay = mod.replay_duct_strips(self._history())
        per_day = [sum(replay[i * 16 : i * 16 + 16]) for i in range(3)]
        assert per_day == [4, 0, 4]

    def test_a_learned_detector_is_used_and_not_changed(self):
        det = DuctStripDetector()
        _teach(det)
        before = det.to_dict()
        replay = mod.replay_duct_strips(self._history(), det)
        assert sum(replay) == 8
        assert det.to_dict() == before

    def test_dead_probe_counts_as_off(self):
        samples = [(i * STEP, -558.0, True, 33.0) for i in range(10)]
        assert mod.replay_duct_strips(samples) == [False] * 10


replay_duct_strips = mod.replay_duct_strips


class TestDefrostAndLearning:
    # The Dec 1, 2026 evening on the reference house: compressor-only supply
    # settling from 85 to 82 F, a defrost to 68 F, and the climb back to 85 F.
    DEC1_RUN = (
        [70.0, 80.0, 85.0, 85.2, 85.0, 84.8, 84.4, 84.0, 83.6, 83.2, 82.8, 82.5, 82.3, 82.2]
        + [68.0, 76.0, 83.0, 84.9, 85.4, 85.5, 85.4, 85.0, 84.6, 84.2, 83.8, 83.4]
    )

    def test_dec1_evening_is_not_strips(self):
        """A fresh detector, one run with a defrost: never strips."""
        det = DuctStripDetector()
        answers = _run(det, 0.0, self.DEC1_RUN, outdoor=38.0)
        assert True not in answers
        # One run, however long, does not make a learned level.
        assert not det.is_learned

    def test_defrost_is_not_learned(self):
        det = DuctStripDetector()
        t = 0.0
        for _ in range(3):
            _run(det, t, self.DEC1_RUN, outdoor=38.0)
            t += len(self.DEC1_RUN) * STEP
            det.update(t, 62.0, False, 38.0)
            t += 3600.0
        assert det.is_learned
        kept = det.to_dict()["bands"]["3"]
        assert min(kept) >= 82.0  # neither the dip nor the climb back
        # The level sits with the compressor's supply air, so 85 F is not strips.
        assert det.compressor_level_f(38.0) > 82.0
        assert _run(det, t, [80.0, 84.0, 85.5, 85.5], outdoor=38.0)[-1] is False

    def test_needs_three_runs(self):
        det = DuctStripDetector()
        t = _teach(det, runs=2)
        assert not det.is_learned
        _teach_from(det, t, level=79.0, outdoor=33.0, runs=1)
        assert det.is_learned

    def test_old_store_learns_again(self):
        """A store from before runs were counted keeps its samples but is not trusted yet."""
        det = DuctStripDetector.from_dict({"bands": {"3": [79.0] * 40}})
        assert not det.is_learned
        assert len(det.to_dict()["bands"]["3"]) == 40

    def test_stored_dips_do_not_pull_the_level_down(self):
        """Dips kept before screening sit far below the rest and are left out."""
        det = DuctStripDetector.from_dict({"bands": {"3": [84.0] * 20 + [68.0, 70.0, 72.0] * 3}, "runs": {"3": 5}})
        assert det.compressor_level_f(38.0) == 84.0

    def test_strips_still_found_after_a_defrost(self):
        det = DuctStripDetector()
        t = _teach(det)
        answers = _run(det, t, [79.0, 79.0, 79.0, 62.0, 75.0, 79.0, 102.0, 103.0])
        assert answers[-2:] == [True, True]

    def test_replay_teaches_an_unlearned_live_detector(self):
        live = DuctStripDetector()
        samples = []
        t = 0.0
        for _ in range(4):
            for i, temp in enumerate([60.0, 74.0, 78.0, 79.0, 79.0, 79.5, 79.0]):
                samples.append((t + i * STEP, temp, True, 33.0))
            t += 7 * STEP
            samples.append((t, 62.0, False, 33.0))
            t += 3600.0
        replay_duct_strips(samples, live)
        assert live.is_learned
        assert abs(live.compressor_level_f(33.0) - 79.0) < 1.5
