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
        self.assertEqual(len(decls), 775)
        self.assertEqual(params, 2147)
        self.assertEqual(len([d for d in decls
                              if d["name"] in tc._READ_ONLY_TOOLS]),
                         388)
        self.assertEqual(len([d for d in decls
                              if d["name"] not in tc._READ_ONLY_TOOLS]),
                         387)
        self.assertEqual(len([d for d in decls
                              if d["name"] in tc._CONFIRM_GATE_TOOLS]),
                         172)
        totals = {
            "read": len([d for d in decls
                         if d["name"] in tc._READ_ONLY_TOOLS]),
            "confirm": len([d for d in decls
                            if d["name"] in tc._CONFIRM_GATE_TOOLS]),
        }
        totals["free"] = len(decls) - totals["read"] - totals["confirm"]
        self.assertEqual(totals, {"read": 388, "confirm": 172,
                                  "free": 215})

    def test_grouped_closed_labels_verified(self):
        import core.catalogue_snapshot as snap  # noqa: E402
        import core.tool_labels as labels  # noqa: E402
        from core.catalogue_groups_data import GROUP_MEMBERS  # noqa: E402
        grouped = sum(len(v) for v in GROUP_MEMBERS.values())
        self.assertEqual(grouped, 775)
        self.assertEqual(snap.GROUP_MEMBERS, GROUP_MEMBERS)
        decls = tools.get_declarations()
        closed = sum(
            1 for d in decls
            if (d.get("parameters") or {}).get(
                "additionalProperties") is False)
        self.assertEqual(closed, 774)
        self.assertEqual(len(labels.TOOL_FRIENDLY_NAMES), 700)

    def test_already_verified_and_family(self):
        doc = (_TREE / "TOOLS_LOOPHOLES_AUDIT.md").read_text(
            encoding="utf-8")
        totals = __import__("json").loads(re.search(
            r"AUDIT-TOTALS:\s*(\{[^}]*\})", doc).group(1))
        self.assertEqual(totals["already_verified_in_handler"], 321)
        self.assertEqual(totals["total"], 775)
        self.assertEqual(totals["read"], 388)
        counts = __import__("json").loads(re.search(
            r"AUDIT-COUNTS:\s*(\{[^}]*\})", doc).group(1))
        self.assertEqual(counts["capture_vision"], 12)
        self.assertEqual(counts["info_lookup"], 33)
        self.assertEqual(sum(counts.values()), 775)

    def test_profiles_unchanged(self):
        from core.funnel import tool_profiles as profiles  # noqa: E402
        self.assertEqual(
            len(profiles.profile_declarations(tools, "desktop")), 76)
        self.assertEqual(
            len(profiles.profile_declarations(tools, "assistant")), 73)

    def test_family_rows(self):
        doc = (_TREE / "TOOLS_LOOPHOLES_AUDIT.md").read_text(
            encoding="utf-8")
        self.assertIn("| capture_vision | 12 | 7 |", doc)
        self.assertIn("| info_lookup | 33 | 3 |", doc)
        self.assertIn("| utilities | 114 | 31 |", doc)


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
        self.assertEqual(len(self.rows_2c), 387)
        self.assertEqual(len(set(self.rows_2c)), 387)

    def test_new_tools_have_no_section_2c_row(self):
        self.assertNotIn("ask_screen", self.rows_2c)
        self.assertNotIn("ask_about_file", self.rows_2c)

    def test_play_game_row_present(self):
        self.assertIn("play_game", self.rows_2c)


if __name__ == "__main__":
    unittest.main()
