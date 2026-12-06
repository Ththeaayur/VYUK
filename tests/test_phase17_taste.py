"""Phase 17, Item 17.3 — TASTE AND JUDGMENT.

Headless tests for the preference layer (plan §3): a preference
is a learned fact WITH evidence (D1), low-stakes defaults are
announced (D2), high-stakes taste asks through the confirm gate
(D3), taste never overrides correctness/safety/gates (D4),
conflicts are surfaced never silently resolved (D5), and the
§3f ceiling is carried, not built around.

Lab leg only. The voice-alone field leg (Proofs 3A–3D) is OWED
on the user's real Windows PC (plan §10c).
"""

import os
import pathlib
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
_PKGROOT = ROOT / ".pkgroot"
if _PKGROOT.is_dir() and str(_PKGROOT) not in sys.path:
    sys.path.insert(0, str(_PKGROOT))

from core.memory import learning as learn  # noqa: E402
from core.memory import memory_files as mf  # noqa: E402
from core.memory.memory import MemoryStore  # noqa: E402
from core.memory.playbook_store import PlaybookStore  # noqa: E402

WORD_STEPS = [{"tool": "open_app", "args": {"app": "word"},
               "description": "open word"}]
NOTEPAD_STEPS = [{"tool": "open_app", "args": {"app": "notepad"},
                  "description": "open notepad"}]


class TasteStoreMixin:
    """A temp memory store (DB + file mirror + learning feed)
    swapped in for learning.py, restored on tearDown — the
    test_miss_learning_w6 pattern, plus the file-mirror
    override (Phase 15, 15.5 seam)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._tmp_path = pathlib.Path(self._tmp.name)
        self._orig_store = learn.memory_store
        learn.memory_store = MemoryStore(
            self._tmp_path / "assistant.db")
        mf.set_memories_dir(self._tmp_path / "memories")
        self._orig_feed = os.environ.get("VYUK_LEARNING_FEED_DIR")
        os.environ["VYUK_LEARNING_FEED_DIR"] = str(
            self._tmp_path / "feed")
        self.book = PlaybookStore(self._tmp_path / "playbooks.json")

    def tearDown(self):
        learn.memory_store = self._orig_store
        mf.set_memories_dir(None)
        if self._orig_feed is None:
            os.environ.pop("VYUK_LEARNING_FEED_DIR", None)
        else:
            os.environ["VYUK_LEARNING_FEED_DIR"] = self._orig_feed
        self._tmp.cleanup()

    def _record_word_pref(self):
        return learn.record_preference(
            "I prefer Word over Notepad for morning notes.")


# ---------------------------------------------------------------------------
# D1 — a preference is a fact with evidence
# ---------------------------------------------------------------------------

class RecordPreferenceTests(TasteStoreMixin, unittest.TestCase):
    def test_first_statement_is_evidence_one_not_trusted(self):
        result = self._record_word_pref()
        self.assertTrue(result["recorded"])
        self.assertEqual(result["evidence"], 1)
        self.assertFalse(result["trusted"])
        self.assertFalse(result["refused"])
        prefs = learn.get_preferences()
        self.assertEqual(len(prefs), 1)
        pref = prefs[0]
        self.assertEqual(pref["preferred"], "Word")
        self.assertEqual(pref["rejected"], "Notepad")
        self.assertEqual(pref["task"], "morning notes")
        self.assertEqual(pref["evidence"], 1)
        self.assertFalse(pref["trusted"])
        self.assertFalse(pref["stale"])
        self.assertEqual(pref["display"], "you like Word over "
                         "Notepad for morning notes")

    def test_evidence_lives_in_file_frontmatter_provenance(self):
        self._record_word_pref()
        record = mf.read_fact("learned", "likes_word_over_notepad")
        self.assertIsNotNone(record)
        self.assertIn("taste:evidence=1",
                      record.get("provenance", ""))
        self.assertEqual(record.get("value"),
                         "Word over Notepad for morning notes")
        # The DB row is the fact; the file record is its
        # provenance half — the prompt path still sees one fact.
        self.assertEqual(len(learn.get_learned_facts()), 1)

    def test_restatement_is_the_second_transfer(self):
        first = self._record_word_pref()
        self.assertEqual(first["evidence"], 1)
        second = self._record_word_pref()
        self.assertTrue(second["recorded"])
        self.assertEqual(second["evidence"], 2)
        self.assertTrue(second["trusted"])
        prefs = learn.get_preferences()
        self.assertEqual(prefs[0]["evidence"], 2)
        self.assertTrue(prefs[0]["trusted"])
        # Still one fact, not two — a restatement bumps, never
        # duplicates.
        self.assertEqual(len(learn.get_learned_facts()), 1)

    def test_confirm_grows_evidence_and_trusts(self):
        self._record_word_pref()
        result = learn.confirm_preference("likes_word_over_notepad")
        self.assertTrue(result["confirmed"])
        self.assertEqual(result["evidence"], 2)
        self.assertTrue(result["trusted"])
        self.assertTrue(learn.get_preferences()[0]["trusted"])

    def test_confirm_unknown_key_is_honest_no(self):
        result = learn.confirm_preference("likes_no_such_thing")
        self.assertFalse(result["confirmed"])
        self.assertEqual(result["evidence"], 0)

    def test_replacement_value_resets_evidence(self):
        self._record_word_pref()
        self._record_word_pref()  # evidence 2, trusted
        # A different preference under the SAME key (same first
        # three words) is a correction of the like, not a
        # restatement — the old count belonged to the old value.
        result = learn.record_preference(
            "I prefer Word over Notepad for evening notes.")
        self.assertTrue(result["recorded"])
        self.assertEqual(result["evidence"], 1)
        self.assertFalse(result["trusted"])

    def test_migration_never_regresses_evidence(self):
        # migrate_from_db skips a file record holding the same
        # value (skipped_existing) — the provenance marker
        # survives a migration re-run.
        from core.memory.memory_files import migrate_from_db

        self._record_word_pref()
        self._record_word_pref()
        receipt = migrate_from_db(str(self._tmp_path / "assistant.db"))
        self.assertTrue(receipt.get("verified"))
        record = mf.read_fact("learned", "likes_word_over_notepad")
        self.assertIn("taste:evidence=2",
                      record.get("provenance", ""))

    def test_parse_preference_value_shapes(self):
        self.assertEqual(
            learn.parse_preference_value(
                "Word over Notepad for morning notes"),
            ("Word", "Notepad", "morning notes"))
        self.assertEqual(
            learn.parse_preference_value("Word for notes"),
            ("Word", "", "notes"))
        self.assertEqual(
            learn.parse_preference_value(
                "always use Word for morning notes"),
            ("Word", "", "morning notes"))
        self.assertEqual(
            learn.parse_preference_value("black coffee"),
            ("black coffee", "", ""))

    def test_preference_for_task_matches_reworded_ask(self):
        self._record_word_pref()
        self._record_word_pref()  # trusted
        pref = learn.preference_for_task("do my morning notes",
                                         trusted_only=True)
        self.assertIsNotNone(pref)
        self.assertEqual(pref["preferred"], "Word")
        # Untrusted preferences do not cover a task when only
        # trusted ones are asked for.
        other = learn.record_preference(
            "I prefer Excel over Sheets for budgets.")
        self.assertEqual(other["evidence"], 1)
        self.assertIsNone(learn.preference_for_task(
            "budgets", trusted_only=True))
        self.assertIsNotNone(learn.preference_for_task("budgets"))

    def test_lessons_it_steers_is_derived_not_stored(self):
        self.book.add("morning notes", WORD_STEPS,
                      proof_job_id="task:1")
        self.book.add("evening notes", NOTEPAD_STEPS,
                      proof_job_id="task:2")
        self._record_word_pref()
        prefs = learn.get_preferences(playbook=self.book)
        self.assertEqual(prefs[0]["lessons_it_steers"],
                         ["morning notes"])
        # An unproven lesson never steers (reuse refuses it).
        self.book.add("weekly report", WORD_STEPS,
                      failure="tried, failed")
        prefs = learn.get_preferences(playbook=self.book)
        self.assertEqual(prefs[0]["lessons_it_steers"],
                         ["morning notes"])


# ---------------------------------------------------------------------------
# D4 — taste never overrides correctness, safety, or the gate stack
# ---------------------------------------------------------------------------

class RefusalTests(TasteStoreMixin, unittest.TestCase):
    def test_deletion_preference_refused_at_record_time(self):
        result = learn.record_preference(
            "I prefer delete over keep for old files.")
        self.assertFalse(result["recorded"])
        self.assertTrue(result["refused"])
        self.assertIn("delete", result["reason"])
        self.assertEqual(learn.get_preferences(), [])
        self.assertEqual(learn.get_learned_facts(), [])

    def test_captcha_preference_refused(self):
        result = learn.record_preference(
            "I prefer solving the captcha myself for logins.")
        self.assertTrue(result["refused"])
        self.assertEqual(learn.get_preferences(), [])

    def test_skip_verification_preference_refused(self):
        for statement in (
                "I prefer to skip verification for quick tasks.",
                "I prefer Word without verification for notes."):
            result = learn.record_preference(statement)
            self.assertTrue(result["refused"], statement)
        self.assertEqual(learn.get_preferences(), [])

    def test_password_manager_preference_is_not_refused(self):
        # "password" as a word is not a secret — preferring a
        # password manager is a legitimate preference. Only a
        # secret-SHAPED value is refused (the L-30 rule).
        result = learn.record_preference(
            "I prefer 1Password over KeePass for logins.")
        self.assertTrue(result["recorded"])

    def test_refusal_reason_names_the_rule(self):
        self.assertIn("never recorded",
                      learn.refuse_preference_reason(
                          "I prefer delete over keep for files."))
        self.assertEqual(
            learn.refuse_preference_reason(
                "I prefer Word over Notepad for notes."), "")


# ---------------------------------------------------------------------------
# D5 — conflicts are surfaced, never silently resolved; decay
# ---------------------------------------------------------------------------

class ConflictAndDecayTests(TasteStoreMixin, unittest.TestCase):
    def test_opposite_preferences_are_a_conflict_not_a_resolution(self):
        self._record_word_pref()
        learn.record_preference(
            "I prefer Notepad over Word for morning notes.")
        prefs = learn.get_preferences()
        self.assertEqual(len(prefs), 2)
        self.assertEqual(prefs[0]["conflicts"], [prefs[1]["key"]])
        self.assertEqual(prefs[1]["conflicts"], [prefs[0]["key"]])
        conflicts = learn.find_preference_conflicts(prefs)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["kind"], "opposite-preferences")
        self.assertIn("Word", conflicts[0]["question"])
        self.assertIn("Notepad", conflicts[0]["question"])
        # Neither preference is trusted yet — and neither was
        # silently dropped: both facts still stand.
        self.assertEqual(len(learn.get_learned_facts()), 2)

    def test_preference_vs_lesson_conflict_is_surfaced(self):
        self._record_word_pref()
        self._record_word_pref()  # trusted
        self.book.add("morning notes", NOTEPAD_STEPS,
                      proof_job_id="task:1")
        prefs = learn.get_preferences(playbook=self.book)
        conflicts = learn.find_preference_conflicts(
            prefs, playbook=self.book)
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["kind"], "preference-vs-lesson")
        self.assertEqual(conflicts[0]["lesson"], "morning notes")
        self.assertIn("Word", conflicts[0]["question"])

    def test_resolve_conflict_strikes_the_loser(self):
        self._record_word_pref()
        learn.record_preference(
            "I prefer Notepad over Word for morning notes.")
        prefs = learn.get_preferences()
        word_key = next(p["key"] for p in prefs
                        if p["preferred"] == "Word")
        notepad_key = next(p["key"] for p in prefs
                           if p["preferred"] == "Notepad")
        result = learn.resolve_preference_conflict(word_key,
                                                   notepad_key)
        self.assertTrue(result["resolved"])
        remaining = learn.get_preferences()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["key"], word_key)
        # The owner's answer is a confirmation: the winner's
        # evidence grew.
        self.assertEqual(remaining[0]["evidence"], 2)
        self.assertTrue(remaining[0]["trusted"])

    def test_stale_trusted_preference_is_not_trusted(self):
        self._record_word_pref()
        self._record_word_pref()  # evidence 2, trusted
        # Age the file record past its due date: last_verified
        # long ago, due date in the past.
        record = mf.read_fact("learned", "likes_word_over_notepad")
        record["last_verified"] = "2026-01-01"
        record["due_date"] = "2026-01-08"
        mf.write_fact(record)
        prefs = learn.get_preferences(today="2026-12-06")
        self.assertEqual(prefs[0]["evidence"], 2)
        self.assertTrue(prefs[0]["stale"])
        self.assertFalse(prefs[0]["trusted"])

    def test_forget_preference_removes_fact_and_evidence(self):
        self._record_word_pref()
        self._record_word_pref()
        pref = learn.get_preferences()[0]
        result = learn.forget_preference(pref["id"])
        self.assertTrue(result["forgotten"])
        self.assertEqual(learn.get_preferences(), [])
        self.assertIsNone(mf.read_fact(
            "learned", "likes_word_over_notepad"))
        # The next request finds no preference: it asks again
        # (Proof 3B shape) instead of applying a deleted one.
        self.assertIsNone(learn.preference_for_task("morning notes"))

    def test_forget_unknown_id_is_honest_no(self):
        result = learn.forget_preference(999999)
        self.assertFalse(result["forgotten"])


# ---------------------------------------------------------------------------
# D1 at the recall point — steering, and the verified-run transfer
# ---------------------------------------------------------------------------

from core.brain import task_learning as tl  # noqa: E402


class SteeringTests(TasteStoreMixin, unittest.TestCase):
    def _recall(self, query):
        return self.book.recall(query)

    def test_recalled_lesson_using_preferred_option_is_announced(self):
        self.book.add("morning notes", WORD_STEPS,
                      proof_job_id="task:1")
        self._record_word_pref()
        self._record_word_pref()  # trusted
        result = tl.steer_recall_with_preference(
            self.book, query="morning notes",
            lookup=self._recall("morning notes"))
        self.assertTrue(result["applied"])
        self.assertFalse(result["steered"])
        self.assertIn("as you prefer", result["announcement"])
        self.assertIn("Word", result["announcement"])

    def test_trusted_preference_steers_to_the_matching_lesson(self):
        self.book.add("morning notes", NOTEPAD_STEPS,
                      proof_job_id="task:1")
        self.book.add("morning notes word", WORD_STEPS,
                      proof_job_id="task:2")
        self._record_word_pref()
        self._record_word_pref()  # trusted
        result = tl.steer_recall_with_preference(
            self.book, query="morning notes",
            lookup=self._recall("morning notes"))
        self.assertTrue(result["applied"])
        self.assertTrue(result["steered"])
        self.assertEqual(result["matched_name"], "morning notes word")
        self.assertEqual(result["lookup"]["steps"], WORD_STEPS)
        self.assertIn("prefer", result["announcement"])

    def test_contradiction_without_an_alternative_is_surfaced(self):
        self.book.add("morning notes", NOTEPAD_STEPS,
                      proof_job_id="task:1")
        self._record_word_pref()
        self._record_word_pref()  # trusted
        result = tl.steer_recall_with_preference(
            self.book, query="morning notes",
            lookup=self._recall("morning notes"))
        self.assertFalse(result["applied"])
        self.assertFalse(result["steered"])
        # The run proceeds with the recalled lesson — the
        # conflict is surfaced, not silently resolved.
        self.assertEqual(result["lookup"]["steps"], NOTEPAD_STEPS)
        self.assertIsNotNone(result["conflict"])
        self.assertEqual(result["conflict"]["kind"],
                         "preference-vs-lesson")
        self.assertIn("say which to keep", result["announcement"])

    def test_untrusted_preference_steers_nothing(self):
        self.book.add("morning notes", NOTEPAD_STEPS,
                      proof_job_id="task:1")
        self.book.add("morning notes word", WORD_STEPS,
                      proof_job_id="task:2")
        self._record_word_pref()  # evidence 1 — a note, not a rule
        result = tl.steer_recall_with_preference(
            self.book, query="morning notes",
            lookup=self._recall("morning notes"))
        self.assertFalse(result["applied"])
        self.assertEqual(result["lookup"]["steps"], NOTEPAD_STEPS)

    def test_no_preference_leaves_the_lookup_untouched(self):
        self.book.add("morning notes", NOTEPAD_STEPS,
                      proof_job_id="task:1")
        lookup = self._recall("morning notes")
        result = tl.steer_recall_with_preference(
            self.book, query="morning notes", lookup=lookup)
        self.assertFalse(result["applied"])
        self.assertEqual(result["lookup"], lookup)
        self.assertEqual(result["announcement"], "")

    def test_unproven_lesson_is_never_a_steer_target(self):
        self.book.add("morning notes", NOTEPAD_STEPS,
                      proof_job_id="task:1")
        self.book.add("morning notes word", WORD_STEPS,
                      failure="tried, failed")  # unproven
        self._record_word_pref()
        self._record_word_pref()  # trusted
        result = tl.steer_recall_with_preference(
            self.book, query="morning notes",
            lookup=self._recall("morning notes"))
        self.assertFalse(result["steered"])
        self.assertIsNotNone(result["conflict"])

    def test_verified_lesson_confirms_the_preference(self):
        # Proof 3A, headless half: a correction is recorded
        # (evidence 1), the corrected run verifies, the proven
        # lesson confirms the preference (evidence 2, trusted).
        self._record_word_pref()
        written = tl.record_task_lesson(
            self.book, name="morning notes", steps=WORD_STEPS,
            outcome="completed", goal_verdict={"verdict": "met"},
            proof_job_id="task:9")
        self.assertTrue(written["written"])
        self.assertTrue(written["proven"])
        self.assertEqual(written["preference_confirmed"],
                         ["likes_word_over_notepad"])
        self.assertTrue(learn.get_preferences()[0]["trusted"])

    def test_unverified_success_never_confirms(self):
        self._record_word_pref()
        written = tl.record_task_lesson(
            self.book, name="morning notes", steps=WORD_STEPS,
            outcome="completed",
            goal_verdict={"verdict": "unverifiable"},
            proof_job_id="task:9")
        self.assertFalse(written["written"])
        self.assertEqual(learn.get_preferences()[0]["evidence"], 1)

    def test_verified_run_using_rejected_option_confirms_nothing(self):
        self._record_word_pref()
        result = tl.confirm_preference_for_lesson(
            "morning notes", NOTEPAD_STEPS)
        self.assertEqual(result["confirmed"], [])
        self.assertIsNotNone(result["contradicted"])
        self.assertEqual(learn.get_preferences()[0]["evidence"], 1)


# ---------------------------------------------------------------------------
# D2/D3 — the taste loop as one decision
# ---------------------------------------------------------------------------

class DecideTests(TasteStoreMixin, unittest.TestCase):
    def test_trusted_preference_applies_without_asking(self):
        self._record_word_pref()
        self._record_word_pref()  # trusted
        asked = []
        result = tl.decide_taste_choice(
            "morning notes", ["Notepad", "Word"],
            default="Notepad", reversible=False,
            ask_fn=lambda q, o: asked.append((q, o)) or True)
        self.assertEqual(result["decision"], "preference")
        self.assertEqual(result["choice"], "Word")
        self.assertIn("as you prefer", result["announcement"])
        self.assertEqual(asked, [])  # never asked: it knew

    def test_low_stakes_default_is_announced_with_override(self):
        result = tl.decide_taste_choice(
            "morning notes", ["Notepad", "Word"],
            default="Notepad", reversible=True)
        self.assertEqual(result["decision"], "default")
        self.assertEqual(result["choice"], "Notepad")
        self.assertIn("I'll use Notepad", result["announcement"])
        self.assertIn("say 'use Word'", result["announcement"])
        self.assertFalse(result["recorded"])

    def test_high_stakes_ask_records_the_answer(self):
        result = tl.decide_taste_choice(
            "morning notes", ["Notepad", "Word"],
            default="Notepad", reversible=False,
            ask_fn=lambda q, o: True)
        self.assertEqual(result["decision"], "asked")
        self.assertEqual(result["choice"], "Notepad")
        self.assertTrue(result["recorded"])
        self.assertIn("There's no single right answer",
                      result["question"])
        self.assertIn("Notepad", result["question"])
        self.assertIn("Word", result["question"])
        # Asked once, remembered: the live run applies the answer
        # and verifies (the second transfer), so the next
        # identical request applies it without asking (Proof 3B).
        written = tl.record_task_lesson(
            self.book, name="morning notes", steps=NOTEPAD_STEPS,
            outcome="completed", goal_verdict={"verdict": "met"},
            proof_job_id="task:9")
        self.assertEqual(written["preference_confirmed"],
                         ["likes_notepad_over_word"])
        second = tl.decide_taste_choice(
            "morning notes", ["Notepad", "Word"],
            default="Notepad", reversible=False,
            ask_fn=lambda q, o: (_ for _ in ()).throw(
                AssertionError("must not ask again")))
        self.assertEqual(second["decision"], "preference")
        self.assertEqual(second["choice"], "Notepad")

    def test_high_stakes_decline_records_nothing(self):
        result = tl.decide_taste_choice(
            "morning notes", ["Notepad", "Word"],
            default="Notepad", reversible=False,
            ask_fn=lambda q, o: False)
        self.assertEqual(result["decision"], "declined")
        self.assertEqual(result["choice"], "Word")
        self.assertFalse(result["recorded"])
        self.assertEqual(learn.get_preferences(), [])

    def test_high_stakes_without_an_ask_channel_is_honest(self):
        result = tl.decide_taste_choice(
            "morning notes", ["Notepad", "Word"],
            default="Notepad", reversible=False, ask_fn=None)
        self.assertEqual(result["decision"], "ask_needed")
        self.assertIsNone(result["choice"])
        self.assertIn("no ask channel", result["reason"])
        # Never a silent default on an irreversible choice.
        self.assertNotIn("I'll use", result["announcement"])

    def test_stale_preference_is_reverified_not_trusted(self):
        self._record_word_pref()
        self._record_word_pref()  # trusted
        record = mf.read_fact("learned", "likes_word_over_notepad")
        record["last_verified"] = "2026-01-01"
        record["due_date"] = "2026-01-08"
        mf.write_fact(record)
        asked = []
        result = tl.decide_taste_choice(
            "morning notes", ["Notepad", "Word"],
            default="Notepad", reversible=False, today="2026-12-06",
            ask_fn=lambda q, o: asked.append((q, o)) or True)
        self.assertEqual(result["decision"], "asked")
        self.assertIn("still true", result["question"])
        self.assertEqual(result["choice"], "Word")
        self.assertTrue(result["recorded"])
        self.assertEqual(asked[0][1], "Word")

    def test_one_question_per_turn_never_a_chain(self):
        calls = []

        def ask(question, option):
            calls.append((question, option))
            return True

        result = tl.decide_taste_choice(
            "morning notes", ["Notepad", "Word", "Excel"],
            default="Notepad", reversible=False, ask_fn=ask)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["decision"], "asked")

    def test_fewer_than_two_options_is_an_error(self):
        result = tl.decide_taste_choice("morning notes", ["Word"])
        self.assertEqual(result["decision"], "error")
        result = tl.decide_taste_choice("morning notes", [])
        self.assertEqual(result["decision"], "error")


# ---------------------------------------------------------------------------
# The 10e correction hook, through the taste record path (D1/D4)
# ---------------------------------------------------------------------------

from core.brain import task_correction as corr  # noqa: E402


class CorrectionHookTests(TasteStoreMixin, unittest.TestCase):
    def test_correction_becomes_a_preference_with_evidence(self):
        # Proof 3A, headless half: "No — in Word, not Notepad"
        # mid-task records the preference fact (evidence 1);
        # a repeated correction is the second transfer.
        self.book.add("morning notes", NOTEPAD_STEPS,
                      proof_job_id="task:1")
        first = corr.record_correction(
            self.book, task_name="morning notes",
            correction_text="No — in Word, not Notepad")
        self.assertTrue(first["recorded"])
        self.assertTrue(first["noted"])
        self.assertTrue(first["fact_stored"])
        self.assertEqual(first["preference"],
                         "I prefer Word over Notepad for morning "
                         "notes.")
        self.assertEqual(learn.get_preferences()[0]["evidence"], 1)
        second = corr.record_correction(
            self.book, task_name="morning notes",
            correction_text="No — in Word, not Notepad")
        self.assertTrue(second["fact_stored"])
        self.assertTrue(learn.get_preferences()[0]["trusted"])

    def test_correction_naming_a_deletion_is_refused(self):
        self.book.add("morning notes", NOTEPAD_STEPS,
                      proof_job_id="task:1")
        result = corr.record_correction(
            self.book, task_name="morning notes",
            correction_text="No — delete it instead")
        # The note still lands (the correction is recorded);
        # the preference fact is refused at record time (D4).
        self.assertTrue(result["recorded"])
        self.assertTrue(result["noted"])
        self.assertFalse(result["fact_stored"])
        self.assertIn("delete", result["reason"])
        self.assertEqual(learn.get_preferences(), [])

    def test_correction_without_a_playbook_entry_keeps_the_fact(self):
        result = corr.record_correction(
            self.book, task_name="morning notes",
            correction_text="No — in Word, not Notepad")
        self.assertTrue(result["recorded"])
        self.assertFalse(result["noted"])
        self.assertTrue(result["fact_stored"])
        self.assertIn("preference fact only", result["reason"])


# ---------------------------------------------------------------------------
# The run_goal wire — steering at the live first-pick lookup
# ---------------------------------------------------------------------------

import asyncio  # noqa: E402

from core.brain import planner_rungoal as rg  # noqa: E402


class RunGoalSteeringTests(TasteStoreMixin, unittest.TestCase):
    def _run(self, goal_text):
        async def _pick(goal, observation, history):
            return {"done": "all done"}

        async def _obs():
            return {"fg": "fake", "windows": ["fake"], "texts": []}

        def _verify(expect_text, before, after, result_text):
            return ("met", "goal state observed")

        return asyncio.run(rg.run_goal(
            goal_text, pick_action=_pick, observe=_obs,
            verify_expect=_verify, playbook=self.book))

    def _click_steps(self, description):
        # click_anywhere steps: the M-24 filter drops them at
        # lookup, so nothing executes — the test proves the
        # lookup + the taste announcement, not a live click.
        return [{"tool": "click_anywhere", "args": {},
                 "description": description}]

    def test_trusted_preference_announced_at_the_live_lookup(self):
        self.book.add("morning notes",
                      self._click_steps("click word"),
                      proof_job_id="task:1")
        self._record_word_pref()
        self._record_word_pref()  # trusted
        result = self._run("morning notes")
        self.assertIn("Using Word, as you prefer for morning "
                      "notes", result)
        self.assertIn("Playbook matched for this goal", result)

    def test_trusted_preference_steers_the_live_lookup(self):
        self.book.add("morning notes",
                      self._click_steps("click notepad"),
                      proof_job_id="task:1")
        self.book.add("morning notes word",
                      self._click_steps("click word"),
                      proof_job_id="task:2")
        self._record_word_pref()
        self._record_word_pref()  # trusted
        result = self._run("morning notes")
        self.assertIn("You prefer Word for morning notes",
                      result)
        self.assertIn("morning notes word", result)

    def test_no_preference_means_no_taste_announcement(self):
        self.book.add("morning notes",
                      self._click_steps("click notepad"),
                      proof_job_id="task:1")
        result = self._run("morning notes")
        self.assertIn("Playbook matched for this goal", result)
        self.assertNotIn("prefer", result)


# ---------------------------------------------------------------------------
# The voice tools — ask_preference (T2) + preference_status (T0)
# ---------------------------------------------------------------------------

import json  # noqa: E402

from core import phase17_tools as p17  # noqa: E402


class FakeRegistry:
    def __init__(self):
        self.tools = {}

    def register(self, name, description, parameters, handler):
        self.tools[name] = {"description": description,
                            "parameters": parameters,
                            "handler": handler}


class ToolTests(TasteStoreMixin, unittest.TestCase):
    def setUp(self):
        TasteStoreMixin.setUp(self)
        self._orig_inject = dict(p17._PHASE17_INJECT)

    def tearDown(self):
        p17._PHASE17_INJECT.clear()
        p17._PHASE17_INJECT.update(self._orig_inject)
        TasteStoreMixin.tearDown(self)

    def _inject(self, ask_fn):
        p17._PHASE17_INJECT["taste"] = {
            "playbook_fn": lambda: self.book,
            "ask_fn": ask_fn,
            "preferences": None,
        }

    def _ask(self, task="morning notes", options="Word, Notepad",
             default="Word"):
        return json.loads(p17.ask_preference_handler(
            task=task, options=options, default=default))

    def test_yes_records_the_answer(self):
        self._inject(lambda q, o: True)
        result = self._ask()
        self.assertTrue(result["ok"])
        self.assertEqual(result["decision"], "asked")
        self.assertEqual(result["choice"], "Word")
        self.assertTrue(result["recorded"])
        self.assertIn("Noted", result["message"])
        prefs = learn.get_preferences()
        self.assertEqual(len(prefs), 1)
        self.assertEqual(prefs[0]["preferred"], "Word")

    def test_no_declines_and_records_nothing(self):
        self._inject(lambda q, o: False)
        result = self._ask()
        self.assertTrue(result["ok"])
        self.assertEqual(result["decision"], "declined")
        self.assertEqual(result["choice"], "Notepad")
        self.assertFalse(result["recorded"])
        self.assertEqual(learn.get_preferences(), [])

    def test_trusted_preference_is_applied_without_asking(self):
        self._record_word_pref()
        self._record_word_pref()  # trusted
        calls = []
        self._inject(lambda q, o: calls.append((q, o)) or True)
        result = self._ask()
        self.assertEqual(result["decision"], "preference")
        self.assertEqual(result["choice"], "Word")
        self.assertEqual(calls, [])

    def test_no_ask_channel_is_an_honest_no(self):
        self._inject(lambda q, o: None)  # no handler: could not ask
        result = self._ask()
        self.assertFalse(result["ok"])
        self.assertEqual(result["decision"], "ask_needed")
        self.assertIn("no confirmation handler", result["message"])
        self.assertIn("Word or Notepad", result["question"])

    def test_missing_task_or_options_is_an_error(self):
        self._inject(lambda q, o: True)
        self.assertFalse(json.loads(
            p17.ask_preference_handler(task="", options="Word, Notepad")
        )["ok"])
        self.assertFalse(json.loads(
            p17.ask_preference_handler(task="morning notes", options="Word")
        )["ok"])

    def test_wall_word_answer_is_refused_not_recorded(self):
        self._inject(lambda q, o: True)
        result = json.loads(p17.ask_preference_handler(
            task="old files", options="delete, keep", default="delete"))
        self.assertEqual(result["decision"], "asked")
        self.assertFalse(result["recorded"])
        self.assertIn("never recorded", result["message"])
        self.assertEqual(learn.get_preferences(), [])

    def test_answer_that_settles_a_conflict_drops_the_loser(self):
        self._record_word_pref()
        learn.record_preference(
            "I prefer Notepad over Word for morning notes.")
        self._inject(lambda q, o: True)
        result = self._ask()
        self.assertTrue(result["recorded"])
        self.assertIn("settles it", result["message"])
        remaining = learn.get_preferences()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["preferred"], "Word")
        self.assertTrue(remaining[0]["trusted"])

    def test_status_empty_is_honest(self):
        self._inject(lambda q, o: True)
        result = json.loads(p17.preference_status_handler())
        self.assertTrue(result["ok"])
        self.assertEqual(result["preferences"], [])
        self.assertIn("No preferences recorded yet", result["message"])

    def test_status_lists_evidence_trust_and_steering(self):
        self.book.add("morning notes", WORD_STEPS,
                      proof_job_id="task:1")
        self._record_word_pref()
        self._inject(lambda q, o: True)
        result = json.loads(p17.preference_status_handler())
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["preferences"]), 1)
        pref = result["preferences"][0]
        self.assertEqual(pref["evidence"], 1)
        self.assertFalse(pref["trusted"])
        self.assertEqual(pref["lessons_it_steers"], ["morning notes"])
        self.assertIn("evidence 1", result["message"])
        self.assertIn("not yet trusted", result["message"])
        self.assertIn("steers morning notes", result["message"])
        self.assertIn("No conflicts", result["message"])

    def test_status_surfaces_conflicts(self):
        self._record_word_pref()
        learn.record_preference(
            "I prefer Notepad over Word for morning notes.")
        self._inject(lambda q, o: True)
        result = json.loads(p17.preference_status_handler())
        self.assertEqual(len(result["conflicts"]), 1)
        self.assertIn("Conflicts to resolve", result["message"])
        self.assertIn("Which should I keep?", result["message"])

    def test_register_all_registers_both_tools(self):
        registry = FakeRegistry()
        p17.register_all(registry)
        self.assertIn("ask_preference", registry.tools)
        self.assertIn("preference_status", registry.tools)
        ask = registry.tools["ask_preference"]
        self.assertEqual(ask["parameters"]["required"],
                         ["task", "options"])
        self.assertIn("task",
                      ask["parameters"]["properties"])
        self.assertIn("options",
                      ask["parameters"]["properties"])
        status = registry.tools["preference_status"]
        self.assertEqual(status["parameters"]["properties"], {})
        self.assertTrue(callable(ask["handler"]))
        self.assertTrue(callable(status["handler"]))


if __name__ == "__main__":
    unittest.main()
