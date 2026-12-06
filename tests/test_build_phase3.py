"""Build Phase 3 — voice path for Ask-about-screen/files (2026-12-04).

Two read-only registry tools over the Phase 1/2 engines:

- ``ask_screen`` — the voice path for core/screen_qa.py: one frame,
  local OCR, window title + UIA control names, grounded or honest.
  Capture-gated by the same guard as screen_look, wrapped as
  untrusted screen text at the handler seam (the screen_look
  precedent), NOT owner-only (like screen_look / ocr_screen).
- ``ask_about_file`` — the voice path for core/file_qa.py: matched
  passages quoted with file + location, unindexed folders named,
  scanned images held. Owner-only (L-24) and local-only, like
  search_documents.

This suite pins the batch so it can never regress silently:

- Handlers: each tool calls its engine with the question the
  caller passed (patched-engine legs), returns the grounded
  answer, and never raises; ask_screen's answer carries the
  untrusted-screen-text envelope; the real (unpatched) ask_screen
  on headless Linux answers with the honest capture-failure line.
- Funnel: ask_about_file runs for a proven user turn and is
  REFUSED in an unproven live-origin session (L-24 owner gate);
  ask_screen runs in both (the screen_look precedent — the owner
  gate does not cover live screen reads).
- Classification: both registered, read-classified, never
  confirm-gated, never free-by-design; both local-only (never an
  egress read); ask_about_file owner-only, ask_screen not;
  snapshotted, labelled, grouped (Desktop control / Intelligence);
  the classification audit (evidence table + AST effect scan)
  passes over the live tree.
- Census (Phase 3): 774 tools / params 2128 / read 388 /
  effectful 386 / confirm-gated 170 / grouped 774 / closed 773 /
  already-verified 320 / §2c rows 386 / labels 699 / desktop
  offered 76 / assistant 73 / capture_vision 12 / info_lookup 33.
- Census (Phase 9b): 775 tools / params 2134 / read 388 /
  effectful 387 / confirm-gated 171 / grouped 775 / closed 774 /
  already-verified 321 / §2c rows 387 / labels 700 / desktop
  offered 76 / assistant 73 / utilities 114 (effectful 31).
- Census (Phase 10b F7/B-14): 775 tools / params 2137 / read 388 /
  effectful 387 / confirm-gated 172 / grouped 775 / closed 774 /
  already-verified 321 / §2c rows 387 / labels 700 / desktop
  offered 76 / assistant 73.
- Census (Phase 10d): 779 tools / params 2162 / read 388 /
  effectful 391 / confirm-gated 172 / grouped 779 / closed 778 /
  already-verified 322 / honestly-unverifiable 25 / §2c rows 391 /
  labels 704 / desktop offered 76 / assistant 73.
- Census (Phase 14a): 781 tools / params 2168 / read 389 /
  effectful 392 / confirm-gated 173 / grouped 781 / closed 780 /
  already-verified 323 / honestly-unverifiable 25 / §2c rows 392 /
  labels 706 / desktop offered 76 / assistant 74.
- Census (Phase 15 fix-up): 785 tools / params 2175 / read 391 /
  effectful 394 / confirm-gated 175 / grouped 785 / closed 784 /
  already-verified 325 / honestly-unverifiable 25 / §2c rows 394 /
  labels 709 / desktop offered 76 / assistant 74.
- Census (Phase 15 fix-up, 15.4 audit 2): 786 tools / params 2177 /
  read 391 / effectful 395 / confirm-gated 175 / grouped 786 /
  closed 785 / already-verified 326 / honestly-unverifiable 25 /
  §2c rows 395 / labels 710 / desktop offered 76 / assistant 74.
- Census (Phase 16): 808 tools / params 2208 /
  read 400 / effectful 408 / confirm-gated 187 / grouped 808 /
  closed 807 / already-verified 339 / honestly-unverifiable 25 /
  §2c rows 408 / labels 732 / desktop offered 76 / assistant 74.

Stdlib unittest only. Nothing here writes the live tree's data/
or .env: the live data/ snapshot taken at import is restored in
tearDownModule (the Darwin D1 pattern — importing core.memory
migrates live assistant.db, byte-neutral, no rows touched).
"""

import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

# Snapshot the live data/ dir HERE — at module import, BEFORE any
# core.* import below (the Darwin D1 pattern).
_DATA_SNAPSHOT = tempfile.TemporaryDirectory(prefix="p3_test_data_")
if (_ROOT / "data").is_dir():
    shutil.copytree(_ROOT / "data", _DATA_SNAPSHOT.name,
                    dirs_exist_ok=True)


def tearDownModule():
    """Restore live data/ to the state this module found it."""
    target = _ROOT / "data"
    if target.is_dir():
        shutil.rmtree(target)
    shutil.copytree(_DATA_SNAPSHOT.name, target)
    _DATA_SNAPSHOT.cleanup()
    # Test-isolation guest rule (testiso): give the rest of the
    # run its Rule-of-Two legs and budget window back untouched.
    rule_of_two._session_legs = set(_SAVED_LEGS)
    rule_of_two._session_epoch = _SAVED_EPOCH
    th._budget_timestamps[:] = _SAVED_BUDGET


def setUpModule():
    """Snapshot the session state this suite resets per test (see
    HandlerTests.setUp): the Rule-of-Two legs + epoch and the
    tool-call budget window. The live data/ snapshot is taken at
    module import (see _DATA_SNAPSHOT above)."""
    global _SAVED_LEGS, _SAVED_EPOCH, _SAVED_BUDGET
    _SAVED_LEGS = rule_of_two.session_legs()
    _SAVED_EPOCH = rule_of_two._session_epoch
    _SAVED_BUDGET = list(th._budget_timestamps)
    rule_of_two.reset_for_tests()
    th.reset_tool_budget()


import core.config as config_mod  # noqa: E402
import core.injection as injection  # noqa: E402
from core.funnel import live_origin  # noqa: E402
from core.funnel import rule_of_two  # noqa: E402
from core.funnel import tool_classification as tc  # noqa: E402
from core.funnel import tools_gate as flat_tools_gate  # noqa: E402
from core.funnel import tools_gate_egress as egress  # noqa: E402
from core.funnel import tools_handlers as th  # noqa: E402
from core.funnel.tools_registry import tools  # noqa: E402

_TREE = _ROOT

try:
    import voice_assistant.core.funnel.tools_gate as _va_gate  # noqa: E402
except Exception:  # noqa: BLE001 — bare process, no alias
    _va_gate = None


def _set_provenance_both(value):
    """The exact call the window makes at session start, on BOTH
    module identities (one identity in production)."""
    flat_tools_gate.set_session_provenance(value)
    if _va_gate is not None:
        _va_gate.set_session_provenance(value)


def _live_execute(name, args):
    """One funnel call with the live-origin contextvar set (the
    voice loop's marker), standing taint cleared first — exactly
    as the live loop does on a genuine user message."""
    injection.clear_taint(force=True)
    token = live_origin.set_live_origin()
    try:
        return tools.execute(name, args)
    finally:
        live_origin.reset_live_origin(token)


def _is_owner_refusal(result):
    return (isinstance(result, dict)
            and result.get("status") == "refused"
            and result.get("kind") == "refused")


def _ran(result):
    return isinstance(result, dict) and result.get("status") == "success"


# ------------------------------------------------------------------ handlers
class HandlerTests(unittest.TestCase):
    def setUp(self):
        self._lock = bool(getattr(
            config_mod.config, "session_provenance_lock", True))
        config_mod.config.session_provenance_lock = True
        self.addCleanup(setattr, config_mod.config,
                        "session_provenance_lock", self._lock)
        _set_provenance_both("user")
        self.addCleanup(_set_provenance_both, "unknown")
        # Fresh user turn (the live loop's own shape): clear the
        # standing taint and the Rule-of-Two legs. Without this,
        # the suite measures the previous suites' sessions, not
        # these tools — a prior suite's sensitive reads + state
        # changes leave legs {B, C}, and ask_screen's wrapped
        # result taints the session (leg A), so the next call
        # completes the forbidden union and is forced through
        # the confirm gate (v5.55, by design — screen_look
        # behaves exactly the same). The legs are restored in
        # tearDownModule; taint is cleared again in tearDown
        # (the loophole-batch-5 _Base pattern).
        rule_of_two.reset_for_tests()
        injection.clear_taint(force=True)

    def tearDown(self):
        rule_of_two.reset_for_tests()
        injection.clear_taint(force=True)

    def test_ask_screen_returns_grounded_answer(self):
        seen = {}

        def fake_engine(question):
            seen["question"] = question
            return ("Untitled - Notepad\nOn your screen:\n"
                    "• Total: $42.00")

        with mock.patch("core.screen_qa.answer_screen_question",
                        side_effect=fake_engine):
            result = tools.execute(
                "ask_screen", {"question": "what's the total?"})
        self.assertTrue(_ran(result), result)
        self.assertEqual(seen["question"], "what's the total?")
        text = str(result.get("result") or result)
        self.assertIn("Total: $42.00", text)
        self.assertIn("Untitled - Notepad", text)

    def test_ask_screen_answer_is_wrapped_as_untrusted(self):
        with mock.patch("core.screen_qa.answer_screen_question",
                        return_value="On your screen:\n• hello"):
            result = tools.execute(
                "ask_screen", {"question": "what's on my screen?"})
        self.assertTrue(_ran(result), result)
        text = str(result.get("result") or result)
        self.assertIn("[Untrusted screen text", text)
        self.assertIn("hello", text)

    def test_ask_screen_empty_question_describes(self):
        seen = {}

        def fake_engine(question):
            seen["question"] = question
            return "Untitled - Notepad\nOn screen:\n• hello"

        with mock.patch("core.screen_qa.answer_screen_question",
                        side_effect=fake_engine):
            result = tools.execute("ask_screen", {"question": ""})
        self.assertTrue(_ran(result), result)
        self.assertEqual(seen["question"], "")
        self.assertIn("hello", str(result.get("result") or result))

    def test_ask_screen_real_engine_headless_is_honest(self):
        # No fakes: the real Phase 1 engine on headless Linux has
        # no display to capture from, so the tool must answer with
        # the honest capture line — never an invented answer, never
        # a crash.
        result = tools.execute(
            "ask_screen", {"question": "what's on my screen?"})
        self.assertTrue(_ran(result), result)
        text = str(result.get("result") or result)
        self.assertTrue(
            "Screen capture" in text or "couldn't look" in text
            or "capture" in text.lower(), text)

    def test_ask_about_file_returns_grounded_answer(self):
        seen = {}

        def fake_engine(question):
            seen["question"] = question
            return ("From your files:\n"
                    "• “The invoice total is $42.00.”\n"
                    "  — invoice.txt (notes/invoice.txt, passage 1)")

        with mock.patch("core.file_qa.answer_file_question",
                        side_effect=fake_engine):
            result = tools.execute(
                "ask_about_file",
                {"question": "what's the invoice total?"})
        self.assertTrue(_ran(result), result)
        self.assertEqual(seen["question"], "what's the invoice total?")
        text = str(result.get("result") or result)
        self.assertIn("The invoice total is $42.00.", text)
        self.assertIn("invoice.txt", text)

    def test_ask_about_file_honest_not_found_is_returned(self):
        with mock.patch(
                "core.file_qa.answer_file_question",
                return_value="I couldn't find that in your indexed "
                             "files.\nIndexed folders: notes"):
            result = tools.execute(
                "ask_about_file", {"question": "purple elephants"})
        self.assertTrue(_ran(result), result)
        self.assertIn("couldn't find that in your indexed files",
                      str(result.get("result") or result))


# ------------------------------------------------------------------ funnel
class FunnelTests(unittest.TestCase):
    def setUp(self):
        self._lock = bool(getattr(
            config_mod.config, "session_provenance_lock", True))
        config_mod.config.session_provenance_lock = True
        self.addCleanup(setattr, config_mod.config,
                        "session_provenance_lock", self._lock)
        _set_provenance_both("unknown")
        self.addCleanup(_set_provenance_both, "unknown")
        # Fresh user turn, as in HandlerTests.setUp: clear the
        # standing taint and the Rule-of-Two legs, so these legs
        # measure the owner gate, not a prior suite's session.
        rule_of_two.reset_for_tests()
        injection.clear_taint(force=True)

    def tearDown(self):
        rule_of_two.reset_for_tests()
        injection.clear_taint(force=True)

    def test_ask_about_file_runs_for_proven_user(self):
        _set_provenance_both("user")
        with mock.patch("core.file_qa.answer_file_question",
                        return_value="From your files:\n• “hi”"):
            result = tools.execute(
                "ask_about_file", {"question": "hi"})
        self.assertTrue(_ran(result), result)

    def test_ask_about_file_refused_in_unproven_session(self):
        _set_provenance_both("auto")
        result = _live_execute(
            "ask_about_file", {"question": "what's the total?"})
        self.assertTrue(_is_owner_refusal(result), result)

    def test_ask_screen_runs_in_unproven_session(self):
        # The screen_look precedent: live screen reads are NOT
        # owner-only, so an unproven live-origin turn still gets
        # the grounded answer (or its honest capture line) — the
        # owner gate does not cover them.
        _set_provenance_both("auto")
        with mock.patch("core.screen_qa.answer_screen_question",
                        return_value="On your screen:\n• hello"):
            result = _live_execute(
                "ask_screen", {"question": "what's on my screen?"})
        self.assertTrue(_ran(result), result)
        self.assertIn("hello", str(result.get("result") or result))

    def test_voice_phrases_in_descriptions(self):
        decls = {d["name"]: d for d in tools.get_declarations()}
        self.assertIn("what's on my screen?",
                      decls["ask_screen"]["description"])
        self.assertIn("ask my files",
                      decls["ask_about_file"]["description"])


# ------------------------------------------------------- classification
class ClassificationTests(unittest.TestCase):
    def test_new_tools_registered(self):
        names = {d["name"] for d in tools.get_declarations()}
        for name in ("ask_screen", "ask_about_file"):
            self.assertIn(name, names)

    def test_tools_are_read_classified(self):
        for name in ("ask_screen", "ask_about_file"):
            self.assertIn(name, tc._READ_ONLY_TOOLS, name)
            self.assertNotIn(name, tc._CONFIRM_GATE_TOOLS, name)
            self.assertNotIn(name, tc._FREE_BY_DESIGN, name)
            self.assertEqual(tc.classify(name), "read", name)

    def test_tools_are_local_only_never_egress(self):
        for name in ("ask_screen", "ask_about_file"):
            self.assertIn(name, egress._LOCAL_ONLY_READS, name)
            self.assertFalse(egress._is_egress_read(name), name)

    def test_ask_about_file_is_owner_only(self):
        self.assertIn("ask_about_file",
                      flat_tools_gate._OWNER_ONLY_READS)

    def test_ask_screen_is_not_owner_only(self):
        # The screen_look / ocr_screen precedent: live screen
        # reads are not in _OWNER_ONLY_READS.
        self.assertNotIn("ask_screen",
                         flat_tools_gate._OWNER_ONLY_READS)

    def test_snapshot_labels_group(self):
        import core.catalogue_snapshot as snap  # noqa: E402
        import core.tool_labels as labels  # noqa: E402
        from core.catalogue_groups_data import GROUP_MEMBERS  # noqa: E402
        self.assertIn("ask_screen", GROUP_MEMBERS["Desktop control"])
        self.assertIn("ask_about_file", GROUP_MEMBERS["Intelligence"])
        for name in ("ask_screen", "ask_about_file"):
            self.assertIn(name, labels.TOOL_FRIENDLY_NAMES)
        # The generated snapshot must not drift from the live
        # groups data (the anticipation-executor precedent).
        self.assertEqual(snap.GROUP_MEMBERS, GROUP_MEMBERS)

    def test_classification_audit_passes(self):
        from tests import classification_audit  # noqa: E402
        failures = classification_audit.check_all(str(_TREE / "tests"))
        self.assertEqual(failures, [])

    def test_tool_tier_is_observe(self):
        from core.funnel import tools_gate_tier  # noqa: E402
        for name in ("ask_screen", "ask_about_file"):
            self.assertEqual(tools_gate_tier._tool_tier(name, {}), 0,
                             name)


# ------------------------------------------------------------------ census
class CensusTests(unittest.TestCase):
    def test_census_build_phase3(self):
        # Build Phase 3: two new read tools (ask_screen,
        # ask_about_file). The counts are re-derived from the
        # registry, so a silent tool addition fails loudly.
        decls = tools.get_declarations()
        params = sum(
            len((d.get("parameters") or {}).get("properties") or {})
            for d in decls)
        self.assertEqual(len(decls), 862)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
        self.assertEqual(params, 2337)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
        self.assertEqual(len([d for d in decls
                              if d["name"] in tc._READ_ONLY_TOOLS]),
                         413)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
        self.assertEqual(len([d for d in decls
                              if d["name"] not in tc._READ_ONLY_TOOLS]),
                         449)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
        self.assertEqual(len([d for d in decls
                              if d["name"] in tc._CONFIRM_GATE_TOOLS]),
                         228)  # INTENTIONAL — Phase 10b F7 (2026-12-04): confirm_gated 171 -> 172 — mic_control joins the confirm gate (free -> confirm).; Phase 18 §5e (2026-12-05): census 779/2162/388/391/172 -> 780/2165/388/392/173 — my_data added (T2, confirm-gated, effectful, 3 props); Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
        totals = {
            "read": len([d for d in decls
                         if d["name"] in tc._READ_ONLY_TOOLS]),
            "confirm": len([d for d in decls
                            if d["name"] in tc._CONFIRM_GATE_TOOLS]),
        }
        totals["free"] = len(decls) - totals["read"] - totals["confirm"]
        self.assertEqual(totals, {"read": 413, "confirm": 228,  # INTENTIONAL — Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
                                  "free": 221})  # INTENTIONAL — Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — free 220 -> 221 (15 new tools, 7 read, 7 confirm)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties)

    def test_grouped_closed_labels_verified(self):
        import core.catalogue_snapshot as snap  # noqa: E402
        import core.tool_labels as labels  # noqa: E402
        from core.catalogue_groups_data import GROUP_MEMBERS  # noqa: E402
        grouped = sum(len(v) for v in GROUP_MEMBERS.values())
        self.assertEqual(grouped, 862)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
        self.assertEqual(snap.GROUP_MEMBERS, GROUP_MEMBERS)
        decls = tools.get_declarations()
        closed = sum(
            1 for d in decls
            if (d.get("parameters") or {}).get(
                "additionalProperties") is False)
        self.assertEqual(closed, 861)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
        self.assertEqual(len(labels.TOOL_FRIENDLY_NAMES), 786)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): tool labels 706 -> 709 (summarise_meeting_recording, summarise_youtube_video, fix_pc); census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219; Phase 15 fix-up (2026-12-05): tool labels 709 -> 710 (index_photos); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)

    def test_already_verified_and_family(self):
        doc = (_TREE / "TOOLS_LOOPHOLES_AUDIT.md").read_text(
            encoding="utf-8")
        totals = __import__("json").loads(re.search(
            r"AUDIT-TOTALS:\s*(\{[^}]*\})", doc).group(1))
        self.assertEqual(totals["already_verified_in_handler"], 377)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): already-verified 324 -> 325 (fix_pc — the ladder re-checks every fix, A9-measure); census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219; Phase 15 fix-up (2026-12-05): already-verified 325 -> 326 (index_photos — the photo count is re-read from the table after the write, A4-filestat); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
        self.assertEqual(totals["total"], 862)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
        self.assertEqual(totals["read"], 413)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
        counts = __import__("json").loads(re.search(
            r"AUDIT-COUNTS:\s*(\{[^}]*\})", doc).group(1))
        self.assertEqual(counts["capture_vision"], 18)  # INTENTIONAL — Wave 3 Phase 21 (2026-12-06): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — capture_vision 12|7 -> 18|12 (eyes_on, eyes_off, eyes_status, eyes_set_verbosity, eyes_pause, eyes_kinds)
        self.assertEqual(counts["info_lookup"], 37)  # INTENTIONAL — Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — info_lookup 33|3 -> 37|6 (ask_timeline, forget_timeline_day, timeline_recording, translate_meeting)
        self.assertEqual(sum(counts.values()), 862)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)

    def test_profiles_unchanged(self):
        from core.funnel import tool_profiles as profiles  # noqa: E402
        self.assertEqual(
            len(profiles.profile_declarations(tools, "desktop")), 76)
        self.assertEqual(
            len(profiles.profile_declarations(tools, "assistant")), 74)

    def test_family_rows(self):
        doc = (_TREE / "TOOLS_LOOPHOLES_AUDIT.md").read_text(
            encoding="utf-8")
        self.assertIn("| capture_vision | 18 | 12 |", doc)  # INTENTIONAL — Wave 3 Phase 21 (2026-12-06): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — capture_vision 12|7 -> 18|12 (eyes_on, eyes_off, eyes_status, eyes_set_verbosity, eyes_pause, eyes_kinds)
        self.assertIn("| info_lookup | 37 | 6 |", doc)  # INTENTIONAL — Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — info_lookup 33|3 -> 37|6 (ask_timeline, forget_timeline_day, timeline_recording, translate_meeting)
        self.assertIn("| utilities | 125 | 40 |", doc)  # INTENTIONAL — Wave 3 Phase 21 (2026-12-06): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — utilities 115|32 -> 120|37 (set_timer, list_timers, snooze_alarm, dismiss_alarm, cancel_timer); Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)


class Section2cTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        doc = (_TREE / "TOOLS_LOOPHOLES_AUDIT.md").read_text(
            encoding="utf-8")
        section_2c = doc[doc.index("## 2c."):doc.index("## 3.")]
        cls.rows_2c = re.findall(r"^\| `([a-z0-9_]+)` \|",
                                 section_2c, re.M)
        cls.doc = doc

    def test_section_2c_rows_unchanged(self):
        # Phase 9b adds one effectful tool, play_game, so one
        # §2c row is added (A7-coordinator, the run_plan
        # precedent) — the Phase 3 reads added none.
        # Phase 10d adds four: input_attempt (ladder-verify) plus
        # hold_key / release_key / modifier_drag (U(code)).
        self.assertEqual(len(self.rows_2c), 449)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): §2c rows 393 -> 394 (one row for fix_pc, A9-measure); census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219; Phase 15 fix-up (2026-12-05): §2c rows 394 -> 395 (one row for index_photos, A4-filestat); Wave 3 load-bearing merge (2026-12-05): §2c rows 395 -> 400 (five rows: reflex_game, phone_link_call, resume_task, resume_goal, forget_lesson); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)
        self.assertEqual(len(set(self.rows_2c)), 449)  # INTENTIONAL — Phase 15 fix-up (2026-12-05): §2c rows 393 -> 394 (one row for fix_pc, A9-measure); census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219; Phase 15 fix-up (2026-12-05): §2c rows 394 -> 395 (one row for index_photos, A4-filestat); Wave 3 load-bearing merge (2026-12-05): §2c rows 395 -> 400 (five rows: reflex_game, phone_link_call, resume_task, resume_goal, forget_lesson); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)

    def test_new_tools_have_no_section_2c_row(self):
        self.assertNotIn("ask_screen", self.rows_2c)
        self.assertNotIn("ask_about_file", self.rows_2c)

    def test_play_game_row_present(self):
        self.assertIn("play_game", self.rows_2c)


if __name__ == "__main__":
    unittest.main()
