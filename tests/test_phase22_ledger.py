"""Phase 22 — item 22.2: the attempt ledger + the distribution.

Headless tests for the Phase 22 measurement instrument
(plan §4c/§5.2/§4e): AttemptLedger (one entry per reflex
action, five outcomes), classify_attempt, distribution_summary
(p50/p95/p99 + worst + count-over), the ReflexTimings.summary()
tail extension, and the engine wiring that attributes each
fired action to its tell and writes the ledger entry. No
Windows, no display, no network.
"""

import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from core.desktop import reflex_loop as rl  # noqa: E402
from core.voice.live_latency import (  # noqa: E402
    ATTEMPT_OUTCOMES,
    AttemptLedger,
    ReflexTimings,
    classify_attempt,
    distribution_summary,
)
from tests.test_phase12_reflex_loop import (  # noqa: E402
    FakeClock,
    FakeMemory,
    _light_frame,
)


class DistributionTests(unittest.TestCase):
    def test_full_shape(self):
        vals = [10.0, 20.0, 30.0, 40.0, 100.0]
        out = distribution_summary(vals, 50.0)
        self.assertEqual(out["n"], 5)
        self.assertEqual(out["p50"], 30.0)
        self.assertEqual(out["worst"], 100.0)
        self.assertEqual(out["count_over"], 1)
        self.assertGreater(out["p99"], out["p95"])
        self.assertGreaterEqual(out["p95"], out["p50"])

    def test_empty_is_not_a_measurement(self):
        out = distribution_summary([], 50.0)
        self.assertIsNone(out["p50"])
        self.assertIsNone(out["p95"])
        self.assertIsNone(out["p99"])
        self.assertIsNone(out["worst"])
        self.assertEqual(out["count_over"], 0)
        self.assertEqual(out["n"], 0)

    def test_no_budget_counts_nothing_over(self):
        out = distribution_summary([1.0, 2.0], None)
        self.assertEqual(out["count_over"], 0)


class ClassifyTests(unittest.TestCase):
    WINDOW = {"earliest_ms": 90.0, "latest_ms": 420.0}

    def test_hit_inside_window(self):
        self.assertEqual(
            classify_attempt(180.0, self.WINDOW, True), "hit")

    def test_late_after_window(self):
        self.assertEqual(
            classify_attempt(500.0, self.WINDOW, True), "late")

    def test_early_before_window(self):
        self.assertEqual(
            classify_attempt(10.0, self.WINDOW, True), "early")

    def test_miss_when_effect_never_appears(self):
        self.assertEqual(
            classify_attempt(180.0, self.WINDOW, False), "miss")

    def test_unverified_when_no_verdict(self):
        self.assertEqual(
            classify_attempt(180.0, self.WINDOW, None), "unverified")

    def test_missing_reaction_is_never_invented(self):
        # D-L1 / §0b: a missing timestamp is a missing
        # measurement, never an invented reaction time.
        self.assertEqual(
            classify_attempt(None, self.WINDOW, True), "unverified")
        self.assertEqual(
            classify_attempt(None, self.WINDOW, False), "unverified")

    def test_no_window_hit_is_weak_but_honest(self):
        self.assertEqual(classify_attempt(61.0, None, True), "hit")


class LedgerTests(unittest.TestCase):
    def _ledger_with(self):
        ledger = AttemptLedger()
        ledger.record_attempt(
            attempt_id=1, round_id=1, rule_id="parry-overhead",
            tell_id="overhead", table_version=3,
            t_stimulus_ms=1000.0, t_dispatch_ms=1061.0,
            reaction_ms=61.0, outcome="unverified")
        ledger.record_attempt(
            attempt_id=2, round_id=1, rule_id="dodge-sweep",
            tell_id="sweep", table_version=3,
            t_stimulus_ms=2000.0, t_dispatch_ms=2240.0,
            reaction_ms=240.0, outcome="unverified")
        return ledger

    def test_record_and_verify_hit(self):
        ledger = self._ledger_with()
        self.assertTrue(ledger.update_verification(
            1, verified=True, t_effect_ms=1100.0))
        entry = ledger.entries()[0]
        self.assertEqual(entry["outcome"], "hit")
        self.assertEqual(entry["t_effect_ms"], 1100.0)
        self.assertEqual(entry["effect_ms"], 39.0)

    def test_verify_no_is_miss(self):
        ledger = self._ledger_with()
        ledger.update_verification(2, verified=False)
        self.assertEqual(ledger.entries()[1]["outcome"], "miss")

    def test_unknown_attempt_is_not_invented(self):
        ledger = self._ledger_with()
        self.assertFalse(ledger.update_verification(
            99, verified=True))

    def test_wrong_response_is_brain_only_and_sticks(self):
        ledger = self._ledger_with()
        self.assertTrue(ledger.mark_outcome(
            1, "wrong-response", "dodged an attack needing a parry"))
        # A later async-verify verdict must not overwrite the
        # brain loop's verdict (§4c).
        ledger.update_verification(1, verified=True)
        self.assertEqual(ledger.entries()[0]["outcome"],
                         "wrong-response")

    def test_bad_outcome_refused(self):
        ledger = self._ledger_with()
        self.assertFalse(ledger.mark_outcome(1, "lucky"))
        self.assertEqual(ledger.entries()[0]["outcome"],
                         "unverified")

    def test_apply_windows_reclassifies(self):
        ledger = self._ledger_with()
        ledger.update_verification(1, verified=True)
        ledger.update_verification(2, verified=True)
        changed = ledger.apply_windows({
            "overhead": {"earliest_ms": 90.0, "latest_ms": 420.0},
            "sweep": {"earliest_ms": 90.0, "latest_ms": 200.0}})
        # Overhead 61 ms is early against its window; sweep
        # 240 ms is late against its window.
        self.assertEqual(changed, 2)
        self.assertEqual(ledger.entries()[0]["outcome"], "early")
        self.assertEqual(ledger.entries()[1]["outcome"], "late")

    def test_per_tell_stats_from_ledger_only(self):
        ledger = self._ledger_with()
        ledger.update_verification(1, verified=True)
        ledger.update_verification(2, verified=False)
        stats = ledger.per_tell_stats("overhead")
        self.assertEqual(stats["n"], 1)
        self.assertEqual(stats["counts"]["hit"], 1)
        self.assertEqual(stats["hit_rate"], 1.0)
        self.assertEqual(stats["reaction_ms"]["p50"], 61.0)
        self.assertEqual(stats["reaction_ms"]["worst"], 61.0)
        self.assertEqual(stats["false_positive_rate"], 0.0)

    def test_summary_counts(self):
        ledger = self._ledger_with()
        summary = ledger.summary()
        self.assertEqual(summary["attempts"], 2)
        self.assertEqual(summary["counts"]["unverified"], 2)
        self.assertIn("overhead", summary["per_tell"])
        self.assertIn("sweep", summary["per_tell"])

    def test_bounded_ledger(self):
        ledger = AttemptLedger(maxlen=3)
        for i in range(5):
            ledger.record_attempt(attempt_id=i, tell_id="t",
                                  reaction_ms=10.0)
        self.assertEqual(len(ledger), 3)
        self.assertEqual(ledger.entries()[0]["attempt_id"], 2)

    def test_outcomes_are_the_five(self):
        self.assertEqual(set(ATTEMPT_OUTCOMES),
                         {"hit", "miss", "late", "early",
                          "wrong-response", "unverified"})


class ReflexTimingsTailTests(unittest.TestCase):
    def test_summary_carries_the_tail(self):
        ring = ReflexTimings()
        for step_ms in (10.0, 12.0, 14.0, 16.0, 200.0):
            ring.record({"iter": 0, "capture_ms": 1.0,
                         "diff_ms": 1.0, "read_ms": 1.0,
                         "match_ms": 1.0, "act_ms": 1.0,
                         "step_ms": step_ms, "rule_id": None,
                         "reaction_ms": None})
        out = ring.summary()
        stage = out["stages"]["step_ms"]
        self.assertEqual(stage["n"], 5)
        self.assertEqual(stage["worst"], 200.0)
        self.assertEqual(stage["count_over"], 1)
        self.assertIsNotNone(stage["p99"])
        self.assertGreaterEqual(stage["p99"], stage["p95"])
        # Backwards-compatible keys survive (Phase 12 shape).
        self.assertIn("p50", stage)
        self.assertIn("p95", stage)

    def test_reaction_distribution_counts_over_budget(self):
        ring = ReflexTimings()
        for reaction in (61.0, 118.0, 240.0):
            ring.record({"iter": 0, "capture_ms": 1.0,
                         "diff_ms": 1.0, "read_ms": 1.0,
                         "match_ms": 1.0, "act_ms": 1.0,
                         "step_ms": 10.0, "rule_id": "r",
                         "reaction_ms": reaction})
        out = ring.summary()
        self.assertEqual(out["reaction_ms"]["n"], 3)
        self.assertEqual(out["reaction_ms"]["worst"], 240.0)
        self.assertEqual(out["reaction_ms"]["count_over"], 2)


class EngineLedgerTests(unittest.TestCase):
    """The engine attributes each fired action to its tell and
    writes one ledger entry (P-2A shape, headless)."""

    def _engine(self):
        clock = FakeClock()
        raw = {
            "version": "rules-1",
            "roi": [0, 0, 400, 300],
            "initial_state": "idle",
            "rules": [{
                "id": "jump-obstacle",
                "tell_id": "obstacle",
                "state": "idle",
                "trigger": {"kind": "probe",
                            "rect": [200, 200, 280, 240],
                            "op": "dark_pixels_gt",
                            "value": 12},
                "action": {"kind": "press", "key": "space",
                           "rung": "scancode"},
                "cooldown_ms": 100,
                "verify": {"rect": [200, 200, 280, 240],
                           "op": "changed", "value": 0.02,
                           "settle_frames": 1},
            }],
        }
        ruleset, errors = rl.compile_rule_set(
            raw, frame_interval_ms=1000.0 / 60.0,
            rung_memory=FakeMemory(), app="test")
        self.assertEqual(errors, [], errors)
        frames = []

        def source():
            clock.advance(1000.0 / 60.0)
            img = _light_frame()
            # From frame 3 the obstacle is in the probe rect.
            if len(frames) >= 2:
                img[200:240, 200:280] = 0
            frames.append(img)
            return {"ok": True, "frame": img,
                    "timestamp": clock(), "backend": "dxcam"}

        engine = rl.ReflexEngine(
            ruleset, frame_source=source,
            actuator=rl.NullActuator(), clock=clock)
        return engine, clock

    def test_fired_action_writes_ledger_entry(self):
        engine, _clock = self._engine()
        for _ in range(6):
            engine.step()
        self.assertIsNotNone(engine.attempts)
        entries = engine.attempts.entries()
        self.assertGreaterEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["tell_id"], "obstacle")
        self.assertEqual(entry["rule_id"], "jump-obstacle")
        self.assertIsNotNone(entry["reaction_ms"])
        self.assertIsNotNone(entry["t_stimulus_ms"])
        self.assertIsNotNone(entry["t_dispatch_ms"])
        self.assertIn(entry["outcome"], ATTEMPT_OUTCOMES)

    def test_record_carries_attempt_and_tell(self):
        engine, _clock = self._engine()
        fired = None
        for _ in range(6):
            rec = engine.step()
            if rec.get("rule_id"):
                fired = rec
        self.assertIsNotNone(fired)
        self.assertEqual(fired["tell_id"], "obstacle")
        self.assertIsNotNone(fired["attempt_id"])
        self.assertEqual(fired["attempt_id"],
                         engine.attempts.entries()[0]["attempt_id"])

    def test_report_carries_ledger_summary(self):
        engine, _clock = self._engine()
        engine.run(max_iterations=6)
        report = engine.report()
        self.assertIn("attempt_ledger", report)
        self.assertGreaterEqual(
            report["attempt_ledger"]["attempts"], 1)


if __name__ == "__main__":
    unittest.main()
