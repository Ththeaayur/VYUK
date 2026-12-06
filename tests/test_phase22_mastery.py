"""Phase 22 — items 22.1 (practice mode + moveset tables) and
22.3 (the review cycle), plus 22.4's report/fit helpers.

Headless tests for core/phase22_tools.py and the moveset
record type in core/memory/playbook_store.py. No Windows, no
display, no network.
"""

import json
import os
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from core.memory.playbook_store import (  # noqa: E402
    PlaybookStore,
    load_playbook,
    save_playbook,
    table_reliability,
)
from core.voice.live_latency import AttemptLedger  # noqa: E402
import core.phase22_tools as p22  # noqa: E402
from tests.test_phase12_reflex_loop import (  # noqa: E402
    FakeClock,
    _light_frame,
)

FEATURES = [
    {"kind": "probe", "rect": [200, 200, 280, 240],
     "op": "dark_pixels_gt", "value": 12},
    {"kind": "template", "strip": [200, 200, 280, 240],
     "name": "sword-raised", "threshold": 0.82},
    {"kind": "context", "state": "grounded", "cooldown_ok": True},
]
RESPONSE = {"kind": "press", "key": "space"}


def _table_with_tell(fire_at=180.0):
    table = p22.new_moveset_table("sekiro.exe", "genichiro")
    result = p22.record_tell_observation(
        table, "overhead", features=FEATURES,
        intervals_ms=[90.0, 180.0, 420.0], response=RESPONSE)
    assert result["ok"], result
    table["tells"][0]["timing"]["fire_at_ms"] = fire_at
    return table


def _ledger_for(tell_id, outcomes):
    """outcomes: list of (outcome, reaction_ms)."""
    ledger = AttemptLedger()
    for i, (outcome, reaction) in enumerate(outcomes, start=1):
        ledger.record_attempt(
            attempt_id=i, round_id=1, rule_id="r-" + tell_id,
            tell_id=tell_id, reaction_ms=reaction, outcome=outcome)
    return ledger


class TellValidationTests(unittest.TestCase):
    def test_single_feature_is_a_guess(self):
        table = p22.new_moveset_table("a.exe", "boss")
        result = p22.record_tell_observation(
            table, "overhead", features=FEATURES[:1],
            intervals_ms=[100.0, 120.0, 140.0], response=RESPONSE)
        self.assertFalse(result["ok"])
        self.assertIn("at least 2 features", result["reason"])

    def test_fire_before_the_tell_is_refused(self):
        tell = {"id": "overhead", "features": FEATURES,
                "response": {"action": RESPONSE},
                "timing": {"window_ms": 500.0, "fire_at_ms": 10.0,
                           "earliest_ms": 90.0, "latest_ms": 420.0}}
        errors = p22.validate_tell(tell)
        self.assertTrue(any("fire_at_ms" in e for e in errors))

    def test_valid_tell_passes(self):
        tell = {"id": "overhead", "features": FEATURES,
                "response": {"action": RESPONSE},
                "timing": {"window_ms": 190.0, "fire_at_ms": 180.0,
                           "earliest_ms": 170.0, "latest_ms": 190.0}}
        self.assertEqual(p22.validate_tell(tell), [])

    def test_window_measured_across_repetitions(self):
        window = p22.compute_window([170.0, 180.0, 190.0])
        self.assertEqual(window["earliest_ms"], 170.0)
        self.assertEqual(window["latest_ms"], 190.0)
        self.assertEqual(window["fire_at_ms"], 180.0)
        self.assertEqual(window["repetitions"], 3)
        self.assertFalse(window["thin"])

    def test_thin_window_below_three_repetitions(self):
        window = p22.compute_window([180.0])
        self.assertTrue(window["thin"])
        self.assertEqual(window["repetitions"], 1)


class MovesetStoreTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._dir.name, "playbooks.json")
        self.store = PlaybookStore(self.path)

    def tearDown(self):
        self._dir.cleanup()

    def test_save_get_round_trip(self):
        table = _table_with_tell()
        saved = self.store.save_moveset(table)
        self.assertTrue(saved["saved"])
        got = self.store.get_moveset("sekiro.exe", "genichiro")
        self.assertEqual(got["opponent"], "genichiro")
        self.assertEqual(got["tells"][0]["id"], "overhead")
        # The getter returns a copy — mutating it must not
        # mutate the stored table.
        got["tells"][0]["id"] = "tampered"
        self.assertEqual(
            self.store.get_moveset("sekiro.exe", "genichiro")
            ["tells"][0]["id"], "overhead")

    def test_malformed_table_refused(self):
        self.assertFalse(self.store.save_moveset({})["saved"])
        self.assertFalse(self.store.save_moveset(
            {"app": "a", "opponent": "b", "tells": "nope"})["saved"])

    def test_unproven_table_not_reusable(self):
        self.store.save_moveset(_table_with_tell())
        reused = self.store.reuse_moveset("sekiro.exe", "genichiro")
        self.assertFalse(reused["ok"])
        self.assertIn("practise", reused["reason"])

    def test_proven_table_reusable(self):
        table = _table_with_tell()
        table["status"] = "proven"
        for tell in table["tells"]:
            tell["status"] = "proven"
        self.store.save_moveset(table)
        reused = self.store.reuse_moveset("sekiro.exe", "genichiro")
        self.assertTrue(reused["ok"])

    def test_forget_per_tell_and_per_table(self):
        table = _table_with_tell()
        p22.record_tell_observation(
            table, "sweep", features=FEATURES,
            intervals_ms=[200.0, 210.0, 220.0], response=RESPONSE)
        self.store.save_moveset(table)
        self.assertTrue(self.store.forget_moveset(
            "sekiro.exe", "genichiro", tell_id="sweep"))
        got = self.store.get_moveset("sekiro.exe", "genichiro")
        self.assertEqual([t["id"] for t in got["tells"]],
                         ["overhead"])
        self.assertEqual(got["version"], table["version"] + 1)
        self.assertTrue(self.store.forget_moveset(
            "sekiro.exe", "genichiro"))
        self.assertIsNone(
            self.store.get_moveset("sekiro.exe", "genichiro"))

    def test_strike_demotion(self):
        self.store.save_moveset(_table_with_tell())
        struck = self.store.strike_moveset(
            "sekiro.exe", "genichiro", "failed definitively")
        self.assertTrue(struck["struck"])
        self.assertEqual(
            self.store.get_moveset("sekiro.exe", "genichiro")
            ["status"], "struck")

    def test_persistence_across_load(self):
        self.store.save_moveset(_table_with_tell())
        notes, book = load_playbook(self.path)
        got = book.get_moveset("sekiro.exe", "genichiro")
        self.assertIsNotNone(got)
        self.assertEqual(got["tells"][0]["id"], "overhead")
        self.assertEqual(book.list_movesets()[0]["tells"], 1)

    def test_run_allowed_bar(self):
        table = _table_with_tell()
        ok, reason = p22.run_allowed(table)
        self.assertFalse(ok)  # unproven tells
        self.assertIn("unproven", reason)
        for tell in table["tells"]:
            tell["status"] = "proven"
            tell["stats"].update({"n": 10, "hit": 9})
        table["status"] = "proven"
        self.assertEqual(table_reliability(table), 0.9)
        ok, _reason = p22.run_allowed(table)
        self.assertTrue(ok)


class PracticeSessionTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._dir.name, "playbooks.json")
        self.store = PlaybookStore(self.path)
        self.clock = FakeClock()
        p22._PHASE22_INJECT["store"] = self.store
        p22._PHASE22_INJECT["guard"] = lambda: None
        p22._PHASE22_INJECT["preflight"] = lambda title: (None, [])
        p22._PHASE22_INJECT["clock"] = self.clock
        # W-85: start() refuses without a frame source, so the
        # tests supply one — a static light frame. The watch
        # thread diffs it against itself (fraction 0), so it
        # never interferes with the manual observe_frame calls
        # below; marks still come only from those.
        p22._PHASE22_INJECT["frame_source"] = (
            lambda: {"ok": True, "frame": _light_frame()})

    def tearDown(self):
        session = p22._PRACTICE_SESSION
        if session is not None and session.started:
            session.stop()  # stops the watch thread
        p22._PHASE22_INJECT.clear()
        p22._PRACTICE_SESSION = None
        self._dir.cleanup()

    def _observe_change(self, delay_ms):
        """One changed frame, then the clock moves delay_ms."""
        img = _light_frame()
        img[200:240, 200:280] = 0
        session = p22._PRACTICE_SESSION
        session.observe_frame({"frame": img})
        self.clock.advance(delay_ms)

    def test_practice_records_tells_unproven_zero_hub_calls(self):
        started = json.loads(p22.mastery_practice_handler(
            "start", opponent="genichiro", app="sekiro.exe"))
        self.assertTrue(started["ok"], started)
        session = p22._PRACTICE_SESSION
        # Three repetitions of the overhead, ~170/190/180 ms
        # from the tell's first change to the owner's mark.
        for delay in (170.0, 190.0, 180.0):
            session.observe_frame({"frame": _light_frame()})
            self.clock.advance(16.7)
            self._observe_change(delay)
            marked = json.loads(p22.mastery_practice_handler(
                "mark", tell="overhead"))
            self.assertTrue(marked["ok"], marked)
        stopped = json.loads(p22.mastery_practice_handler("stop"))
        self.assertTrue(stopped["ok"], stopped)
        self.assertEqual(stopped["hub_calls"], 0)
        self.assertEqual(stopped["recorded"], ["overhead"])
        self.assertEqual(stopped["thin"], [])
        table = self.store.get_moveset("sekiro.exe", "genichiro")
        self.assertEqual(table["status"], "unproven")
        tell = table["tells"][0]
        self.assertEqual(tell["timing"]["repetitions"], 3)
        self.assertEqual(tell["timing"]["earliest_ms"], 170.0)
        self.assertEqual(tell["timing"]["latest_ms"], 190.0)

    def test_thin_window_marked_not_graduated(self):
        json.loads(p22.mastery_practice_handler(
            "start", opponent="genichiro", app="sekiro.exe"))
        session = p22._PRACTICE_SESSION
        session.observe_frame({"frame": _light_frame()})
        self.clock.advance(16.7)
        self._observe_change(180.0)
        json.loads(p22.mastery_practice_handler("mark", tell="sweep"))
        stopped = json.loads(p22.mastery_practice_handler("stop"))
        self.assertEqual(stopped["thin"], ["sweep"])
        table = self.store.get_moveset("sekiro.exe", "genichiro")
        self.assertTrue(table["tells"][0]["timing"]["thin"])

    def test_denylisted_window_refuses_before_recording(self):
        p22._PHASE22_INJECT["guard"] = lambda: (
            "Capture blocked: this window is on the denylist.")
        started = json.loads(p22.mastery_practice_handler(
            "start", opponent="genichiro", app="sekiro.exe"))
        self.assertFalse(started["ok"])
        self.assertIn("denylist", started["message"])
        self.assertIsNone(
            self.store.get_moveset("sekiro.exe", "genichiro"))

    def test_mark_without_a_session_refuses(self):
        marked = json.loads(p22.mastery_practice_handler(
            "mark", tell="overhead"))
        self.assertFalse(marked["ok"])

    def test_mark_with_no_change_on_screen_refuses(self):
        json.loads(p22.mastery_practice_handler(
            "start", opponent="genichiro", app="sekiro.exe"))
        session = p22._PRACTICE_SESSION
        session.observe_frame({"frame": _light_frame()})
        self.clock.advance(16.7)
        session.observe_frame({"frame": _light_frame()})
        marked = json.loads(p22.mastery_practice_handler(
            "mark", tell="overhead"))
        self.assertFalse(marked["ok"])
        self.assertIn("no change", marked["message"])


class ReviewRoundTests(unittest.TestCase):
    def test_late_failures_shift_earlier_one_step(self):
        table = _table_with_tell(fire_at=180.0)
        ledger = _ledger_for("overhead",
                             [("hit", 150.0)] * 8 + [("late", 500.0)] * 2)
        out = p22.review_round(table, ledger)
        decision = out["decisions"][0]
        self.assertEqual(decision["decision"], "shift_earlier")
        self.assertEqual(table["tells"][0]["timing"]["fire_at_ms"],
                         160.0)  # one 20 ms step, never more
        self.assertEqual(table["version"], 3)

    def test_early_failures_shift_later_never_tighten(self):
        table = _table_with_tell(fire_at=180.0)
        ledger = _ledger_for(
            "overhead",
            [("hit", 150.0)] * 15 + [("early", 50.0)] +
            [("unverified", None)] * 4)
        out = p22.review_round(table, ledger)
        self.assertEqual(out["decisions"][0]["decision"],
                         "shift_later")
        self.assertEqual(table["tells"][0]["timing"]["fire_at_ms"],
                         200.0)

    def test_false_positives_narrow_not_tighten(self):
        table = _table_with_tell(fire_at=180.0)
        ledger = _ledger_for(
            "overhead",
            [("hit", 150.0)] * 7 + [("early", 50.0)] * 2 +
            [("late", 500.0)])
        out = p22.review_round(table, ledger)
        self.assertEqual(out["decisions"][0]["decision"], "narrow")
        self.assertAlmostEqual(
            table["tells"][0]["features"][0]["value"], 13.2)

    def test_wrong_response_needs_owner_correction(self):
        table = _table_with_tell()
        ledger = _ledger_for(
            "overhead",
            [("hit", 150.0)] * 6 + [("wrong-response", 150.0)] * 4)
        out = p22.review_round(table, ledger)
        self.assertEqual(out["decisions"][0]["decision"],
                         "needs_correction")
        new_response = {"rule_id": "rule-overhead",
                        "action": {"kind": "press", "key": "lmb"},
                        "rung": "scancode"}
        out = p22.review_round(
            table, ledger,
            corrections={"overhead": new_response})
        self.assertEqual(out["decisions"][0]["decision"],
                         "swap_response")
        self.assertEqual(
            table["tells"][0]["response"]["action"]["key"], "lmb")

    def test_miss_means_reclimb_not_a_guess(self):
        table = _table_with_tell()
        ledger = _ledger_for(
            "overhead",
            [("hit", 150.0)] * 6 + [("miss", 150.0)] * 4)
        out = p22.review_round(table, ledger)
        self.assertEqual(out["decisions"][0]["decision"], "reclimb")

    def test_fewer_than_five_attempts_no_decision(self):
        table = _table_with_tell()
        ledger = _ledger_for("overhead", [("hit", 150.0)] * 3)
        out = p22.review_round(table, ledger)
        self.assertEqual(out["decisions"][0]["decision"], "no_data")

    def test_stale_window_below_loop_p99(self):
        table = _table_with_tell()
        ledger = _ledger_for("overhead", [("hit", 150.0)] * 10)
        out = p22.review_round(table, ledger, loop_p99_ms=500.0)
        self.assertEqual(out["decisions"][0]["decision"], "stale")
        self.assertEqual(table["tells"][0]["status"], "stale")

    def test_bad_change_is_reverted_next_review(self):
        table = _table_with_tell(fire_at=180.0)
        ledger = _ledger_for("overhead",
                             [("hit", 150.0)] * 8 + [("late", 500.0)] * 2)
        first = p22.review_round(table, ledger)
        self.assertEqual(first["decisions"][0]["decision"],
                         "shift_earlier")
        self.assertEqual(table["tells"][0]["timing"]["fire_at_ms"],
                         160.0)
        # Round 2 got WORSE after the shift: revert.
        worse = _ledger_for("overhead",
                            [("hit", 150.0)] * 6 +
                            [("late", 500.0)] * 4)
        second = p22.review_round(table, worse)
        self.assertEqual(second["decisions"][0]["decision"], "revert")
        self.assertEqual(table["tells"][0]["timing"]["fire_at_ms"],
                         180.0)

    def test_three_reviews_no_improvement_records_floor(self):
        table = _table_with_tell(fire_at=180.0)
        for _ in range(3):
            ledger = _ledger_for(
                "overhead",
                [("hit", 200.0)] * 8 + [("late", 500.0)] * 2)
            out = p22.review_round(table, ledger)
        # Fourth review: the stop rule fires.
        ledger = _ledger_for(
            "overhead",
            [("hit", 200.0)] * 8 + [("late", 500.0)] * 2)
        out = p22.review_round(table, ledger)
        self.assertEqual(out["decisions"][0]["decision"], "floor")
        tightening = table["tells"][0]["tightening"]
        self.assertIsNotNone(tightening["floor_p95_ms"])
        self.assertEqual(tightening["floor_hit_rate"], 0.8)

    def test_two_good_rounds_graduate_the_tell(self):
        table = _table_with_tell()
        for _ in range(2):
            ledger = _ledger_for("overhead", [("hit", 120.0)] * 10)
            out = p22.review_round(table, ledger)
        self.assertEqual(table["tells"][0]["status"], "proven")
        self.assertEqual(table["status"], "proven")

    def test_review_cycle_turn_is_a_live_chain_turn(self):
        store = self.store = PlaybookStore(
            os.path.join(tempfile.mkdtemp(), "playbooks.json"))
        table = _table_with_tell()
        store.save_moveset(table)
        ledger = _ledger_for("overhead",
                             [("hit", 150.0)] * 8 + [("late", 500.0)] * 2)
        turned = p22.review_cycle_turn(store, table, ledger)
        self.assertEqual(turned["status"], "completed")
        self.assertEqual(turned["steps_completed"], 4)
        review = turned["review"]
        self.assertEqual(review["decisions"][0]["decision"],
                         "shift_earlier")
        saved = store.get_moveset("sekiro.exe", "genichiro")
        self.assertEqual(saved["version"], table["version"])
        self.assertIn("shift_earlier", review["summary"])


class ReportTests(unittest.TestCase):
    def test_format_reaction_is_a_distribution_never_bare(self):
        stats = {"n": 340, "reaction_ms": {
            "p50": 61.0, "p95": 118.0, "p99": 240.0, "worst": 310.0,
            "count_over": 2}}
        text = p22.format_reaction("overhead", stats)
        for token in ("p50 61 ms", "p95 118 ms", "p99 240 ms",
                      "worst 310 ms", "2 over the 100 ms budget",
                      "in 340 attempts"):
            self.assertIn(token, text)

    def test_fit_table_three_verdicts(self):
        rows = p22.fit_table([
            {"name": "dino", "budget_ms": 100.0,
             "p99_ms": 80.0, "worst_ms": 90.0},
            {"name": "clicker", "budget_ms": 100.0,
             "p99_ms": 80.0, "worst_ms": 250.0},
            {"name": "boss", "budget_ms": 100.0,
             "p99_ms": 140.0, "worst_ms": 300.0},
            {"name": "unmeasured", "budget_ms": 100.0,
             "p99_ms": None, "worst_ms": None},
        ])
        verdicts = [r["verdict"] for r in rows]
        self.assertEqual(verdicts, [
            "FITS", "FITS AT p99, NOT AT WORST", "DOES NOT FIT",
            "UNMEASURED"])

    def test_distribution_report_from_ring_and_ledger(self):
        timings = {"iterations": 10, "stages": {
            "step_ms": {"p50": 10.0, "p95": 12.0, "p99": 40.0,
                        "worst": 41.0, "count_over": 1, "n": 10}},
            "reaction_ms": {"p50": 61.0, "p95": 118.0, "p99": 240.0,
                            "worst": 310.0, "count_over": 2, "n": 10}}
        ledger = _ledger_for("overhead", [("hit", 61.0)] * 10)
        report = p22.distribution_report(timings, ledger.summary())
        self.assertEqual(report["stages"]["step_ms"]["worst"], 41.0)
        self.assertEqual(report["per_tell"]["overhead"]["hit_rate"],
                         1.0)


class CorrectionClassifierTests(unittest.TestCase):
    def test_timing_correction(self):
        self.assertEqual(
            p22.classify_mastery_utterance("parry earlier"),
            "timing_correction")
        self.assertEqual(
            p22.classify_mastery_utterance("you're jumping too soon"),
            "timing_correction")

    def test_tell_correction(self):
        self.assertEqual(
            p22.classify_mastery_utterance(
                "no — that's the sweep, not the thrust"),
            "tell_correction")

    def test_not_a_mastery_correction(self):
        self.assertIsNone(
            p22.classify_mastery_utterance("book a flight to Goa"))
        self.assertIsNone(p22.classify_mastery_utterance(""))
        result = p22.apply_mastery_correction(
            None, app="sekiro.exe", opponent="genichiro",
            text="book a flight to Goa")
        self.assertIsNone(result["kind"])
        self.assertFalse(result["recorded"])


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._dir.name, "playbooks.json")
        self.store = PlaybookStore(self.path)
        self.store.save_moveset(_table_with_tell())
        p22._PHASE22_INJECT["store"] = self.store
        ledger = _ledger_for("overhead",
                             [("hit", 150.0)] * 8 + [("late", 500.0)] * 2)
        p22._PHASE22_INJECT["ledger"] = ledger
        p22._PHASE22_INJECT["timings"] = {
            "iterations": 10,
            "stages": {"step_ms": {"p50": 10.0, "p95": 12.0,
                                   "p99": 40.0, "worst": 41.0,
                                   "count_over": 1, "n": 10}},
            "reaction_ms": {"p50": 61.0, "p95": 118.0, "p99": 240.0,
                            "worst": 310.0, "count_over": 2, "n": 10}}

    def tearDown(self):
        p22._PHASE22_INJECT.clear()
        p22._LAST_REVIEW = None
        self._dir.cleanup()

    def test_review_handler_runs_the_cycle(self):
        out = json.loads(p22.mastery_review_handler(
            "review", opponent="genichiro", app="sekiro.exe"))
        self.assertTrue(out["ok"], out)
        self.assertIn("shift_earlier", out["message"])
        self.assertEqual(out["decisions"][0]["decision"],
                         "shift_earlier")

    def test_review_handler_without_ledger_refuses(self):
        p22._PHASE22_INJECT["ledger"] = AttemptLedger()
        out = json.loads(p22.mastery_review_handler(
            "review", opponent="genichiro", app="sekiro.exe"))
        self.assertFalse(out["ok"])
        self.assertIn("ledger", out["message"])

    def test_ledger_handler_reads_per_tell(self):
        out = json.loads(p22.mastery_ledger_handler(tell="overhead"))
        self.assertTrue(out["ok"], out)
        self.assertIn("p50", out["message"])
        self.assertIn("p99", out["message"])
        self.assertEqual(out["stats"]["hit_rate"], 0.8)

    def test_report_handler_fits_and_misses(self):
        out = json.loads(p22.mastery_report_handler())
        self.assertTrue(out["ok"], out)
        verdicts = [row["verdict"] for row in out["fit_table"]]
        # Reaction p99 240 ms vs the 100 ms budget, and step
        # p99 40 ms vs the 30 ms budget: both miss, and the
        # report must name both honestly (D-B3 — the budget is
        # never quietly raised to fit a measurement).
        self.assertEqual(verdicts, ["DOES NOT FIT", "DOES NOT FIT"])
        self.assertEqual(out["fit_counts"]["DOES NOT FIT"], 2)

    def test_table_handler_show_list_forget(self):
        shown = json.loads(p22.mastery_table_handler(
            "show", opponent="genichiro", app="sekiro.exe"))
        self.assertTrue(shown["ok"], shown)
        self.assertIn("overhead", shown["message"])
        listed = json.loads(p22.mastery_table_handler("list"))
        self.assertTrue(listed["ok"])
        self.assertEqual(len(listed["tables"]), 1)
        forgotten = json.loads(p22.mastery_table_handler(
            "forget", opponent="genichiro", app="sekiro.exe",
            tell="overhead"))
        self.assertTrue(forgotten["ok"], forgotten)
        table = self.store.get_moveset("sekiro.exe", "genichiro")
        self.assertEqual(table["tells"], [])


if __name__ == "__main__":
    unittest.main()
