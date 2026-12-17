"""Wave 4e voice-path proofs (wiring-fix plan §3, rows W-01–W-05,
W-22–W-27, W-88, W-89).

Every test drives the real funnel (tools.execute), the way a voice
command does: no handler is called directly at the funnel boundary,
no injectable is passed there. The only fakes are the seams the
production code already owns (the temp DATA_DIR, the temp
flashcard/memory stores, the teach observer, the fake QSettings
store, the feedback opt-in) — the voice path itself is real,
including the confirm gate: a gated tool with no approval runs
nothing.

Row map:
  W-01  "Use my notes" -> the notes folder is ingested (use_my_notes)
  W-02  "Quiz me on my notes" -> grounded questions, answers checked
        (ask_my_notes / quiz_me_on_notes / make_flashcards_from_notes)
  W-03  "Watch me do this" -> the teach session records, stops, saves
        (teach_me / stop_teaching)
  W-04  "Go hands-free" -> confirmation exchange -> mode arms with the
        audible announcement (enter_hands_free; D-04)
  W-05  In hands-free mode, speak a command -> the loop handles the
        turn (try_live_hands_free_turn at the three live-turn sites)
  W-22  After a crash, next launch -> the dialog text + the offer
        (report_last_crash; the GUI dialog is gui/crash_dialog.py)
  W-23  Fresh install, first launch -> voice setup starts
        (first_launch_voice_setup + the _run_onboarding branch)
  W-24  "What can I say?" -> a useful answer from the real tool list
        (what_can_i_say)
  W-25  "Report a problem" / "I have an idea" -> built and filed
        (give_feedback)
  W-26  "Put me on early updates" -> opted in (join_early_updates)
  W-27  Drop a file, "Summarise this" -> the summary is of the
        dropped file (ask_about_file handed-file leg;
        forget_handed_file)
  W-88  "Did I miss any approvals?" -> the missed approvals, listed
        (missed_approvals)
  W-89  "Don't show the boot screen again" -> next boot, no boot
        screen (app_settings show_boot)
  NG-1  "What's the news?" -> the latest headlines, read aloud
        (get_news_headlines; audit 5 — the Home HUD's
        fetch_news_headlines, previously with no voice path)
"""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import core.confirm_gate as confirm_gate
from core import injection
from core import senses_log as _sl
from core.funnel.tools_gate import set_session_provenance
from core.funnel.tools_handlers import reset_tool_budget
from core.funnel.tools_registry import tools


def setUpModule():  # noqa: N802 -- unittest module hook
    # Merge to main #3 (2026-12-06): the funnel's tool-call safety
    # budget (120 calls / 60 s) is process-global. Without a
    # per-module reset, this file's calls add to the previous files'
    # when several voice test files run in one pytest process, and
    # the brake refuses later calls. Same pattern as the gate file
    # and test_wiring_wave3a_proof_chains.py.
    reset_tool_budget()


def tearDownModule():  # noqa: N802 -- unittest module hook
    reset_tool_budget()


def _call(name, args, approve=False):
    """One funnel call, the way a voice command makes it."""
    confirm_gate.clear_handler()
    if approve:
        confirm_gate.register_handler(lambda n, s: True)
    try:
        return tools.execute(name, dict(args))
    finally:
        confirm_gate.clear_handler()


def _result(payload):
    assert payload.get("status") == "success", payload
    return payload.get("result")


class _TmpData(unittest.TestCase):
    """A temp DATA_DIR (core.config patch) shared by the rows
    whose handlers read the real data dir."""

    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self._cfg = mock.patch("core.config.DATA_DIR",
                               self.data_dir)
        self._cfg.start()
        # The receipts store is a lazy per-process singleton whose
        # path resolves from DATA_DIR at construction: drop it
        # here so this test's funnel receipts land in the tmp dir
        # (not the real data/ file), and drop it again in
        # tearDown so the restored DATA_DIR is re-resolved — a
        # tmp-pointing singleton would strand every later funnel
        # receipt in the deleted tmp dir (this leaked into
        # test_loophole_batch5's PrivateModeStoreTests until the
        # tearDown reset was added; same shape as
        # tests/test_wave4a_voice.py).
        from core import tool_receipts as _tr

        self._tr = _tr
        _tr.reset_default()
        _sl.reset_session_state()
        # A voice turn the owner started (push-to-talk marks the
        # session "user"): without this the provenance lock gates
        # every state-changing tool, and the voice path is never
        # reached. Restored to "unknown" in tearDown so no other
        # suite inherits a proven session.
        set_session_provenance("user")

    def tearDown(self):
        set_session_provenance("unknown")
        _sl.reset_session_state()
        self._cfg.stop()
        self._tr.reset_default()
        self._tmp.cleanup()
        super().tearDown()


# ---------------------------------------------------------------------------
# W-01 / W-02 — study: "Use my notes" / "Quiz me on my notes"
# ---------------------------------------------------------------------------

NOTES_A = (
    "Photosynthesis converts sunlight into chemical energy "
    "inside chloroplasts.\n"
    "Chlorophyll absorbs blue and red wavelengths while "
    "reflecting green light strongly.\n"
    "Osmosis moves water molecules across a semipermeable "
    "membrane toward higher concentration.\n"
)

NOTES_B = (
    "Mitochondria generate adenosine triphosphate through "
    "cellular respiration.\n"
    "Glycolysis breaks glucose molecules into pyruvate inside "
    "the cytoplasm quickly.\n"
)


class _StudyMixin:
    """Fixture notes + a temp flashcard/memory store + a fresh
    study buddy (own registry + temp BKT model), so no test
    touches the real notes, the real deck, or the real model."""

    def _set_up_study(self):
        from core.brain import course_grounding as cg
        from core.brain import student_model as sm
        from core.memory import MemoryStore
        from core.study_wiring import StudyBuddy

        notes_dir = Path(tempfile.mkdtemp(prefix="wave4e_notes_"))
        self.addCleanup(lambda: __import__("shutil").rmtree(
            notes_dir, ignore_errors=True))
        (notes_dir / "biology.txt").write_text(NOTES_A,
                                               encoding="utf-8")
        (notes_dir / "cells.md").write_text(NOTES_B,
                                            encoding="utf-8")
        self.notes_dir = notes_dir
        store_dir = Path(tempfile.mkdtemp(prefix="wave4e_store_"))
        self.addCleanup(lambda: __import__("shutil").rmtree(
            store_dir, ignore_errors=True))
        self._mem_store = MemoryStore(store_dir / "assistant.db")
        self._store_patch = mock.patch.multiple(
            "core.skills_study_helpers",
            _store=mock.Mock(return_value=self._mem_store))
        self._store_patch.start()
        self.addCleanup(self._store_patch.stop)
        self._deck_patch = mock.patch(
            "core.skills_study_flashcards._store",
            return_value=self._mem_store)
        self._deck_patch.start()
        self.addCleanup(self._deck_patch.stop)
        # A fresh buddy per test: the session buddy's registry is
        # shared in-process, so a reused registry would carry
        # another test's cards into this test's quiz.
        from core import study_wiring as sw

        buddy = StudyBuddy(
            model=sm.StudentModel(self._mem_store),
            registry=cg.CourseRegistry())
        self._buddy_patch = mock.patch.object(
            sw, "_BUDDY", buddy)
        self._buddy_patch.start()
        self.addCleanup(self._buddy_patch.stop)
        self.buddy = buddy

    def _ingest(self):
        speech = _result(_call("use_my_notes", {
            "folder": str(self.notes_dir)}))
        self.assertIn("Ingested 2 file(s)", speech)
        self.assertIn("biology.txt", speech)
        injection.clear_taint(force=True)
        return speech


class TestStudyVoice(_TmpData, _StudyMixin, unittest.TestCase):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        self._set_up_study()

    def test_use_my_notes_ingests_the_folder(self):
        # W-01: "Use my notes" -> VYUK ingests the notes folder.
        speech = self._ingest()
        self.assertIn("Ask me about them", speech)
        self.assertTrue(self.buddy.sources())

    def test_use_my_notes_without_a_folder_uses_index_roots(self):
        # W-01, no folder: the already-indexed roots are ingested.
        # No roots chosen yet -> the honest no-material line, never
        # a scan of the disk.
        speech = _result(_call("use_my_notes", {}))
        self.assertIn("no notes", speech.lower())

    def test_ask_my_notes_answers_from_the_notes(self):
        # W-02: a question is answered from the notes, quoted with
        # its source — never invented.
        self._ingest()
        speech = _result(_call("ask_my_notes", {
            "question": "what is photosynthesis?"}))
        self.assertIn("Photosynthesis converts sunlight", speech)
        self.assertIn("biology.txt", speech)

    def test_ask_my_notes_outside_notes_is_honest(self):
        self._ingest()
        speech = _result(_call("ask_my_notes", {
            "question": "what is the capital of France?"}))
        self.assertIn("not in your notes", speech.lower())
        self.assertNotIn("Paris", speech)

    def test_quiz_me_on_notes_grounds_and_grades(self):
        # W-02: "Quiz me on my notes" -> questions drawn from the
        # notes, and question 1 is answerable — flashcard_answer
        # grades it against the notes.
        self._ingest()
        speech = _result(_call("quiz_me_on_notes", {}))
        self.assertIn("Quiz — from your notes only:", speech)
        self.assertIn("Answer question 1 with flashcard_answer",
                      speech)
        self.assertIn("biology.txt", speech)
        from core.skills_study_helpers import _state_get

        letter = _state_get("quiz_answer").strip()
        self.assertIn(letter, "ABCD")
        injection.clear_taint(force=True)
        graded = _result(_call("flashcard_answer", {"guess": letter}))
        self.assertIn("Right —", graded)

    def test_quiz_me_on_notes_with_topic(self):
        self._ingest()
        speech = _result(_call("quiz_me_on_notes", {
            "topic": "photosynthesis"}))
        self.assertIn("Quiz — from your notes only:", speech)

    def test_make_flashcards_from_notes_saves_the_deck(self):
        # W-02: flashcards are grounded in the notes AND saved to
        # the deck flashcard_review drills from.
        self._ingest()
        speech = _result(_call("make_flashcards_from_notes", {}))
        self.assertIn("Made 5 flashcard(s) from your notes", speech)
        self.assertIn("saved them to your deck", speech)
        from core.skills_study_helpers import _cards

        self.assertEqual(len(_cards()), 5)


# ---------------------------------------------------------------------------
# W-03 — teach: "Watch me do this"
# ---------------------------------------------------------------------------

class _FakeObserver:
    """A headless input observer: start succeeds, stop is a no-op.
    The real observer only runs on Windows (the field check); the
    funnel entry + session lifecycle is what this proves."""

    def __init__(self, on_event, control_resolver=None):
        self._on_event = on_event

    def start(self):
        return ""

    def stop(self):
        pass


class TestTeachVoice(_TmpData, unittest.TestCase):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        self._obs_patch = mock.patch(
            "core.teach_observer.WindowsInputObserver", _FakeObserver)
        self._obs_patch.start()
        self.addCleanup(self._obs_patch.stop)

    def tearDown(self):
        from core import teach_observer as _to

        if getattr(_to, "_SESSION", None) is not None:
            try:
                _to.cancel_teach_session()
            except Exception:  # noqa: BLE001 — teardown never fails
                pass
        super().tearDown()

    def test_teach_me_starts_and_stop_teaching_saves(self):
        # W-03: "Watch me do this" -> the session records; "stop
        # teaching" -> the steps are saved as a replayable routine.
        speech = _result(_call("teach_me", {"name": "file expenses"}))
        self.assertIn("Teaching is on", speech)
        from core import teach_observer as _to

        session = _to._SESSION
        self.assertIsNotNone(session)
        self.assertTrue(session.active)
        session.feed(_to.ObservedEvent(
            kind="click", x=100, y=200, control_name="Save",
            control_type="Button", window_title="Notepad"))
        saved = _result(_call("stop_teaching",
                              {"name": "file expenses"}))
        self.assertIn("Routine 'file expenses'", saved)
        self.assertIn("Replay it by voice", saved)

    def test_stop_teaching_with_nothing_recorded_is_honest(self):
        _result(_call("teach_me", {}))
        speech = _result(_call("stop_teaching", {}))
        self.assertIn("nothing was recorded to save", speech)

    def test_teach_me_on_linux_without_the_observer_is_honest(self):
        # The real observer refuses headless on Linux — the tool
        # returns that honest refusal, never a fake session.
        self._obs_patch.stop()
        try:
            from core.teach_observer import OBSERVER_UNAVAILABLE_TEXT

            speech = _result(_call("teach_me", {}))
            self.assertEqual(speech, OBSERVER_UNAVAILABLE_TEXT)
        finally:
            self._obs_patch.start()


# ---------------------------------------------------------------------------
# W-04 / W-05 — hands-free: "Go hands-free" / the in-mode loop
# ---------------------------------------------------------------------------

class TestHandsFreeVoice(_TmpData, unittest.TestCase):
    def test_enter_without_approval_runs_nothing(self):
        # W-04 / D-04: the arm is confirm-gated — no approval, no
        # mode. The provenance lock is not the reason (the session
        # is user-started): the confirm gate itself refuses.
        payload = _call("enter_hands_free", {})
        self.assertNotEqual(payload.get("status"), "success")
        from core.hands_free import load_mode

        self.assertFalse(load_mode().active)

    def test_enter_with_approval_arms_and_announces(self):
        # W-04 / D-04: "Go hands-free" -> explicit yes -> the mode
        # arms AND the announcement is the result (never silent).
        from core.hands_free import (
            HANDS_FREE_ARMED_LINE, load_mode)

        speech = _result(_call("enter_hands_free", {}, approve=True))
        self.assertEqual(speech, HANDS_FREE_ARMED_LINE)
        state = load_mode()
        self.assertTrue(state.active)
        self.assertEqual(state.entered_via, "voice-confirmed")

    def test_enter_when_already_on_says_so(self):
        _result(_call("enter_hands_free", {}, approve=True))
        speech = _result(_call("enter_hands_free", {}, approve=True))
        self.assertIn("already on", speech)

    def test_live_turn_arms_and_loops(self):
        # W-04/W-05: the live voice-turn matcher — "go hands-free"
        # consumes the turn and arms (with approval); in the mode,
        # "exit hands-free mode" consumes the turn and disarms; a
        # normal turn falls through; outside a voice turn nothing
        # matches.
        from core.hands_free import (
            HANDS_FREE_ARMED_LINE, load_mode, try_live_hands_free_turn)
        from core.voice_origin import voice_turn

        confirm_gate.clear_handler()
        confirm_gate.register_handler(lambda n, s: True)
        try:
            with voice_turn():
                consumed, message = try_live_hands_free_turn(
                    "go hands-free")
            self.assertTrue(consumed)
            self.assertEqual(message, HANDS_FREE_ARMED_LINE)
            self.assertTrue(load_mode().active)
            with voice_turn():
                consumed, message = try_live_hands_free_turn(
                    "exit hands-free mode")
            self.assertTrue(consumed)
            self.assertIn("Hands-free mode is off", message)
            self.assertFalse(load_mode().active)
            with voice_turn():
                consumed, _message = try_live_hands_free_turn(
                    "what time is it")
            self.assertFalse(consumed)
            consumed, _message = try_live_hands_free_turn(
                "go hands-free")
            self.assertFalse(consumed)
        finally:
            confirm_gate.clear_handler()
            self.assertFalse(load_mode().active)

    def test_live_turn_repeat_is_handled_in_mode(self):
        # W-05: in the mode, "say that again" is handled by the
        # loop (not silence, not a model turn).
        from core.hands_free import (
            enter_mode, load_mode, new_state, record_answer,
            save_mode, try_live_hands_free_turn)
        from core.voice_origin import voice_turn

        state = new_state()
        enter_mode(state, "gui-switch")
        record_answer(state, "The weather is sunny.")
        save_mode(state)
        self.assertTrue(load_mode().active)
        with voice_turn():
            consumed, message = try_live_hands_free_turn(
                "say that again")
        self.assertTrue(consumed)
        self.assertIn("sunny", message)


# ---------------------------------------------------------------------------
# W-22 — crash dialog: "What happened last time?"
# ---------------------------------------------------------------------------

class TestCrashVoice(_TmpData, unittest.TestCase):
    def _record(self, exc_type="TypeError",
                location="core.funnel.tools_registry:execute:123"):
        from core.feedback_report import record_crash_signature

        self.assertTrue(record_crash_signature(exc_type, location))

    def test_report_last_crash_reads_the_dialog(self):
        # W-22: after a crash, the voice read says what happened,
        # what was NOT recorded, and the offer.
        self._record()
        speech = _result(_call("report_last_crash", {}))
        self.assertIn("VYUK crashed last time", speech)
        self.assertIn("an internal error", speech)
        self.assertIn("Nothing you said or did was recorded", speech)
        self.assertIn("send the crash report", speech.lower())

    def test_report_last_crash_counts_repeats(self):
        self._record()
        self._record("ValueError",
                     "core.brain.planner:run:45")
        speech = _result(_call("report_last_crash", {}))
        self.assertIn("crashed 2 times", speech)
        self.assertIn("an internal error", speech)

    def test_report_last_crash_clean_when_nothing_crashed(self):
        speech = _result(_call("report_last_crash", {}))
        self.assertIn("shut down cleanly", speech)

    def test_reading_the_crash_does_not_dismiss_it(self):
        # W-22: reading is not dismissing — the dialog still shows
        # on the next launch until the owner answers it there.
        self._record()
        _result(_call("report_last_crash", {}))
        from core.crash_dialog import (
            acknowledge_pending, pending_crash)

        self.assertIsNotNone(pending_crash())
        self.assertTrue(acknowledge_pending())
        self.assertIsNone(pending_crash())
        speech = _result(_call("report_last_crash", {}))
        self.assertIn("shut down cleanly", speech)


# ---------------------------------------------------------------------------
# W-23 — voice-first setup: fresh install, first launch
# ---------------------------------------------------------------------------

class TestFirstLaunchVoiceSetup(unittest.TestCase):
    def test_fresh_install_starts_by_voice(self):
        from core.setup_voice import first_launch_voice_setup

        fresh = {"interaction": "open", "brain": "open",
                 "permissions": "open", "first_mission": "open"}
        self.assertTrue(first_launch_voice_setup(fresh))
        # No progress ever written reads as fresh too.
        self.assertTrue(first_launch_voice_setup(None))
        self.assertTrue(first_launch_voice_setup({}))

    def test_begun_first_run_does_not_reenter_voice_unasked(self):
        from core.setup_voice import first_launch_voice_setup

        begun = {"interaction": "done", "brain": "open",
                 "permissions": "open", "first_mission": "open"}
        self.assertFalse(first_launch_voice_setup(begun))
        skipped = {"interaction": "skipped", "brain": "open",
                   "permissions": "open", "first_mission": "open"}
        self.assertFalse(first_launch_voice_setup(skipped))

    def test_voice_requested_starts_even_on_a_begun_run(self):
        from core.setup_voice import first_launch_voice_setup

        begun = {"interaction": "done", "brain": "open",
                 "permissions": "open", "first_mission": "open"}
        self.assertTrue(first_launch_voice_setup(
            begun, voice_requested=True))

    def test_onboarding_branch_calls_the_helper(self):
        # W-23: _run_onboarding reaches the driver through the
        # first-launch helper (source-level, like test_w74's
        # driver assertion — the dialog itself needs Qt).
        import pathlib

        source = pathlib.Path(
            "gui/window_shell_onboarding.py").read_text(
                encoding="utf-8")
        self.assertIn("first_launch_voice_setup", source)
        self.assertIn("start_voice_setup(dlg)", source)

    def test_driver_resumes_from_stored_progress(self):
        # W-23: a voice-requested run on a begun first run resumes
        # at the first open stage instead of re-asking finished
        # ones (start_voice_setup passes the dialog's progress).
        from core.setup_voice import VoiceSetupDriver

        spoken = []
        shown = []
        driver = VoiceSetupDriver(
            speak=spoken.append, show_stage=shown.append,
            on_finish=lambda states: None)
        driver.start({"interaction": "done", "brain": "open",
                      "permissions": "open",
                      "first_mission": "open"})
        self.assertEqual(driver.stage, "brain")
        self.assertEqual(shown, ["brain"])
        self.assertTrue(spoken)


# ---------------------------------------------------------------------------
# W-24 — coach: "What can I say?"
# ---------------------------------------------------------------------------

class TestCoachVoice(_TmpData, unittest.TestCase):
    def test_what_can_i_say_suggests_from_the_real_tool_list(self):
        # W-24: "What can I say?" -> starters grounded in the real
        # tool list (the count is live, not a stale number).
        speech = _result(_call("what_can_i_say", {}))
        self.assertIn("Here's what you can say:", speech)
        self.assertIn(str(len(tools.get_declarations())), speech)
        self.assertIn("tools in all", speech)

    def test_what_can_i_say_about_one_thing(self):
        # "Send an email" needs the Google sign-in, so an unsigned
        # coach honestly has no set phrase for it — use a task
        # that needs no sign-in instead.
        speech = _result(_call("what_can_i_say", {
            "about": "set a timer"}))
        self.assertIn("To Set a timer, say", speech)
        self.assertIn("Set a timer for ten minutes", speech)

    def test_what_can_i_say_about_nothing_known_is_honest(self):
        speech = _result(_call("what_can_i_say", {
            "about": "quantum entanglement"}))
        self.assertIn("I don't have a set phrase for", speech)
        self.assertIn("Here's what you can say:", speech)


# ---------------------------------------------------------------------------
# W-25 — feedback: "Report a problem" / "I have an idea"
# ---------------------------------------------------------------------------

class TestFeedbackVoice(_TmpData, unittest.TestCase):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        from core.config import config as _config

        self._config = _config
        self._prior = bool(getattr(_config,
                                   "feedback_reporting_enabled", False))
        _config.feedback_reporting_enabled = True
        self.addCleanup(self._restore_opt_in)

    def _restore_opt_in(self):
        self._config.feedback_reporting_enabled = self._prior

    def test_report_a_problem_is_built_and_filed(self):
        # W-25: "Report a problem" -> the report is built (words
        # redacted) and filed as pending — nothing is sent.
        speech = _result(_call("give_feedback", {
            "kind": "problem",
            "text": "it opened the wrong file",
            "category": "did the wrong thing"}))
        self.assertIn("Filed as a problem report", speech)
        self.assertIn("pending", speech)
        self.assertIn("Nothing has been sent", speech)
        self.assertIn("Privacy and permissions", speech)
        self.assertIn("Feedback and crash reports card", speech)
        self.assertIn("vyuk.support@gmail.com", speech)
        speech.encode("ascii")
        from core.feedback_report import pending_reports

        stored = pending_reports()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["kind"], "bug_report")
        self.assertFalse(stored[0]["approved"])

    def test_i_have_an_idea_is_recorded(self):
        speech = _result(_call("give_feedback", {
            "kind": "idea",
            "text": "read my calendar aloud"}))
        self.assertIn("Filed as an idea", speech)
        from core.feedback_report import pending_reports

        stored = pending_reports()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0]["kind"], "feature_request")

    def test_that_was_wrong_is_a_wrong_answer_report(self):
        speech = _result(_call("give_feedback", {
            "kind": "wrong",
            "text": "that answer was wrong"}))
        self.assertIn("Filed as a wrong-answer report", speech)
        from core.feedback_report import pending_reports

        self.assertEqual(pending_reports()[0]["kind"], "feedback")

    def test_feedback_opt_in_off_is_honest(self):
        self._config.feedback_reporting_enabled = False
        speech = _result(_call("give_feedback", {
            "kind": "problem",
            "text": "it opened the wrong file"}))
        self.assertIn("Feedback is turned off, so nothing was recorded", speech)
        from core.feedback_report import pending_reports

        self.assertEqual(pending_reports(), [])

    def test_unknown_kind_asks_what_it_is(self):
        speech = _result(_call("give_feedback", {
            "kind": "shrug", "text": "meh"}))
        self.assertIn("say 'problem', 'idea' or 'wrong'", speech)


# ---------------------------------------------------------------------------
# W-26 — early updates: "Put me on early updates"
# ---------------------------------------------------------------------------

class TestEarlyUpdatesVoice(_TmpData, unittest.TestCase):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        from core.health import updater_policy as _up

        # The updater keeps its cohorts file under the package
        # data dir, not DATA_DIR — point it at the temp dir so
        # the tests neither read nor write the real store.
        self._cohort_patch = mock.patch.object(
            _up, "_data_dir", return_value=self.data_dir)
        self._cohort_patch.start()
        self.addCleanup(self._cohort_patch.stop)

    def test_join_without_approval_runs_nothing(self):
        from core.health.updater_policy import opted_in_cohorts

        payload = _call("join_early_updates", {"on": True})
        self.assertNotEqual(payload.get("status"), "success")
        self.assertNotIn("early", opted_in_cohorts())

    def test_join_with_approval_opts_in(self):
        # W-26: "Put me on early updates" -> opted in.
        from core.health.updater_policy import opted_in_cohorts

        speech = _result(_call("join_early_updates", {"on": True},
                               approve=True))
        self.assertIn("You're on early updates now", speech)
        self.assertIn("early", opted_in_cohorts())

    def test_leave_with_approval_opts_out(self):
        from core.health.updater_policy import opted_in_cohorts

        _result(_call("join_early_updates", {"on": True},
                      approve=True))
        speech = _result(_call("join_early_updates", {"on": False},
                               approve=True))
        self.assertIn("You're off early updates", speech)
        self.assertNotIn("early", opted_in_cohorts())


# ---------------------------------------------------------------------------
# W-27 — handed files: "Summarise this"
# ---------------------------------------------------------------------------

class TestHandedFileVoice(_TmpData, unittest.TestCase):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        from core import file_qa

        # Handed files live in a module-global, not DATA_DIR —
        # clear them so each test starts with nothing handed.
        file_qa.clear_current_files()
        self._report = self.data_dir / "quarterly.txt"
        self._report.write_text(
            "The quarterly report shows revenue of twelve million "
            "dollars.\n"
            "Costs were nine million dollars, leaving a profit of "
            "three million dollars.\n",
            encoding="utf-8")

    def _hand(self, *paths):
        from core import file_qa

        result = file_qa.set_current_files([str(p) for p in paths])
        self.assertEqual(len(result["accepted"]), len(paths))
        return result

    def test_summarise_this_summarises_the_dropped_file(self):
        # W-27: drop a file, say "Summarise this" -> the summary is
        # of the dropped file, not the index.
        self._hand(self._report)
        speech = _result(_call("ask_about_file", {
            "question": "summarise this"}))
        self.assertIn("Summary of", speech)
        self.assertIn("quarterly.txt", speech)
        self.assertIn("twelve million", speech)

    def test_ask_this_about_the_dropped_file(self):
        self._hand(self._report)
        speech = _result(_call("ask_about_file", {
            "question": "what does this say about profit?"}))
        self.assertIn("quarterly.txt", speech)
        self.assertIn("three million", speech)

    def test_this_with_nothing_handed_is_honest(self):
        speech = _result(_call("ask_about_file", {
            "question": "summarise this"}))
        self.assertIn("No file is set as the current one", speech)

    def test_this_with_only_images_is_held(self):
        image = self.data_dir / "photo.png"
        image.write_bytes(b"\x89PNG\r\n\x1a\n")
        self._hand(image)
        speech = _result(_call("ask_about_file", {
            "question": "summarise this"}))
        self.assertIn("can't read images yet", speech)

    def test_forget_handed_file_clears_the_context(self):
        self._hand(self._report)
        speech = _result(_call("forget_handed_file", {}))
        self.assertIn("Forgot the handed file", speech)
        from core import file_qa

        self.assertEqual(file_qa.current_files(), [])
        after = _result(_call("ask_about_file", {
            "question": "summarise this"}))
        self.assertIn("No file is set as the current one", after)


# ---------------------------------------------------------------------------
# W-88 — missed approvals: "Did I miss any approvals?"
# ---------------------------------------------------------------------------

class TestMissedApprovalsVoice(_TmpData, unittest.TestCase):
    def _write_missed(self, entries):
        path = self.data_dir / "missed_approvals.json"
        path.write_text(json.dumps(entries), encoding="utf-8")
        return path

    def test_missed_approvals_are_listed(self):
        # W-88: "Did I miss any approvals?" -> the missed
        # approvals, listed — nothing was silently denied.
        self._write_missed([
            {"task_id": "t1", "kind": "approval",
             "label": "Send email to Priya",
             "recorded_at": "2026-12-06T10:00:00"},
            {"task_id": "t2", "kind": "question",
             "label": "Which file should I open?",
             "recorded_at": "2026-12-06T10:05:00"},
        ])
        speech = _result(_call("missed_approvals", {}))
        self.assertIn("You missed 2 approvals:", speech)
        self.assertIn("Send email to Priya", speech)
        self.assertIn("Which file should I open?", speech)

    def test_nothing_missed_is_honest(self):
        speech = _result(_call("missed_approvals", {}))
        self.assertIn("Nothing missed", speech)

    def test_corrupt_store_reads_empty(self):
        (self.data_dir / "missed_approvals.json").write_text(
            "{not json", encoding="utf-8")
        speech = _result(_call("missed_approvals", {}))
        self.assertIn("Nothing missed", speech)


# ---------------------------------------------------------------------------
# NG-1 — the news: "What's the news?" -> the headlines, read aloud
# ---------------------------------------------------------------------------

class TestNewsHeadlinesVoice(unittest.TestCase):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        # Each test is a fresh user turn: a genuine user message
        # clears the standing taint (injection.clear_taint), and
        # the shared _call helper does not simulate that. Without
        # the clear, the previous test's wrapped headlines leave
        # the session soft-tainted, and an egress read (news is a
        # network fetch, like get_weather) gates under soft taint
        # until the next genuine message — the production path
        # clears it on every new voice turn, so the test does the
        # same. force=True is the documented tests/teardown form.
        injection.clear_taint(force=True)

    def tearDown(self):
        # Leave the session as it was found: a delivered news
        # result soft-taints it (untrusted producer), and the
        # classes after this one run their own fresh turns — a
        # standing soft taint would gate their Tier-1 tools.
        injection.clear_taint(force=True)
        super().tearDown()

    def test_headlines_are_read_back(self):
        # NG-1: "What's the news?" -> the Home HUD's headlines,
        # read aloud — titles and sources, total named.
        heads = [
            {"title": "City opens new riverside park",
             "source": "Local Gazette"},
            {"title": "Rain expected over the weekend",
             "source": "Weather Desk"},
            {"title": "Team wins the final in extra time",
             "source": "Sports Wire"},
        ]
        with mock.patch(
                "core.wave4e_voice_tools.fetch_news_headlines",
                return_value=heads):
            speech = _result(_call("get_news_headlines", {}))
        self.assertIn("Here are the top 3 headlines:", speech)
        self.assertIn("City opens new riverside park", speech)
        self.assertIn("Local Gazette", speech)
        self.assertIn("Rain expected over the weekend", speech)
        self.assertIn("Team wins the final in extra time", speech)

    def test_empty_feed_is_honest(self):
        # NG-1: an empty feed (fetch failure returns []) is an
        # honest line, never silence and never invented headlines.
        with mock.patch(
                "core.wave4e_voice_tools.fetch_news_headlines",
                return_value=[]):
            speech = _result(_call("get_news_headlines", {}))
        self.assertIn("couldn't fetch the news", speech)

    def test_fetch_failure_is_honest(self):
        # NG-1: even if the fetch itself raises (the production
        # fetch catches it, but the handler must not depend on
        # that), the voice answer is the honest line.
        with mock.patch(
                "core.wave4e_voice_tools.fetch_news_headlines",
                side_effect=RuntimeError("network down")):
            speech = _result(_call("get_news_headlines", {}))
        self.assertIn("couldn't fetch the news", speech)

    def test_list_is_capped_at_five(self):
        # NG-1: the W-88 capped-at-5-with-total-named pattern —
        # a longer feed reads five and names the rest.
        heads = [{"title": "Headline %d" % i, "source": "Wire"}
                 for i in range(1, 8)]
        with mock.patch(
                "core.wave4e_voice_tools.fetch_news_headlines",
                return_value=heads):
            speech = _result(_call("get_news_headlines", {}))
        self.assertIn("Here are the top 7 headlines:", speech)
        for i in range(1, 6):
            self.assertIn("Headline %d" % i, speech)
        self.assertNotIn("Headline 6", speech)
        self.assertNotIn("Headline 7", speech)
        self.assertIn("and 2 more", speech)


# ---------------------------------------------------------------------------
# W-89 — boot screen: "Don't show the boot screen again"
# ---------------------------------------------------------------------------

class _FakeQSettings:
    """A dict-backed QSettings double: value / setValue / remove /
    contains / sync, no status (the spec treats a storeless
    double as a healthy sync)."""

    def __init__(self):
        self._data = {}

    def value(self, key, default=None):
        return self._data.get(key, default)

    def setValue(self, key, value):
        self._data[key] = value

    def remove(self, key):
        self._data.pop(key, None)

    def contains(self, key):
        return key in self._data

    def sync(self):
        pass


class TestBootVoice(_TmpData, unittest.TestCase):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        from core import app_settings as _as

        self._fake = _FakeQSettings()
        # The boot key defaults True in the spec table; seed the
        # fake the same way a real store would read it.
        self._fake.setValue("boot/show_boot", True)
        self._qs_patch = mock.patch.object(
            _as, "_qsettings", return_value=self._fake)
        self._qs_patch.start()
        self.addCleanup(self._qs_patch.stop)

    def test_dont_show_the_boot_screen_again(self):
        # W-89: "Don't show the boot screen again" -> the key the
        # boot overlay itself reads now says False.
        from core.config_spec import qsettings_get

        speech = _result(_call("app_settings", {
            "action": "set", "setting": "boot screen",
            "value": "off"}))
        self.assertIn("Boot screen turned off", speech)
        self.assertFalse(qsettings_get("boot/show_boot",
                                       settings=self._fake))
        # And the read-back agrees: the setting reports off.
        current = _result(_call("app_settings", {
            "action": "get", "setting": "boot screen"}))
        self.assertIn("off", current)

    def test_boot_screen_back_on(self):
        _result(_call("app_settings", {
            "action": "set", "setting": "boot screen",
            "value": "off"}))
        speech = _result(_call("app_settings", {
            "action": "set", "setting": "boot screen",
            "value": "on"}))
        self.assertIn("Boot screen turned on", speech)
        from core.config_spec import qsettings_get

        self.assertTrue(qsettings_get("boot/show_boot",
                                      settings=self._fake))

    def test_boot_screen_voice_protocol_proposes_then_confirms(self):
        # W-89, live voice: "set" proposes (Class B) instead of
        # applying; the confirm applies it through the same key.
        from core import settings_voice as _sv
        from core.config_spec import qsettings_get

        proposal, message = _sv.propose_setting_change(
            "boot screen", "off")
        self.assertIsNotNone(proposal)
        self.assertIn("Boot screen", message)
        applied = _sv.confirm_proposal(proposal["id"])
        # The confirm path announces the change with its undo
        # window, not the chat apply message.
        self.assertIn("Boot screen is now off", applied)
        self.assertFalse(qsettings_get("boot/show_boot",
                                       settings=self._fake))

    def test_boot_screen_aliases_resolve(self):
        from core.app_settings import _canonical_key

        for alias in ("boot screen", "startup screen",
                      "boot overlay", "startup splash",
                      "splash screen"):
            self.assertEqual(_canonical_key(alias), "show_boot")
