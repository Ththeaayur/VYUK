"""Fix #32 follow-up (2026-11-19, parent ruling).

Pins the classification fix #32 left undone, so it can never
regress silently:

- run_anticipation_routine is CONFIRM-GATED, like run_plan.
  Fix #32 added the tool with a snapshot entry claiming
  "executor dispatch" but never put it in any gate set, so it
  ran ungated (freedom by omission) and six suites failed on
  the unclassified tool (gaps23, gaps29 x2, classification,
  regression_classification_snapshot, auditfix_batch2,
  teach_trigger). The parent ruling (2026-11-19): running a
  saved anticipation routine executes its steps, exactly like
  run_plan — same gate, same reason. This suite pins the
  membership, the snapshot value, and the confirm count (167).
- The teach ranking gap from the same batch: fix #32's new
  tool scored 24 for "teach me a routine" and pushed
  teach_list_sequences out of the top 8 (it scored only on
  its name, 12) — and lifting it alone would have pushed
  teach_replay_sequence out instead, so both teach tools got
  capability-phrase synonym rows (TOOL_SYNONYMS, the ROUTE-01
  precedent). This suite pins the surfacing and the two
  guard rails: "list my routines" still routes to
  list_routines first, "replay my routine" still routes to
  run_routine first.

Stdlib unittest only. No data/ writes (ranking + classification
reads only, plus the doctor label check, which is read-only).
"""
try:
    from _census import CONFIRM_COUNT
except ImportError:
    from tests._census import CONFIRM_COUNT

import json
import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent

from core.funnel.tool_classification import (  # noqa: E402
    _CONFIRM_GATE_TOOLS,
    _FREE_BY_DESIGN,
    _READ_ONLY_TOOLS,
)
from core.funnel.tools_gate import _needs_confirmation  # noqa: E402
from core.funnel.tools_registry import tools  # noqa: E402
from core.funnel import toolbox as _toolbox  # noqa: E402

_SNAPSHOT = ROOT / "tests" / "_classification_snapshot.json"

TEACH_TOOLS = ("teach_record_sequence", "teach_list_sequences",
               "teach_replay_sequence")


class TestAnticipationRoutineClassification(unittest.TestCase):
    def test_run_anticipation_routine_is_confirm_gated(self):
        self.assertIn("run_anticipation_routine", _CONFIRM_GATE_TOOLS)
        self.assertNotIn("run_anticipation_routine", _READ_ONLY_TOOLS)
        self.assertNotIn("run_anticipation_routine", _FREE_BY_DESIGN)
        self.assertTrue(_needs_confirmation("run_anticipation_routine", {}))

    def test_confirm_count_is_172(self):  #Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171
        self.assertEqual(
            len(_CONFIRM_GATE_TOOLS), CONFIRM_COUNT,  #Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10b F7 (2026-12-04): confirm_gated 171 -> 172 — mic_control joins the confirm gate (free -> confirm).; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props)  # INTENTIONAL — Wave 3c wiring fix (2026-12-06): 228 -> 230 — delete_api_key (T3) + disconnect_google (T3); Pin sweep (2026-12-06): 230 -> 261; Pin sweep (2026-12-06): 261 -> 262 — creative_rights_update (T2 confirm-gated)
            "fix #32 follow-up (2026-11-19): 165 -> 166 — "
            "run_anticipation_routine classified confirm-gated "
            "per parent ruling; round-3 section F fix F-F303 "
            "(2026-11-21): 166 -> 167 — notify_user classified "
            "confirm-gated")

    def test_snapshot_entry_is_confirm_gated(self):
        snap = json.loads(_SNAPSHOT.read_text(encoding="utf-8"))
        self.assertEqual(
            snap["run_anticipation_routine"],
            {"confirm": True, "free": None, "read": False},
            "snapshot must agree with the code: the stale "
            "'executor dispatch' entry is what let the tool run "
            "ungated while the snapshot claimed it was classified")

    def test_run_plan_still_confirm_gated(self):
        # The ruling's precedent: the two routine runners share
        # the gate. If run_plan ever leaves it, this fails first.
        self.assertIn("run_plan", _CONFIRM_GATE_TOOLS)


class TestTeachRankingAfterAnticipationTool(unittest.TestCase):
    def test_teach_phrase_surfaces_all_teach_tools(self):
        ranked = _toolbox.rank_tools_keyword(
            tools, "teach me a routine", limit=8)
        for tool in TEACH_TOOLS:
            self.assertIn(tool, ranked, ranked)

    def test_list_my_routines_still_routes_to_list_routines(self):
        ranked = _toolbox.rank_tools_keyword(
            tools, "list my routines", limit=8)
        self.assertEqual(ranked[0], "list_routines", ranked)

    def test_replay_my_routine_still_routes_to_run_routine(self):
        ranked = _toolbox.rank_tools_keyword(
            tools, "replay my routine", limit=8)
        self.assertEqual(ranked[0], "run_routine", ranked)

    def test_show_taught_sequences_surfaces_list_tool(self):
        ranked = _toolbox.rank_tools_keyword(
            tools, "show my taught sequences", limit=8)
        self.assertEqual(ranked[0], "teach_list_sequences", ranked)

    def test_record_phrase_still_ranks_record_first(self):
        ranked = _toolbox.rank_tools_keyword(
            tools, "record a sequence", limit=8)
        self.assertEqual(ranked[0], "teach_record_sequence", ranked)


class TestDoctorLabelAfterFollowup(unittest.TestCase):
    def test_doctor_label_counts_sixty_offered(self):
        import doctor as doctor_mod
        seen = []
        saved = doctor_mod.report
        doctor_mod.report = lambda s, l, d="", f="": seen.append((s, l, d))
        try:
            doctor_mod.check_tool_router()
        finally:
            doctor_mod.report = saved
        router = [d for s, l, d in seen if l == "Tool router"]
        self.assertEqual(len(router), 1)
        detail = router[0]
        self.assertIn("63 offered declarations", detail)  # INTENTIONAL — round-3 fix Q6 (2026-11-19): 60 -> 61 — one new tool get_morning_briefing joins the routed core set; Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Phase 14 (14a, 2026-12-05): routed core 62 -> 63 — get_email_triage joins CORE_TOOL_PRIORITY (read)
        self.assertIn("(62 resident tools + use_toolbox)", detail)  # INTENTIONAL — round-3 fix Q6 (2026-11-19): 59 -> 60 — one new tool get_morning_briefing joins the routed core set; Stage 0 features batch 2 (2026-11-22): census 758/2079/383/375/167 -> 762/2095/384/378/169; Phase 14 (14a, 2026-12-05): resident 61 -> 62 — get_email_triage joins CORE_TOOL_PRIORITY


if __name__ == "__main__":
    unittest.main()
