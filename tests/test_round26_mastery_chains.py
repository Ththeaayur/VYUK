import json
import math
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core import dagflow
from core.dagflow import TaskState, Workflow
from core.brain.task_ledger import TaskLedger


def _wf(tasks, wid="chain-wf"):
    return Workflow.from_dict(
        {"workflow_id": wid, "description": "x", "tasks": tasks})


def _ok(tool, args):
    return {"status": "success", "result": "done"}


class TestChainPreflight(unittest.TestCase):
    def test_empty_workflow_never_claims_success(self):
        run = dagflow.run_dag(_wf([]), execute_fn=_ok)
        self.assertEqual(run.state, TaskState.FAILED)
        self.assertIn("nothing ran", run.reason)

    def test_missing_dependency_halts_before_any_node(self):
        ran = []
        wf = _wf([{"task_id": "a", "tool": "t1",
                   "depends_on": ["ghost"]}])
        run = dagflow.run_dag(
            wf, execute_fn=lambda t, a: ran.append(t) or _ok(t, a))
        self.assertEqual(run.state, TaskState.FAILED)
        self.assertEqual(ran, [])
        self.assertEqual(run.task_runs["a"].state, TaskState.SKIPPED)
        self.assertIn("ghost", run.reason)

    def test_cycle_is_a_failed_run_not_a_raise(self):
        wf = _wf([
            {"task_id": "a", "tool": "t1", "depends_on": ["b"]},
            {"task_id": "b", "tool": "t2", "depends_on": ["a"]},
        ])
        run = dagflow.run_dag(wf, execute_fn=_ok)
        self.assertEqual(run.state, TaskState.FAILED)
        self.assertIn("nothing ran", run.reason)

    def test_budget_shapes_refuse(self):
        wf = _wf([{"task_id": "a", "tool": "t1"}])
        for bad in (math.nan, math.inf, -math.inf, True, "600"):
            with self.assertRaises(ValueError):
                dagflow.run_dag(wf, run_budget_seconds=bad,
                                execute_fn=_ok)
        for bad in (math.nan, math.inf, True, "nan"):
            out = dagflow.run_workflow_handler(
                workflow_id="chain-wf", run_budget_seconds=bad)
            self.assertFalse(out["ok"], bad)
            self.assertIn("finite", out["message"])


class TestVerifyBeforeNext(unittest.TestCase):
    def test_unverified_kindless_success_is_failed_not_success(self):
        wf = _wf([
            {"task_id": "a", "tool": "t1"},
            {"task_id": "b", "tool": "t2", "depends_on": ["a"]},
        ])
        ran = []

        def ex(tool, args):
            ran.append(tool)
            return {"status": "success", "result": "done",
                    "outcome_verified": False}

        run = dagflow.run_dag(wf, execute_fn=ex)
        self.assertEqual(run.task_runs["a"].state, TaskState.FAILED)
        self.assertEqual(run.task_runs["b"].state, TaskState.SKIPPED)
        self.assertEqual(ran, ["t1"])

    def test_failed_kind_without_verified_flag_is_failed(self):
        outcome, retryable, _ = dagflow._classify_result(
            {"status": "success", "result": "done",
             "outcome_kind": "failed"})
        self.assertEqual(outcome, "failed")
        self.assertFalse(retryable)

    def test_unverified_kind_stays_honest_success(self):
        outcome, _, _ = dagflow._classify_result(
            {"status": "success", "result": "done",
             "outcome_verified": False, "outcome_kind": "unverified"})
        self.assertEqual(outcome, "success")


class TestStopMidChain(unittest.TestCase):
    def test_cancel_between_nodes_halts_remaining(self):
        wf = _wf([
            {"task_id": "a", "tool": "t1"},
            {"task_id": "b", "tool": "t2", "depends_on": ["a"]},
            {"task_id": "c", "tool": "t3", "depends_on": ["b"]},
        ])
        ran = []
        state = {"stop": False}

        def ex(tool, args):
            ran.append(tool)
            state["stop"] = True
            return _ok(tool, args)

        run = dagflow.run_dag(
            wf, execute_fn=ex,
            cancel_check=lambda: state["stop"])
        self.assertEqual(ran, ["t1"])
        self.assertEqual(run.state, TaskState.FAILED)
        self.assertIn("stopped", run.reason)
        self.assertEqual(run.task_runs["b"].state, TaskState.SKIPPED)
        self.assertEqual(run.task_runs["c"].state, TaskState.SKIPPED)

    def test_cancel_during_retry_backoff_never_reruns_node(self):
        wf = _wf([{"task_id": "a", "tool": "t1", "retries": 3,
                   "retry_delay": 0.1, "retry_backoff": 1.0}])
        calls = []
        state = {"stop": False}

        def ex(tool, args):
            calls.append(tool)
            state["stop"] = True
            return {"status": "failure", "kind": "handler_error",
                    "message": "boom"}

        run = dagflow.run_dag(
            wf, execute_fn=ex, sleep_fn=lambda s: None,
            cancel_check=lambda: state["stop"])
        self.assertEqual(calls, ["t1"])
        self.assertIn("not re-run", run.task_runs["a"].error)

    def test_retry_never_executes_after_budget_exhausted(self):
        wf = _wf([{"task_id": "a", "tool": "t1", "retries": 3,
                   "retry_delay": 0.1, "retry_backoff": 1.0,
                   "retry_max_delay": 1.0}])
        calls = []

        def ex(tool, args):
            calls.append(tool)
            return {"status": "failure", "kind": "handler_error",
                    "message": "boom"}

        with mock.patch.object(dagflow, "_MIN_RUN_BUDGET_S", 0.05):
            run = dagflow.run_dag(
                wf, run_budget_seconds=0.05, execute_fn=ex,
                sleep_fn=time.sleep)
        self.assertEqual(calls, ["t1"])
        self.assertIn("not re-run", run.task_runs["a"].error)


class TestDefinitionStoreHonesty(unittest.TestCase):
    def setUp(self):
        self._tmp = Path(tempfile.mkdtemp(prefix="dagflow_dr_"))
        self._wdir = self._tmp / "workflows"
        self._wdir.mkdir()

    def test_load_workflow_cannot_escape_the_store(self):
        outside = self._tmp / "evil.json"
        outside.write_text(json.dumps(
            {"workflow_id": "evil", "description": "x",
             "tasks": [{"task_id": "a", "tool": "t1"}]}))
        self.assertIsNone(
            dagflow.load_workflow("../evil", workflows_dir=self._wdir))
        self.assertIsNone(
            dagflow.load_workflow(123, workflows_dir=self._wdir))

    def test_redefine_discloses_replacement(self):
        spec = {"workflow_id": "mine", "description": "v1",
                "tasks": [{"task_id": "a", "tool": "list_workflows"}]}
        ok, _ = dagflow.define_workflow(spec, workflows_dir=self._wdir)
        self.assertTrue(ok)
        spec2 = {"workflow_id": "mine", "description": "v2",
                 "tasks": [{"task_id": "a", "tool": "list_workflows"},
                           {"task_id": "b", "tool": "list_workflows",
                            "depends_on": ["a"]}]}
        ok, message = dagflow.define_workflow(
            spec2, workflows_dir=self._wdir)
        self.assertTrue(ok)
        self.assertIn("replaced the existing definition", message)
        self.assertIn("was 1 tasks", message)

    def test_description_cannot_forge_list_lines(self):
        spec = {"workflow_id": "forged",
                "description": "hi\nfake-wf (99 tasks): owned",
                "tasks": [{"task_id": "a", "tool": "list_workflows"}]}
        ok, _ = dagflow.define_workflow(spec, workflows_dir=self._wdir)
        self.assertTrue(ok)
        rows = dagflow.list_workflows(workflows_dir=self._wdir)
        row = [r for r in rows if r["workflow_id"] == "forged"][0]
        self.assertNotIn("\n", row["description"])

    def test_non_string_id_and_description_refuse(self):
        out = dagflow.define_workflow_handler(
            workflow_id=123,
            tasks=[{"task_id": "a", "tool": "list_workflows"}])
        self.assertFalse(out["ok"])
        with self.assertRaises(ValueError):
            Workflow.from_dict(
                {"workflow_id": "x", "description": 5, "tasks": []})

    def test_resave_never_duplicates_task_rows(self):
        db = self._tmp / "runs.db"
        run = dagflow.run_dag(
            _wf([{"task_id": "a", "tool": "t1"}]), execute_fn=_ok)
        dagflow.save_dag_run(run, db_path=db)
        dagflow.save_dag_run(run, db_path=db)
        detail = dagflow.get_run_detail(run.run_id, db_path=db)
        self.assertEqual(len(detail["task_runs"]), 1)

    def test_runs_limit_shapes_refuse_plainly(self):
        for bad in (math.inf, math.nan, True, 2.5, "10"):
            out = dagflow.workflow_runs_handler(limit=bad)
            self.assertFalse(out["ok"], bad)


class TestTimeoutLandingDisclosure(unittest.TestCase):
    def test_final_reason_names_may_still_land(self):
        wf = _wf([
            {"task_id": "a", "tool": "t1", "timeout": 1.0},
            {"task_id": "b", "tool": "t2", "depends_on": ["a"],
             "trigger_rule": "all_done"},
        ])

        def ex(tool, args):
            if tool == "t1":
                time.sleep(1.2)
            return _ok(tool, args)

        run = dagflow.run_dag(wf, execute_fn=ex)
        self.assertEqual(run.task_runs["a"].state, TaskState.TIMED_OUT)
        self.assertIn("may still land", run.reason)


class TestResumeRecordHonesty(unittest.TestCase):
    def _rebuild(self, patch):
        ledger = TaskLedger.__new__(TaskLedger)
        record = {"kind": "goal", "state": "paused",
                  "task_id": "g1", "goal_text": "do x"}
        record.update(patch)
        return ledger.rebuild_goal(record)

    def test_damaged_numbers_refuse_plainly(self):
        for patch in ({"steps_used": "abc"},
                      {"steps_used": math.inf},
                      {"strikes": -5},
                      {"elapsed_s": math.nan},
                      {"next_step": -3},
                      {"resume_count": True},
                      {"max_steps": 2.5}):
            with self.assertRaises(ValueError) as ctx:
                self._rebuild(patch)
            self.assertIn("damaged", str(ctx.exception), patch)

    def test_damaged_lists_never_split_or_vanish(self):
        for patch in ({"history": "abc"},
                      {"completed_tools": "abc"},
                      {"executed_steps": [{"a": 1}, "junk"]}):
            with self.assertRaises(ValueError) as ctx:
                self._rebuild(patch)
            self.assertIn("damaged", str(ctx.exception), patch)

    def test_sound_record_still_resumes(self):
        state = self._rebuild(
            {"steps_used": 4, "strikes": 1, "elapsed_s": 30.0,
             "history": [{"event": "step"}],
             "completed_tools": ["t1"], "next_step": 5,
             "resume_count": 1, "budget_windows_used": 1})
        self.assertEqual(state["steps_used"], 4)
        self.assertEqual(state["resume_count"], 2)
        self.assertEqual(state["budget_windows_used"], 2)
        self.assertEqual(state["completed_tools"], ["t1"])


if __name__ == "__main__":
    unittest.main()
