"""Round-3 fix #4 (T12): run_plan is a real voice tool.

Section-A finding A-RU1 (BLOCKING): `run_plan` was not a
registered tool and not offered in the desktop profile — a
live "run my morning plan" produced zero tool calls.

This suite pins the ruling (parent, 2026-11-17): `run_plan`
becomes a real voice tool, confirm-gated, owner-created plans
only; `run_goal` stays unreachable.

The store is a temp file per test (core/brain/planner_plans
_PLANS_PATH patched), so no plan ever touches data/plans.json;
setUpModule/tearDownModule also back up and restore the whole
data/ directory, the test_anticipation_executor pattern.
"""
try:
    from _census import DESKTOP_OFFERED_COUNT, TOOL_COUNT
except ImportError:
    from tests._census import DESKTOP_OFFERED_COUNT, TOOL_COUNT

import json
import pathlib
import shutil
import tempfile
import unittest
from unittest import mock

from core import confirm_gate as cg
from core.brain import planner
from core.brain import planner_plans
from core.confirm_gate_allowlist import kind_args_check, passes_safe_shape
from core.funnel import tool_classification as tc
from core.funnel.tool_profiles import DESKTOP_TOOL_PRIORITY
from core.funnel.toolbox_tokens import CORE_TOOL_PRIORITY
from core.funnel.tool_profiles import desktop_declarations
from core.funnel.tools_registry import tools as TOOLS

ROOT = pathlib.Path(__file__).resolve().parents[1]

_DATA_BACKUP = None


def setUpModule():
    global _DATA_BACKUP
    data_dir = ROOT / "data"
    _DATA_BACKUP = tempfile.mkdtemp(prefix="r3f4_data_")
    if data_dir.is_dir():
        shutil.copytree(data_dir, _DATA_BACKUP, dirs_exist_ok=True)


def tearDownModule():
    global _DATA_BACKUP
    if _DATA_BACKUP is not None:
        data_dir = ROOT / "data"
        shutil.rmtree(data_dir, ignore_errors=True)
        shutil.copytree(_DATA_BACKUP, data_dir)
        shutil.rmtree(_DATA_BACKUP, ignore_errors=True)
    _DATA_BACKUP = None
    cg.register_handler(None)


def _decls():
    return {d["name"]: d for d in TOOLS.get_declarations()}


def _approve_all():
    cg.register_handler(lambda *a, **k: True)


def _no_handler():
    cg.register_handler(None)


class RunPlanToolTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._plans_path = (pathlib.Path(self._tmp.name)
                            / "plans.json")
        # The store path is read through FOUR module attributes:
        # loads resolve it through the facade (planner._PLANS_PATH,
        # the B23 live-read pattern in planner_storage._load_plans)
        # while saves use each family's own imported copy
        # (planner_plans, planner_checkpoint). All four must
        # point at the same temp file or create and run see
        # different stores.
        from core.brain import planner_checkpoint, planner_storage
        self._patchers = []
        for module in (planner, planner_plans, planner_checkpoint,
                       planner_storage):
            patcher = mock.patch.object(
                module, "_PLANS_PATH", self._plans_path)
            patcher.start()
            self._patchers.append(patcher)
        for patcher in self._patchers:
            self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)
        _approve_all()
        self.addCleanup(_no_handler)

    def _make_plan(self, goal="fieldcheck morning", steps=None):
        if steps is None:
            steps = [
                {"text": "Check the time",
                 "tool": "get_current_time_date", "args": {}},
                {"text": "Do a sum",
                 "tool": "quick_math", "args": {"expression": "2+2"}},
            ]
        result = planner.create_plan(goal, steps)
        self.assertIn("Plan plan-1 created", result)
        return "plan-1"

    # -- registration surfaces -------------------------------------

    def test_run_plan_registered_with_plan_id_only(self):
        decls = _decls()
        self.assertIn("run_plan", decls)
        decl = decls["run_plan"]
        self.assertEqual(decl["parameters"]["required"], ["plan_id"])
        # Owner-created ONLY, by shape: the tool takes exactly
        # one argument, the plan id. No goal, no steps — a
        # model-invented plan cannot be handed to it.
        self.assertEqual(
            set(decl["parameters"]["properties"]), {"plan_id"})
        self.assertIs(
            decl["parameters"].get("additionalProperties"), False)

    def test_census_moved_to_772_tools(self):  #Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171
        self.assertEqual(len(TOOLS.get_declarations()), TOOL_COUNT)  # Wave 3c wiring fix (2026-12-06): 863 -> 868 — 5 new Phase 18 voice tools; INTENTIONAL Wave 2 wiring fix (2026-12-06): 862 -> 863 — stop_goal; ; Stage 0 features batch 2 (Group E, 2026-11-22): 758 -> 762 — find_free_slots, snooze_email, cancel_calendar_event, reschedule_calendar_event added; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169; Darwin D1 (2026-11-23): census 769/2121/384/385/169 -> 772/2126/386/386/170; Build Phase 3 (2026-12-04): census 772/2126/386/386/170 -> 774/2128/388/386/170; Phase 9b (2026-12-04): census 774/2128/388/386/170 -> 775/2134/388/387/171; Phase 10d (2026-12-04): census 775/2134/388/387/171 -> 779/2159/388/391/171; Phase 14 (14a, 2026-12-05): census 779/2162/388/391/172 -> 781/2168/389/392/173 — get_email_triage (read, 1 property) + save_email_draft (effectful confirm-gated, 5 properties); Phase 15 fix-up (2026-12-05): census 782/2171/389/393/174/219 -> 785/2175/391/394/175/219 — summarise_meeting_recording (read, 1 property) + summarise_youtube_video (read, 1 property) + fix_pc (effectful confirm-gated, 2 properties); Phase 15 fix-up (2026-12-05): census 785/2175/391/394/175/219 -> 786/2177/391/395/175/220 — index_photos (effectful free-by-design, 2 properties); Wave 3 load-bearing fix-up (2026-12-05): census 786/2177/391/395/175/220 -> 793/2184/393/400/180/220 — reflex_game (T2, effectful, 3 props) + phone_link_call (T3, effectful, 1 prop) + resume_task + resume_goal (T2, effectful, 1 prop each) + list_interrupted (T0, read, 0 props) + list_lessons (T0, read, 0 props) + forget_lesson (T2, effectful, 1 prop); Phase 16 (2026-12-05): census 793/2184/393/400/180/220 -> 808/2208/400/408/187/221 — Phase 16: 15 tools (16a home x3, 16b watch, 16c timeline x3, 16d translate, 16e phone x4, 16f backup x3); Wave 3 Phase 17 items 17.1+17.2 (2026-12-06): census 808/2208/400/408/187/221 -> 811/2211/401/410/189/221 — vision_status (T0, read, 0 props) + vision_download (T2, effectful, 1 prop) + explore_app (T2, effectful, 2 props); Wave 3 Phase 17 item 17.4 (2026-12-06): census 811/2211/401/410/189/221 -> 812/2212/401/411/190/221 — offline_brain_race (T2, effectful, 1 prop); Wave 3 Phase 17 item 17.5 (2026-12-06): census 812/2212/401/411/190/221 -> 813/2212/402/411/190/221 — turn_timings (T0, read, 0 props); Wave 3 Phase 17 item 17.3 (2026-12-06): census 813/2212/402/411/190/221 -> 815/2215/403/412/191/221 — ask_preference (T2, effectful, 3 props) + preference_status (T0, read, 0 props); Wave 3 Phase 20 (2026-12-06): census 815/2215/403/412/191/221 -> 826/2254/405/421/200/221 — Phase 20 (2026-12-06): 11 tools (video x4, photos x5, YouTube x2); Wave 3 load-bearing fix-up (2026-12-05): census 826/2254/405/421/200/221 -> 857/2320/411/446/225/221 — Phase 21 (2026-12-06): 31 tools (print x3, 2FA x1, collab x6, timers x5, focus x4, terminal x1, pc2pc x3, eyes x6, legacy x2) + 2 notes props; Wave 3 Phase 22 (2026-12-06): census 857/2320/411/446/225/221 -> 862/2337/413/449/228/221 — mastery_practice (T2, effectful, 5 props) + mastery_review (T2, effectful, 3 props) + mastery_ledger (T0, read, 3 props) + mastery_report (T0, read, 2 props) + mastery_table (T2, effectful, 4 props); Pin sweep (2026-12-06): 868 -> 930; Pin sweep (2026-12-06): 930 -> 933, 2461 -> 2466, 929 -> 932, 261 -> 262, 437 -> 439, 493 -> 494, 889 -> 892 — NG-1 + NG-3; Pin sweep (2026-12-10): 933 -> 934 — check_update_download_progress (pre-existing drift, present at 8917334)

    def test_desktop_profile_offers_run_plan(self):
        decls = desktop_declarations(TOOLS)
        names = [d["name"] for d in decls]
        self.assertIn("run_plan", names)
        self.assertEqual(len(names), DESKTOP_OFFERED_COUNT)  # INTENTIONAL — Run #35 Bug 2 (2026-12-09): 76 -> 86 -> 110 (full-crack close) — ten assistant-core info tools join the desktop profile; round-3 fix Q6 (2026-11-19): 59 -> 60 — one new tool get_morning_briefing joins the desktop profile; round-3 fix Q5+Q7 (2026-11-19): 60 -> 65 — remember_user_fact, recall_memories, quick_math, run_routine, save_routine join the desktop profile; Stage 0 features batch 3 (2026-11-22): census 762/2095/384/378/169 -> 764/2102/384/380/169; Stage 0 features batch 4 (2026-11-22): census 764/2102/384/380/169 -> 769/2121/384/385/169
        self.assertIn("run_plan", DESKTOP_TOOL_PRIORITY)
        self.assertIn("run_plan", CORE_TOOL_PRIORITY)

    # -- confirm gate ----------------------------------------------

    def test_run_plan_is_confirm_gated(self):
        self.assertEqual(tc.classify("run_plan"), "confirm")
        call = tc.classify_call("run_plan", {"plan_id": "plan-1"})
        self.assertTrue(call.needs_confirmation)
        self.assertFalse(call.is_read)

    def test_run_plan_is_never_always_allowable(self):
        # Membership in _CONFIRM_GATE_TOOLS bars the always-allow
        # shortcut structurally (confirm_gate_allowlist returns
        # "" for every confirm-gated tool).
        self.assertEqual(kind_args_check("run_plan"), "")
        self.assertFalse(passes_safe_shape("run_plan"))

    def test_run_plan_refuses_without_a_confirm_handler(self):
        self._make_plan()
        _no_handler()
        result = TOOLS.execute("run_plan", {"plan_id": "plan-1"})
        self.assertEqual(result.get("kind"), "not_confirmed")
        self.assertEqual(result.get("status"), "refused")

    # -- owner-created only ----------------------------------------

    def test_unknown_plan_id_is_refused_and_nothing_runs(self):
        result = TOOLS.execute("run_plan", {"plan_id": "plan-999"})
        text = result.get("result") or result.get("message") or ""
        self.assertIn("No plan found", text)
        self.assertIn("plan-999", text)
        self.assertEqual(result.get("status"), "success")

    def test_handler_refuses_unknown_plan_directly(self):
        text = planner.run_plan_tool("plan-999")
        self.assertIn("No plan found", text)
        self.assertIn("plan-999", text)

    # -- the run itself --------------------------------------------

    def test_handler_runs_a_saved_plan_to_completion(self):
        plan_id = self._make_plan()
        result = TOOLS.execute("run_plan", {"plan_id": plan_id})
        text = result.get("result") or result.get("message") or ""
        self.assertEqual(result.get("status"), "success")
        self.assertIn("Plan plan-1 finished: 2/2 step(s) done.", text)
        progress = planner.plan_progress(plan_id)
        self.assertEqual(progress["done"], 2)
        self.assertTrue(progress["complete"])

    def test_undeclared_step_is_resolved_at_run_time(self):
        # A plain-language step (no tool named) is resolved by
        # the fix #32 production executor at RUN time — the same
        # resolver as run_anticipation_routine — never guessed.
        planner.create_plan("plain morning", [
            {"text": "Tell me the time"},
        ])
        result = TOOLS.execute("run_plan", {"plan_id": "plan-1"})
        text = result.get("result") or result.get("message") or ""
        self.assertEqual(result.get("status"), "success")
        self.assertIn("Plan plan-1 finished: 1/1 step(s) done.", text)
        progress = planner.plan_progress("plan-1")
        self.assertEqual(progress["done"], 1)

    def test_unresolvable_step_halts_naming_the_step(self):
        planner.create_plan("wobble", [
            {"text": "Do the thing with the wobble"},
        ])
        result = TOOLS.execute("run_plan", {"plan_id": "plan-1"})
        text = result.get("result") or result.get("message") or ""
        self.assertIn("halted", text)
        self.assertIn("wobble", text)
        progress = planner.plan_progress("plan-1")
        self.assertEqual(progress["done"], 0)

    def test_confirm_gated_step_pauses_the_plan(self):
        # The run approves STARTING the plan, never its steps:
        # the handler approves run_plan itself but denies the
        # confirm-gated step inside it, so the plan starts, the
        # first step runs, and the second step pauses the plan
        # there — never auto-confirmed.
        planner.create_plan("gated morning", [
            {"text": "Check the time",
             "tool": "get_current_time_date", "args": {}},
            {"text": "Run a shell command",
             "tool": "run_command", "args": {"command": "echo hi"}},
        ])
        cg.register_handler(lambda name, *a, **k: name == "run_plan")
        result = TOOLS.execute("run_plan", {"plan_id": "plan-1"})
        text = result.get("result") or result.get("message") or ""
        self.assertIn("halted", text)
        self.assertIn("Plan stopped at step 2 of 2", text)
        progress = planner.plan_progress("plan-1")
        self.assertEqual(progress["done"], 1)
        self.assertFalse(progress["complete"])

    def test_nested_routine_step_is_refused_by_the_walk(self):
        planner.create_plan("nested", [
            {"text": "Run the morning routine",
             "tool": "run_routine", "args": {"name": "morning"}},
        ])
        result = TOOLS.execute("run_plan", {"plan_id": "plan-1"})
        text = result.get("result") or result.get("message") or ""
        self.assertIn("cannot nest", text)
        progress = planner.plan_progress("plan-1")
        self.assertEqual(progress["done"], 0)

    # -- run_goal stays unreachable --------------------------------

    def test_run_goal_stays_unreachable(self):
        decls = _decls()
        self.assertNotIn("run_goal", decls)
        names = [d["name"] for d in desktop_declarations(TOOLS)]
        self.assertNotIn("run_goal", names)
        self.assertNotIn("run_goal", DESKTOP_TOOL_PRIORITY)
        self.assertNotIn("run_goal", CORE_TOOL_PRIORITY)
        self.assertFalse(hasattr(planner, "run_goal_tool"))


if __name__ == "__main__":
    unittest.main()
