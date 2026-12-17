import asyncio
import contextlib
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from core import scheduled_agents as sa
from core.anticipation_routines import Routine
from core.brain import planner, planner_checkpoint as pc
from core.brain import planner_plans as pp, planner_routines as pr
from core.brain.checkpoint import CheckpointRun, CheckpointStore
from core.brain.task_coordinator_steps import StepDef
from core.memory.playbook_store import PlaybookStore
import core.w7_wiring_anticipation as wa

OK = {"status": "success", "result": "done"}
FAIL = {"status": "error", "kind": "failed", "message": "boom"}


class FakeRegistry:
    def __init__(self, results):
        self.results = results
        self.calls = []

    def get_declarations(self):
        return [{"name": name} for name in self.results]

    def validate_args(self, tool, args):
        return None

    def execute(self, tool, args):
        self.calls.append((tool, dict(args or {})))
        result = self.results[tool]
        return dict(result(args) if callable(result) else result)


class StressCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.routines_path = Path(self._tmp.name) / "routines.json"
        self.plans_path = Path(self._tmp.name) / "plans.json"

    @contextlib.contextmanager
    def patched_paths(self):
        with mock.patch.object(planner, "_ROUTINES_PATH",
                               self.routines_path), \
                mock.patch.object(pr, "_ROUTINES_PATH",
                                  self.routines_path), \
                mock.patch.object(planner, "_PLANS_PATH",
                                  self.plans_path), \
                mock.patch.object(pp, "_PLANS_PATH", self.plans_path), \
                mock.patch.object(pc, "_PLANS_PATH", self.plans_path):
            yield

    def run_legacy(self, records, results, name="r"):
        self.routines_path.write_text(json.dumps(records),
                                      encoding="utf-8")
        fake = FakeRegistry(results)
        with self.patched_paths(), \
                mock.patch("core.funnel.tools_registry.tools", fake):
            out = pr.run_routine(name)
        return out, fake

    def run_steps(self, steps, results, allowed=None):
        fake = FakeRegistry(results)
        manifest = {"allowed_tools": allowed or list(results),
                    "side_effects": ["run_tool"]}
        with mock.patch.object(sa, "_record_run"):
            result = sa._run_steps_job(
                "routine:r", manifest,
                {"job_id": "routine:r", "kind": "steps",
                 "steps": steps}, fake)
        return result, fake


class NestedDispatchTests(StressCase):
    def test_when_probe_cannot_dispatch_or_delete(self):
        probes = (
            {"tool": "scheduled_agents",
             "args": {"action": "run_routine", "name": "x"}},
            {"tool": "use_toolbox",
             "args": {"action": "call", "tool": "run_routine",
                      "args": {"name": "x"}}},
            {"tool": "run_anticipation_routine", "args": {"name": "x"}},
            {"tool": "delete_routine", "args": {"name": "x"}},
            {"tool": "scheduled_agents",
             "args": {"action": "save_routine", "name": "x"}},
        )
        for probe in probes:
            out, fake = self.run_legacy(
                [{"name": "r", "actions": [
                    {"tool": "a", "args": {}, "when": probe}]}],
                {"a": OK, probe["tool"]: OK})
            self.assertEqual(fake.calls, [], probe)
            self.assertIn("skipped", out, probe)

    def test_action_toolbox_cannot_smuggle_nested_or_edit(self):
        for inner in ("run_routine", "run_anticipation_routine",
                      "save_routine", "delete_routine"):
            out, fake = self.run_legacy(
                [{"name": "r", "actions": [
                    {"tool": "use_toolbox",
                     "args": {"action": "call", "tool": inner,
                              "args": {}}}]}],
                {"use_toolbox": OK})
            self.assertEqual(fake.calls, [], inner)
            self.assertIn("halted", out, inner)

    def test_action_scheduled_management_refused_read_allowed(self):
        out, fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "scheduled_agents",
                 "args": {"action": "create_away_job"}}]}],
            {"scheduled_agents": OK})
        self.assertEqual(fake.calls, [])
        out, fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "scheduled_agents",
                 "args": {"action": "list"}}]}],
            {"scheduled_agents": OK})
        self.assertEqual([c[0] for c in fake.calls],
                         ["scheduled_agents"])

    def test_plan_step_cannot_dispatch_nested(self):
        self.plans_path.write_text(json.dumps([
            {"id": "p1", "goal": "g", "steps": [
                {"text": "s1", "tool": "scheduled_agents",
                 "args": {"action": "run_routine", "name": "x"},
                 "status": "pending"}]}]), encoding="utf-8")
        fake = FakeRegistry({"scheduled_agents": OK})
        with self.patched_paths(), \
                mock.patch("core.funnel.tools_registry.tools", fake):
            out = asyncio.run(pc.run_plan("p1"))
        self.assertEqual(fake.calls, [])
        self.assertIn("halted", out)

    def test_steps_job_toolbox_nested_refused(self):
        result, fake = self.run_steps(
            [{"tool": "use_toolbox",
              "args": {"action": "call", "tool": "run_routine",
                       "args": {"name": "r"}}}],
            {"use_toolbox": OK})
        self.assertFalse(result["ok"])
        self.assertEqual(fake.calls, [])


class ConditionTests(StressCase):
    def test_expect_status_error_passes_when_probe_errors(self):
        out, fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "a", "args": {},
                 "when": {"tool": "probe", "args": {},
                          "expect_status": "error",
                          "expect_contains": "boom"}}]}],
            {"a": OK, "probe": FAIL})
        self.assertEqual([c[0] for c in fake.calls], ["probe", "a"])
        self.assertIn("all 1 action(s) completed", out)

    def test_expect_status_error_fails_when_probe_succeeds(self):
        out, fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "a", "args": {},
                 "when": {"tool": "probe", "args": {},
                          "expect_status": "error"}}]}],
            {"a": OK, "probe": OK})
        self.assertEqual([c[0] for c in fake.calls], ["probe"])
        self.assertIn("skipped", out)

    def test_invalid_expect_status_rejected_at_save(self):
        with self.patched_paths():
            out = pr.save_routine("r", [
                {"tool": "a", "args": {},
                 "when": {"tool": "probe", "expect_status": "banana"}}])
        self.assertIn("Could not save", out)
        self.assertIn("expect_status", out)

    def test_malformed_check_never_crashes_and_case_insensitive(self):
        self.assertFalse(pp.check_result({"contains": 123}, OK)[0])
        self.assertFalse(pp.check_result({"contains": ["x"]}, OK)[0])
        self.assertTrue(pp.check_result({"status": "SUCCESS"}, OK)[0])
        out, _fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "a", "args": {}, "check": {"contains": 123}}]}],
            {"a": OK})
        self.assertIn("No routine named", out)
        self.assertIn("damaged", out)

    def test_stepdef_preserves_when_expect_fields(self):
        step = StepDef.from_mapping({
            "tool": "a", "args": {},
            "when": {"tool": "probe", "args": {},
                     "expect_contains": "yes",
                     "expect_status": "error"}})
        self.assertEqual(step.when["expect_contains"], "yes")
        self.assertEqual(step.when["expect_status"], "error")
        with self.assertRaises(ValueError):
            StepDef.from_mapping({
                "tool": "a",
                "when": {"tool": "probe", "expect_contains": 3}})


class BoundsTests(StressCase):
    def test_steps_job_goto_outside_halts_not_ok(self):
        result, fake = self.run_steps(
            [{"tool": "a", "args": {}, "on_fail": {"goto": 999}},
             {"tool": "b", "args": {}}],
            {"a": FAIL, "b": OK})
        self.assertFalse(result["ok"])
        self.assertEqual(fake.calls, [])
        self.assertIn("outside", result["reason"])

    def test_steps_job_non_dict_args_halts(self):
        result, fake = self.run_steps(
            [{"tool": "a", "args": "x"}], {"a": OK})
        self.assertFalse(result["ok"])
        self.assertEqual(fake.calls, [])

    def test_routine_name_and_args_bounds(self):
        with self.patched_paths():
            self.assertIn("Cannot save", pr.save_routine(
                "x" * 201, [{"tool": "a", "args": {}}]))
            deep = {}
            cursor = deep
            for _ in range(30):
                cursor["n"] = {}
                cursor = cursor["n"]
            self.assertIn("nested deeper", pr.save_routine(
                "deep", [{"tool": "a", "args": deep}]))
            self.assertIn("65536", pr.save_routine(
                "big", [{"tool": "a", "args": {"x": "y" * 70000}}]))

    def test_anticipation_caps_and_string_actions(self):
        with self.assertRaises(ValueError):
            Routine(name="r", trigger="t", actions="open notepad")
        with self.assertRaises(ValueError):
            Routine(name="r", trigger="t", actions=["x"] * 101)
        with self.assertRaises(ValueError):
            Routine(name="x" * 201, trigger="t", actions=["a"])

    def test_playbook_step_cap(self):
        store = PlaybookStore(path=Path(self._tmp.name) / "pb.json")
        result = store.add("lesson", [{"tool": "a"}] * 101,
                           proof_job_id="p1")
        self.assertFalse(result["added"])
        self.assertIn("100", result["reason"])


class EditingWhileRunningTests(StressCase):
    def test_duplicate_names_delete_and_save_collapse(self):
        self.routines_path.write_text(json.dumps([
            {"name": "Morning", "actions": [{"tool": "a", "args": {}}]},
            {"name": "morning", "actions": [{"tool": "b", "args": {}}]}]),
            encoding="utf-8")
        with self.patched_paths():
            out = pr.save_routine("MORNING", [{"tool": "c", "args": {}}])
            self.assertIn("duplicate", out)
            self.assertEqual([r["name"] for r in pr.get_routines()],
                             ["MORNING"])
            pr.delete_routine("morning")
            self.assertEqual(pr.get_routines(), [])

    def test_concurrent_saves_lose_nothing(self):
        self.routines_path.write_text("[]", encoding="utf-8")
        with self.patched_paths():
            threads = [threading.Thread(
                target=pr.save_routine,
                args=(name, [{"tool": "a", "args": {}}]))
                for name in ("one", "two", "three", "four")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=10)
            self.assertEqual(
                sorted(r["name"] for r in pr.get_routines()),
                ["four", "one", "three", "two"])

    def test_plan_persist_keeps_concurrent_create(self):
        self.plans_path.write_text(json.dumps([
            {"id": "p1", "goal": "g", "steps": [
                {"text": "s1", "tool": "a", "args": {},
                 "status": "pending"}]}]), encoding="utf-8")

        def edit(_args):
            current = json.loads(self.plans_path.read_text())
            current.append({"id": "p2", "goal": "new", "steps": []})
            self.plans_path.write_text(json.dumps(current))
            return dict(OK)

        fake = FakeRegistry({"a": edit})
        with self.patched_paths(), \
                mock.patch("core.funnel.tools_registry.tools", fake):
            out = asyncio.run(pc.run_plan("p1"))
        self.assertIn("1/1", out)
        self.assertEqual(
            [p["id"] for p in json.loads(self.plans_path.read_text())],
            ["p1", "p2"])

    def test_plan_deleted_mid_run_not_resurrected(self):
        self.plans_path.write_text(json.dumps([
            {"id": "p1", "goal": "g", "steps": [
                {"text": "s1", "tool": "a", "args": {},
                 "status": "pending"}]}]), encoding="utf-8")

        def delete(_args):
            self.plans_path.write_text("[]")
            return dict(OK)

        fake = FakeRegistry({"a": delete})
        with self.patched_paths(), \
                mock.patch("core.funnel.tools_registry.tools", fake):
            out = asyncio.run(pc.run_plan("p1"))
        self.assertEqual(json.loads(self.plans_path.read_text()), [])
        self.assertIn("deleted while it was running", out)

    def test_second_plan_run_refused_while_first_runs(self):
        self.plans_path.write_text(json.dumps([
            {"id": "p1", "goal": "g", "steps": [
                {"text": "s1", "tool": "a", "args": {},
                 "status": "pending"}]}]), encoding="utf-8")
        seen = []

        def reenter(_args):
            worker = threading.Thread(
                target=lambda: seen.append(asyncio.run(pc.run_plan("p1"))))
            worker.start()
            worker.join(timeout=10)
            return dict(OK)

        fake = FakeRegistry({"a": reenter})
        with self.patched_paths(), \
                mock.patch("core.funnel.tools_registry.tools", fake):
            out = asyncio.run(pc.run_plan("p1"))
        self.assertIn("already running", seen[0])
        self.assertEqual([c[0] for c in fake.calls], ["a"])
        self.assertIn("1/1", out)


class ResumeHonestyTests(StressCase):
    def test_halt_warns_rerun_repeats_completed(self):
        out, _fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "a", "args": {}},
                {"tool": "b", "args": {},
                 "check": {"contains": "expected"}}]}],
            {"a": OK, "b": OK})
        self.assertIn("starts again from step 1", out)

    def test_checkpoint_resume_refuses_changed_plan(self):
        store = CheckpointStore(Path(self._tmp.name) / "ckpt")
        calls = []

        def executor(step):
            calls.append(step["tool"])
            return {"ok": True, "result": "done", "legs": []}

        plan = [{"tool": "a", "args": {}}, {"tool": "b", "args": {},
                                            "confirm": True}]
        run = CheckpointRun("job", plan, executor, store, epoch="e1")
        self.assertEqual(run.run()["state"], "paused")
        changed = [{"tool": "a", "args": {}}, {"tool": "c", "args": {}}]
        resumed = CheckpointRun("job", changed, executor, store,
                                epoch="e1")
        outcome = resumed.resume("approve", "e1")
        self.assertEqual(outcome["state"], "plan_changed")
        self.assertEqual(calls, ["a"])
        shorter = [{"tool": "a", "args": {}}]
        resumed = CheckpointRun("job", shorter, executor, store,
                                epoch="e1")
        self.assertEqual(resumed.run(resume=True)["state"],
                         "plan_changed")
        self.assertEqual(calls, ["a"])

    def test_anticipation_refusal_text_is_failure(self):
        fake = FakeRegistry({"a": {
            "status": "success",
            "result": "Refused: needs confirmation"}})
        with mock.patch("core.funnel.tools_registry.tools", fake):
            with self.assertRaises(wa.AnticipationStepError):
                wa._dispatch_step("a", {}, "a")


if __name__ == "__main__":
    unittest.main()
