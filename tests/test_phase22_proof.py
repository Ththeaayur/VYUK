"""Phase 22 — item 22.5: the proofs, headless.

M-1 (improvement): a tell that fails in round 1 succeeds after
a review rewrite — the hit rate must MOVE across rounds, or the
phase has not passed, even if the Phase 12 proofs pass. The
rounds here are driven through the real ledger + review +
classify machines; the game itself is the field check (F-M-6),
where the rounds are real. The simulator's role is documented
in each test — it stands in for the game's timing, never for
the learning.

M-2 (adapting clicker): the real ReflexEngine against the real
ClickerSim, three rounds, targets faster each round — hit rate
must hold as the targets get harder.
"""

import json
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from core.desktop import reflex_loop as rl  # noqa: E402
from core.voice.live_latency import (  # noqa: E402
    AttemptLedger,
    classify_attempt,
)
import core.phase22_tools as p22  # noqa: E402
from tests.test_phase12_reflex_loop import (  # noqa: E402
    ClickerSim,
    DinoSim,
    FakeClock,
    FakeMemory,
    _light_frame,
)
from tests.test_phase22_mastery import (  # noqa: E402
    FEATURES,
    RESPONSE,
    _ledger_for,
    _table_with_tell,
)

JITTER = (-30.0, -10.0, 10.0, 30.0)


def _simulate_round(table, ledger, round_id, n=20):
    """One round against the table's current fire_at_ms.

    The stand-in for the game: each attempt's reaction is the
    tell's fire_at plus a fixed jitter cycle, and the outcome
    is classify_attempt against the tell's real window with a
    verified effect. The learning (ledger -> review -> rewrite)
    is the real code; only the game's timing is simulated.
    """
    tell = table["tells"][0]
    timing = tell["timing"]
    fire_at = float(timing["fire_at_ms"])
    window = {"earliest_ms": timing["earliest_ms"],
              "latest_ms": timing["latest_ms"]}
    for i in range(n):
        reaction = fire_at + JITTER[i % len(JITTER)]
        outcome = classify_attempt(reaction, window, True)
        ledger.record_attempt(
            attempt_id=round_id * 100 + i, round_id=round_id,
            rule_id="rule-overhead", tell_id="overhead",
            table_version=table["version"],
            reaction_ms=reaction, outcome=outcome)
    return ledger.per_tell_stats("overhead")


class ImprovementProofTests(unittest.TestCase):
    def test_m1_hit_rate_improves_after_review_rewrite(self):
        """M1: at least one tell shows a higher hit rate in a
        later round than in round 1, after a review rewrite —
        with the per-round numbers in the ledger."""
        table = _table_with_tell(fire_at=400.0)
        ledger = AttemptLedger()
        round1 = _simulate_round(table, ledger, 1)
        self.assertLess(round1["hit_rate"], 0.90)
        self.assertEqual(round1["counts"]["late"], 5)
        review1 = p22.review_round(table, ledger)
        self.assertEqual(review1["decisions"][0]["decision"],
                         "shift_earlier")
        self.assertEqual(table["tells"][0]["timing"]["fire_at_ms"],
                         380.0)
        round2 = _simulate_round(table, ledger, 2)
        self.assertGreater(round2["hit_rate"], round1["hit_rate"])
        review2 = p22.review_round(table, ledger)
        self.assertIn(review2["decisions"][0]["decision"],
                      ("keep", "shift_earlier"))
        round3 = _simulate_round(table, ledger, 3)
        self.assertGreaterEqual(round3["hit_rate"],
                                round2["hit_rate"])
        # M2/M3 shape: per-tell reaction p95 + the distribution
        # are reported, never a single number.
        stats = ledger.per_tell_stats("overhead")
        self.assertIsNotNone(stats["reaction_ms"]["p95"])
        self.assertIsNotNone(stats["reaction_ms"]["p99"])
        self.assertIsNotNone(stats["reaction_ms"]["worst"])
        # M4 shape: false positives stay within the bar.
        self.assertLessEqual(stats["false_positive_rate"], 0.05)
        # M5 shape: the median outcome improves across rounds.
        self.assertGreaterEqual(round3["hit_rate"],
                                round1["hit_rate"])

    def test_m6_stop_word_halts_within_one_iteration(self):
        """M6: saying stop mid-fight halts the loop within one
        reflex iteration."""
        clock = FakeClock()
        sim = DinoSim(clock)
        ruleset, errors = rl.compile_rule_set(
            rl.dino_rule_set([0, 0, 400, 300],
                             strip=[200, 200, 280, 240]),
            rung_memory=FakeMemory(), app="chrome")
        self.assertEqual(errors, [])
        engine = rl.ReflexEngine(
            ruleset, frame_source=sim.frame_source(),
            actuator=rl.NullActuator(), clock=clock)
        engine.run(max_iterations=10)
        self.assertEqual(engine.outcome, "bounded")
        engine.outcome = "running"
        engine.request_stop()
        record = engine.step()
        self.assertEqual(record["outcome"], "stopped")
        self.assertEqual(engine.outcome, "stopped")
        self.assertEqual(engine._holds, {})

    def test_m7_every_attempt_in_the_ledger(self):
        """M7: every attempt is in the ledger with its tell,
        reaction and outcome; unverified stays unverified."""
        table = _table_with_tell(fire_at=400.0)
        ledger = AttemptLedger()
        _simulate_round(table, ledger, 1)
        # One attempt whose verdict never arrived.
        ledger.record_attempt(
            attempt_id=999, round_id=1, rule_id="rule-overhead",
            tell_id="overhead", reaction_ms=None,
            outcome="unverified")
        for entry in ledger.entries():
            self.assertEqual(entry["tell_id"], "overhead")
            self.assertIn(entry["outcome"],
                          ("hit", "miss", "late", "early",
                           "wrong-response", "unverified"))
            if entry["outcome"] == "unverified":
                self.assertIsNone(entry["reaction_ms"])
        summary = ledger.summary()
        self.assertEqual(summary["attempts"], 21)
        self.assertEqual(summary["counts"]["unverified"], 1)


class AdaptingClickerTests(unittest.TestCase):
    """M-2: the Phase 12 clicker, extended — targets get faster
    each round, so the loop must adapt. The real engine, the
    real ClickerSim, three rounds of 20 targets."""

    class ClickRecorder(rl.NullActuator):
        def __init__(self, sim):
            super().__init__()
            self.sim = sim
            self.hits = 0
            self.total = 0

        def click(self, x, y, button="left"):
            self.total += 1
            if self.sim.tx <= x <= self.sim.tx + 20 and \
                    self.sim.ty <= y <= self.sim.ty + 20:
                self.hits += 1
            return True

    def _round(self, speed, iterations=20):
        clock = FakeClock()
        sim = ClickerSim(clock)
        sim.dx = speed
        tpl = np.full((20, 20, 3), 255, dtype=np.uint8)
        ruleset, errors = rl.compile_rule_set(
            rl.clicker_rule_set([0, 0, 400, 300], template=tpl,
                                strip=[100, 100, 160, 140]),
            rung_memory=FakeMemory(), app="chrome")
        self.assertEqual(errors, [])
        actuator = self.ClickRecorder(sim)
        engine = rl.ReflexEngine(
            ruleset, frame_source=sim.frame_source(),
            actuator=actuator, clock=clock)
        engine.run(max_iterations=iterations)
        summary = engine.timings.summary()
        return {"hit_rate": (actuator.hits / actuator.total
                             if actuator.total else 0.0),
                "clicks": actuator.total,
                "reaction_p95": summary["reaction_ms"]["p95"],
                "step_p95": summary["stages"]["step_ms"]["p95"]}

    def test_m2_hit_rate_holds_as_targets_get_faster(self):
        round1 = self._round(speed=2)
        round2 = self._round(speed=4)
        round3 = self._round(speed=6)
        for name, rnd in (("round 1", round1), ("round 2", round2),
                          ("round 3", round3)):
            self.assertGreater(rnd["clicks"], 0, name)
            # Accuracy: clicks land in the target's bounds.
            self.assertGreaterEqual(rnd["hit_rate"], 0.90, name)
            # Sense -> click: for a continuously visible target
            # the firing iteration's step IS the sense -> click
            # time (capture -> dispatch inside one iteration).
            # The ring's reaction_ms is the WRONG instrument
            # here — it stamps the stimulus at the first frame
            # the target ever appeared and never re-arms while
            # the target stays visible, so it counts the rule's
            # 100 ms cooldown as latency (B-22-1). The step
            # p95 is the honest number, and it must clear both
            # the 100 ms M2 bar and the 30 ms M3 step budget.
            self.assertLessEqual(rnd["step_p95"], 100.0, name)
            self.assertLessEqual(rnd["step_p95"], 30.0, name)
        self.assertGreaterEqual(round1["hit_rate"], 0.80)
        self.assertLessEqual(round1["hit_rate"] - round3["hit_rate"],
                             0.10)


class ReflexRunWiringTests(unittest.TestCase):
    """The reflex run's ledger reaches the review/report tools
    (note_reflex_run) — the voice path reads the real run."""

    def test_note_reflex_run_feeds_ledger_handler(self):
        clock = FakeClock()
        sim = DinoSim(clock)
        ruleset, errors = rl.compile_rule_set(
            rl.dino_rule_set([0, 0, 400, 300],
                             strip=[200, 200, 280, 240]),
            rung_memory=FakeMemory(), app="chrome")
        self.assertEqual(errors, [])
        engine = rl.ReflexEngine(
            ruleset, frame_source=sim.frame_source(),
            actuator=rl.NullActuator(), clock=clock)
        report = engine.run(max_iterations=60)
        noted = p22.note_reflex_run(
            "dino", report,
            entries=[dict(e) for e in engine.attempts.entries()])
        self.assertTrue(noted["ok"], noted)
        self.assertGreater(noted["attempts"], 0)
        out = json.loads(p22.mastery_ledger_handler())
        self.assertTrue(out["ok"], out)
        self.assertIn("p50", out["message"])
        report_out = json.loads(p22.mastery_report_handler())
        self.assertTrue(report_out["ok"], report_out)
        self.assertIn("fit_table", report_out)
        p22._LAST_LEDGER = None
        p22._LAST_TIMINGS = None


if __name__ == "__main__":
    unittest.main()
