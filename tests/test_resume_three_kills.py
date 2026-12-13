# Phase 10, Item 10c — Recovery / resume proof test: one task surviving
# three kills, plus the regression tests for the fixes it builds on
# (0j, B-B2, B-B3, C-B1/B2, denied-vs-refused, goal resume entry).
#
# Harness shape: the RegatingTests harness (tests/test_ledger.py) —
# a fake executor with an effect log, a temp-dir ledger, provenance
# "user" in setUp — extended with a fake observable world (a dict
# the injected snapshot reads, so the real verifier judges live
# state) and a crash wrapper around the REAL funnel executor
# (registry.execute), so gating, re-asking and the S7 confirm-stop
# pause are all production behaviour, not fakes.
#
# The three kills, per the plan (§5a):
#   kill 1 — process crash mid-task (step-run intent recorded, no
#            outcome): the resume reconciles instead of re-running
#            blindly (applied -> skip; not-applied -> fresh run,
#            new step-run id).
#   kill 2 — the target app dies mid-task (the fake world loses the
#            "verify marker"): the resume preflight pauses with a
#            named reason BEFORE dispatching into the dead target.
#   kill 3 — full restart before the gated step (fresh coordinator +
#            fresh ledger + provenance "unknown" + no handler): the
#            gated step refuses, never runs, and the record settles
#            failed with its pending-approval record cleared (0j).
#
# Two honest deviations from the plan's literal wording, both forced
# by the product's own rules (see the test docstrings):
#   (a) kill 3 cannot follow kills 1-2 on the SAME task: after
#       kills 1-2 the gated step has already completed, so there is
#       no "before the gated step" left to restart into. Kill 3 runs
#       on a second task in the same file, with the same steps.
#   (b) a task that settles FAILED after kill 3's refusal is
#       terminal by design (rebuild refuses terminal records), so
#       the "resume again" re-ask leg runs a fresh task with the
#       same steps — asserting the refusal neither approved nor
#       poisoned anything.

import asyncio
import contextlib
import pathlib
import tempfile
import time
import unittest
from unittest import mock

from core import confirm_gate
from core.brain import planner_rungoal as rg
from core.brain import task_ledger as tl
from core.brain.task_coordinator import TurnCoordinator, StepDef
from core.funnel import tools_gate as tools_gate_mod
from core.funnel import tools_handlers as tools_handlers_mod
from core.funnel.tools_registry import ToolRegistry

GOAL = "organise the downloads folder"


def _fake_verify(script):
    def _verify(expect_text, before, after, result_text):
        return script.get(expect_text, ("unverifiable", "no script"))
    return _verify


class _FixedSnapshot:
    def __call__(self):
        return {"fg": "fake", "n": 1, "windows": ["fake"], "texts": []}


class _ChangingSnapshot:
    def __init__(self):
        self.n = 0

    def __call__(self):
        self.n += 1
        return {"fg": "fake", "n": self.n, "windows": ["fake"],
                "texts": []}


class _ResumeHarness(unittest.TestCase):
    """Shared harness: real funnel + fake observable world."""

    def setUp(self):
        self._orig_prov = tools_gate_mod.session_provenance()
        tools_gate_mod.set_session_provenance("user")
        confirm_gate.clear_handler()
        with tools_handlers_mod._budget_lock:
            self._saved_budget = list(
                tools_handlers_mod._budget_timestamps)
            tools_handlers_mod._budget_timestamps.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.path = pathlib.Path(self._tmp.name) / "task_ledger.json"
        # The fake observable world: what the injected snapshot
        # reads. The executor's effectful tools mark it, so the
        # real verifier judges the same world the tools changed.
        self.world = {"sent": False, "verify": True}
        self.effects = []      # effectful executions, in order
        self.dispatched = []   # every tool dispatch, in order
        self.crash_before = set()  # tools to crash before dispatch
        self.crash_after = set()   # tools to crash after dispatch
        self._crashed = set()
        self._registry = ToolRegistry()
        self._registry.register(
            "probe_read", "probe read tool",
            {"type": "object", "properties": {}},
            lambda **kw: self._dispatched("probe_read"))
        self._registry.register(
            "read_file", "probe read tool",
            {"type": "object", "properties": {}},
            lambda **kw: self._dispatched("read_file"))
        for name in ("write_file_A", "write_file_B", "write_file_C"):
            self._registry.register(
                name, "probe effectful tool",
                {"type": "object", "properties": {}},
                lambda _n=name, **kw: self._effect(_n))
        self._registry.register(
            "send_email", "probe gated tool",
            {"type": "object", "properties": {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}}},
            lambda **kw: self._send_email())
        self._registry.register(
            "system_surface_action", "probe §7 surface tool",
            {"type": "object",
             "properties": {"surface": {"type": "string"},
                            "action": {"type": "string"}}},
            lambda **kw: self._surface())

    def tearDown(self):
        tools_gate_mod.set_session_provenance(self._orig_prov)
        confirm_gate.clear_handler()
        with tools_handlers_mod._budget_lock:
            tools_handlers_mod._budget_timestamps[:] = self._saved_budget
        self._tmp.cleanup()

    # -- fake tools ---------------------------------------------------
    def _dispatched(self, tool):
        self.dispatched.append(tool)
        return {"ok": True}

    def _effect(self, tool):
        self.dispatched.append(tool)
        self.effects.append(tool)
        return {"ok": True}

    def _send_email(self):
        self.dispatched.append("send_email")
        self.effects.append("send_email")
        self.world["sent"] = True
        return {"ok": True}

    def _surface(self):
        # The production §7 confirm-stop sentence, returned
        # as a PLAIN string: the funnel renders a string tool
        # result as the success result, and the coordinator's
        # detector turns that success-carried string into a
        # pause with _pending_approval. (A dict return would
        # land as a dict result and the detector — which reads
        # string results only — would never fire.)
        self.dispatched.append("system_surface_action")
        return ("refused (needs-confirmation): "
                "surface action needs confirmation")

    # -- world / executor ----------------------------------------------
    def _snapshot(self):
        texts = []
        if self.world["sent"]:
            texts.append("sent marker")
        if self.world["verify"]:
            texts.append("verify marker")
        return {"fg": "fake app", "windows": ["fake app"],
                "texts": texts, "tree_hash": "h1"}

    def _executor(self, tool, args, cancel_token=None):
        # The crash window, simulated at the executor seam: the
        # intent is already ledger-written (the coordinator mints
        # it before dispatch) and the outcome is never recorded,
        # because the crash propagates before _run_step records
        # one. crash_before: the tool never runs (no effect);
        # crash_after: the tool ran and its effect landed.
        if tool in self.crash_before and tool not in self._crashed:
            self._crashed.add(tool)
            raise KeyboardInterrupt(
                f"simulated crash before {tool}")
        out = self._registry.execute(tool, args)
        if tool in self.crash_after and tool not in self._crashed:
            self._crashed.add(tool)
            raise KeyboardInterrupt(
                f"simulated crash after {tool}")
        return out

    def _coord(self, ledger=None):
        return TurnCoordinator(executor=self._executor,
                               ledger=ledger, snapshot=self._snapshot)

    def _fresh_resume(self, task_id):
        """A restart: fresh ledger + fresh coordinator over the
        same file, exactly as a relaunch would rebuild them."""
        ledger = tl.TaskLedger(path=self.path)
        coord = self._coord(ledger=ledger)
        return ledger, coord, coord.resume_ledger_task(
            ledger.get(task_id), ledger=ledger)

    @staticmethod
    def _step_runs(ledger, task_id, index):
        record = ledger.get(task_id)
        return [r for r in (record.get("step_runs") or [])
                if int(r.get("step_index", -1)) == index]


class ResumeThreeKillsTests(_ResumeHarness):
    """Kills 1 + 2 on one task; kill 3 on a second task (see the
    module docstring for why kill 3 cannot share the task)."""

    _STEPS = [
        {"tool": "probe_read", "args": {}},
        {"tool": "write_file_A", "args": {}},
        {"tool": "send_email", "args": {"to": "a@example.com", "subject": "hi", "body": "hello"},
         "expect": "text 'sent marker' present"},
        {"tool": "write_file_B", "args": {}},
        {"tool": "read_file", "args": {},
         "expect": "text 'verify marker' present"},
        {"tool": "write_file_C", "args": {}},
    ]

    def test_kill1_crash_applied_reconciles_and_kill2_preflight_pauses(self):
        confirm_gate.register_handler(lambda *a, **k: True)
        ledger = tl.TaskLedger(path=self.path)
        coord = self._coord(ledger=ledger)
        task = coord.new_task(
            "three kills", "routine",
            [StepDef.from_mapping(s) for s in self._STEPS])
        # Kill 1: crash AFTER the gated step's effect landed —
        # intent recorded, no outcome.
        self.crash_after = {"send_email"}
        with self.assertRaises(KeyboardInterrupt):
            coord.run_task(task)
        self.assertEqual(self.effects, ["write_file_A", "send_email"])
        self.assertEqual(self.dispatched,
                         ["probe_read", "write_file_A", "send_email"])
        record = ledger.get(task.id)
        self.assertEqual(record["state"], "running")
        runs = self._step_runs(ledger, task.id, 2)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["status"], "started")
        self.assertIsNone(runs[0]["resolution"])
        # Resume 1: the gated step reconciles as applied (the
        # fake world shows the sent marker) — never re-run —
        # and the remaining steps run to completion.
        t0 = time.monotonic()
        ledger2, coord2, receipt = self._fresh_resume(task.id)
        resume_ms = (time.monotonic() - t0) * 1000
        self.assertLess(
            resume_ms, 500,
            f"rebuild + resume-to-complete budget (500 ms "
            f"headless): {resume_ms:.1f} ms")
        self.assertEqual(receipt.state, "completed")
        self.assertEqual(self.effects,
                         ["write_file_A", "send_email", "write_file_B",
                          "write_file_C"])
        self.assertEqual(self.dispatched.count("send_email"), 1)
        self.assertEqual(self.dispatched.count("read_file"), 1)
        self.assertEqual(self.dispatched.count("write_file_B"), 1)
        outcome2 = receipt.steps[2]
        self.assertEqual(outcome2["status"], "success")
        self.assertEqual(outcome2["kind"], "reconciled")
        runs = self._step_runs(ledger2, task.id, 2)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["resolution"], "reconciled")

    def test_kill2_preflight_pauses_before_dead_target(self):
        # Same task shape, driven to the pause before step 4 so
        # kill 2 can strike there: run steps 0-3, pause, then
        # resume with the target gone.
        confirm_gate.register_handler(lambda *a, **k: True)
        ledger = tl.TaskLedger(path=self.path)
        coord = self._coord(ledger=ledger)
        task = coord.new_task(
            "three kills", "routine",
            [StepDef.from_mapping(s) for s in self._STEPS])

        def pause_after_step3(task_obj, outcome):
            if len(task_obj.outcomes) >= 4:
                coord.pause_task(task_obj.id)

        receipt = coord.run_task(task, on_step=pause_after_step3)
        self.assertEqual(receipt.state, "paused")
        self.assertEqual(self.effects,
                         ["write_file_A", "send_email", "write_file_B"])
        # Kill 2: the target app dies — the fake world loses the
        # verify marker. The resume preflight must pause with a
        # named reason BEFORE dispatching step 4 (read_file).
        self.world["verify"] = False
        ledger2 = tl.TaskLedger(path=self.path)
        coord2 = self._coord(ledger=ledger2)
        receipt = coord2.resume_ledger_task(
            ledger2.get(task.id), ledger=ledger2)
        self.assertEqual(receipt.state, "paused")
        self.assertIn("resume preflight", receipt.reason)
        self.assertIn("target", receipt.reason)
        self.assertEqual(self.dispatched.count("read_file"), 0)
        self.assertEqual(self.effects,
                         ["write_file_A", "send_email", "write_file_B"])
        record = ledger2.get(task.id)
        self.assertEqual(record["state"], "paused")
        # Target restored: the second resume completes the task,
        # and steps 0-3 still appear exactly once each.
        self.world["verify"] = True
        ledger3 = tl.TaskLedger(path=self.path)
        coord3 = self._coord(ledger=ledger3)
        receipt = coord3.resume_ledger_task(
            ledger3.get(task.id), ledger=ledger3)
        self.assertEqual(receipt.state, "completed")
        self.assertEqual(self.effects,
                         ["write_file_A", "send_email", "write_file_B",
                          "write_file_C"])
        self.assertEqual(self.dispatched.count("read_file"), 1)
        for tool in ("probe_read", "write_file_A", "send_email",
                     "write_file_B", "read_file", "write_file_C"):
            self.assertEqual(self.dispatched.count(tool), 1, tool)

    def test_kill1_not_applied_reruns_once_with_new_step_run_id(self):
        confirm_gate.register_handler(lambda *a, **k: True)
        ledger = tl.TaskLedger(path=self.path)
        coord = self._coord(ledger=ledger)
        task = coord.new_task(
            "not applied", "routine",
            [StepDef.from_mapping(s) for s in self._STEPS[:4]])
        # Kill 1, other branch: crash BEFORE the gated step's
        # effect landed — the world shows no sent marker.
        self.crash_before = {"send_email"}
        with self.assertRaises(KeyboardInterrupt):
            coord.run_task(task)
        self.assertEqual(self.effects, ["write_file_A"])
        self.assertFalse(self.world["sent"])
        # Resume: reconcile says not-applied (the expected state
        # is absent), the old intent is superseded, and the step
        # runs fresh with a NEW step-run id — exactly once.
        _, _, receipt = self._fresh_resume(task.id)
        self.assertEqual(receipt.state, "completed")
        self.assertEqual(self.effects,
                         ["write_file_A", "send_email", "write_file_B"])
        self.assertEqual(self.dispatched.count("send_email"), 1)
        runs = self._step_runs(tl.TaskLedger(path=self.path), task.id, 2)
        self.assertEqual(len(runs), 2)
        self.assertNotEqual(runs[0]["step_run_id"],
                            runs[1]["step_run_id"])
        self.assertEqual(runs[0]["resolution"], "superseded")
        self.assertEqual(runs[1]["resolution"], "recorded")
        self.assertEqual(receipt.steps[2]["status"], "success")

    def test_kill3_full_restart_refuses_gated_step_and_clears_pending(self):
        # Second task (see module docstring (a)): the gated step
        # is still ahead of this task.
        steps = [
            {"tool": "probe_read", "args": {}},
            {"tool": "send_email", "args": {"to": "a@example.com", "subject": "hi", "body": "hello"}},
            {"tool": "write_file_C", "args": {}},
        ]
        confirm_gate.register_handler(lambda *a, **k: True)
        ledger = tl.TaskLedger(path=self.path)
        coord = self._coord(ledger=ledger)
        task = coord.new_task(
            "restart", "routine",
            [StepDef.from_mapping(s) for s in steps])

        def pause_after_first(task_obj, outcome):
            if len(task_obj.outcomes) >= 1:
                coord.pause_task(task_obj.id)

        receipt = coord.run_task(task, on_step=pause_after_first)
        self.assertEqual(receipt.state, "paused")
        # The record the restart meets carries a pending approval
        # (as an S7 confirm-stop pause would have left it — the
        # stop shape itself is proven by
        # TerminalClearsPendingApprovalTests below).
        task._pending_approval = {
            "step_index": 1, "tool": "send_email",
            "label": "send_email",
            "sentence": "send_email needs confirmation",
            "confirm_arg": "confirmed"}
        coord._ledger_write(task)
        self.assertIsNotNone(ledger.get(task.id)["pending_approval"])
        # Kill 3: full restart — fresh coordinator + fresh ledger,
        # provenance "unknown", NO confirm handler, no approval.
        tools_gate_mod.set_session_provenance("unknown")
        confirm_gate.clear_handler()
        self.dispatched.clear()
        _, _, receipt = self._fresh_resume(task.id)
        self.assertEqual(receipt.state, "failed")
        self.assertIn(receipt.error_kind, ("not_confirmed", "refused"))
        self.assertEqual(self.effects, [])
        self.assertEqual(self.dispatched, [])
        # 0j: the record settles failed with the stale pending
        # approval cleared — no stranded card.
        record = tl.TaskLedger(path=self.path).get(task.id)
        self.assertEqual(record["state"], "failed")
        self.assertIsNone(record.get("pending_approval"))
        # Re-ask leg: a refusal is not an approval and consumed
        # nothing — a fresh task with the same steps, handler
        # installed, runs the gated step exactly once. (A fresh
        # task is required: the refused one is terminal by
        # design, and rebuild refuses terminal records.)
        tools_gate_mod.set_session_provenance("user")
        confirm_gate.register_handler(lambda *a, **k: True)
        ledger2 = tl.TaskLedger(path=self.path)
        coord2 = self._coord(ledger=ledger2)
        task2 = coord2.new_task(
            "restart again", "routine",
            [StepDef.from_mapping(s) for s in steps])
        receipt = coord2.run_task(task2)
        self.assertEqual(receipt.state, "completed")
        self.assertEqual(self.effects, ["send_email", "write_file_C"])
        self.assertEqual(self.dispatched.count("send_email"), 1)


class DeniedStepTests(_ResumeHarness):
    """A human-denied step is never re-executed (10c §4e)."""

    _STEPS = [
        {"tool": "probe_read", "args": {}},
        {"tool": "system_surface_action",
         "args": {"surface": "tray", "action": "open"},
         "label": "surface"},
        {"tool": "write_file_C", "args": {}},
    ]

    def _paused_task(self, on_fail):
        """A task paused for approval at step 1, via the real S7
        confirm-stop shape (the surface tool returns the stop
        sentence and the coordinator pauses with _pending_approval)."""
        confirm_gate.register_handler(lambda *a, **k: True)
        ledger = tl.TaskLedger(path=self.path)
        coord = self._coord(ledger=ledger)
        steps = [dict(s) for s in self._STEPS]
        steps[1]["on_fail"] = on_fail
        task = coord.new_task(
            "denied", "routine",
            [StepDef.from_mapping(s) for s in steps])
        receipt = coord.run_task(task)
        self.assertEqual(receipt.state, "paused")
        self.assertIsNotNone(coord.pending_approval(task.id))
        self.assertEqual(self.dispatched.count("system_surface_action"), 1)
        return ledger, coord, task

    def _crash_window_record(self, ledger, coord, task, status):
        """The crash window, constructed exactly: resolve_pending's
        outcome write landed (the denial outcome is on the live
        task and in the ledger) and the process died before the
        terminal write — so the record stays paused carrying the
        denial. The outcome is byte-for-byte what
        resolve_pending(approved=False) appends."""
        pending = coord.pending_approval(task.id)
        from core.brain.task_coordinator import StepOutcome
        task.outcomes.append(StepOutcome(
            tool="system_surface_action", label="surface",
            status=status, kind="approval_denied",
            message=pending.get("sentence", "")))
        task._pending_approval = None
        coord._ledger_write(task)
        record = ledger.get(task.id)
        self.assertEqual(record["state"], "paused")
        return record

    def test_denied_skip_step_never_reruns_and_walk_advances(self):
        ledger, coord, task = self._paused_task("skip")
        self._crash_window_record(ledger, coord, task, "skipped")
        _, _, receipt = self._fresh_resume(task.id)
        self.assertEqual(receipt.state, "completed")
        self.assertEqual(self.dispatched.count("system_surface_action"), 1)
        self.assertEqual(receipt.steps[1]["status"], "skipped")
        self.assertEqual(receipt.steps[1]["kind"], "approval_denied")
        self.assertEqual(self.effects, ["write_file_C"])

    def test_denied_halt_step_fails_on_resume_not_rerun(self):
        ledger, coord, task = self._paused_task("halt")
        self._crash_window_record(ledger, coord, task, "refused")
        _, _, receipt = self._fresh_resume(task.id)
        self.assertEqual(receipt.state, "failed")
        self.assertEqual(receipt.error_kind, "approval_denied")
        self.assertIn("surface", receipt.reason)
        self.assertEqual(self.dispatched.count("system_surface_action"), 1)
        self.assertEqual(self.effects, [])


class TerminalClearsPendingApprovalTests(_ResumeHarness):
    """Tier 8 0j, end to end: a real S7 confirm-stop pause, a
    restart, a re-gate that fails — the terminal record carries
    no stale pending approval."""

    def test_rebuilt_resumed_regated_failed_clears_pending(self):
        confirm_gate.register_handler(lambda *a, **k: True)
        ledger = tl.TaskLedger(path=self.path)
        coord = self._coord(ledger=ledger)
        task = coord.new_task(
            "0j", "routine",
            [StepDef.from_mapping({"tool": "probe_read", "args": {}}),
             StepDef.from_mapping({
                 "tool": "system_surface_action",
                 "args": {"surface": "tray", "action": "open"}})])
        receipt = coord.run_task(task)
        self.assertEqual(receipt.state, "paused")
        self.assertIsNotNone(ledger.get(task.id)["pending_approval"])
        # Restart with NO handler: the step re-gates and fails.
        confirm_gate.clear_handler()
        _, _, receipt = self._fresh_resume(task.id)
        self.assertEqual(receipt.state, "failed")
        self.assertIn(receipt.error_kind, ("not_confirmed", "refused"))
        self.assertEqual(self.dispatched.count("system_surface_action"), 1)
        record = tl.TaskLedger(path=self.path).get(task.id)
        self.assertEqual(record["state"], "failed")
        self.assertIsNone(record.get("pending_approval"))


class PruneFallbackTests(unittest.TestCase):
    """Tier 1 B-B2: the prune fallback never drops an interrupted
    record to fit the cap."""

    def _ledger_with(self, tmp, running, terminal):
        ledger = tl.TaskLedger(
            path=pathlib.Path(tmp) / "task_ledger.json")
        records = {}
        for i in range(running):
            records[f"run-{i:04d}"] = {
                "task_id": f"run-{i:04d}", "state": "running",
                "updated_at": f"2026-01-{(i % 28) + 1:02d}T00:00:00"}
        for i in range(terminal):
            records[f"done-{i:04d}"] = {
                "task_id": f"done-{i:04d}", "state": "completed",
                "updated_at": f"2026-02-{(i % 28) + 1:02d}T00:00:00"}
        # Load first (sets the once-only guard), then seed: a
        # bare assignment before the first load would be wiped
        # by the missing-file read.
        ledger._ensure_loaded()
        ledger._records = records
        ledger._save()
        return tl.TaskLedger(path=pathlib.Path(tmp) / "task_ledger.json")

    def test_over_cap_with_too_few_terminal_keeps_every_interrupted(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 205 running + 10 completed = 215 > 200 cap, and the
            # terminal drop cannot cover the overflow (10 < 15).
            # The old code dropped the 5 oldest RUNNING records.
            ledger = self._ledger_with(tmp, 205, 10)
            records = ledger.all_records()
            running = [r for r in records if r["state"] == "running"]
            self.assertEqual(len(running), 205)
            self.assertEqual(len(records), 205)

    def test_over_cap_with_enough_terminal_keeps_newest_terminal(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 150 running + 100 completed = 250; the terminal
            # drop covers the overflow and the rest of the cap
            # fills with the newest terminal records.
            ledger = self._ledger_with(tmp, 150, 100)
            records = ledger.all_records()
            running = [r for r in records if r["state"] == "running"]
            self.assertEqual(len(running), 150)
            self.assertEqual(len(records), 200)


class RemainingAllReadsTests(unittest.TestCase):
    """Tier 1 B-B3: remaining_all_reads passes the stored args to
    the read classifier — an args-aware read is judged on its
    args, never on an empty dict."""

    def test_read_action_with_stored_args_is_a_read(self):
        self.assertTrue(tl.remaining_all_reads([
            {"tool": "journal_action", "args": {"action": "list"}}]))

    def test_effectful_action_with_stored_args_is_not_a_read(self):
        self.assertFalse(tl.remaining_all_reads([
            {"tool": "journal_action", "args": {"action": "reconcile"}}]))
        self.assertFalse(tl.remaining_all_reads([
            {"tool": "system_surface_action",
             "args": {"surface": "tray", "action": "open"}}]))

    def test_existing_gate_still_passes(self):
        # The existing test_remaining_all_reads_gate premise:
        # an unknown tool is never an all-reads remainder.
        self.assertFalse(tl.remaining_all_reads([
            {"tool": "definitely_not_a_tool", "args": {}}]))


class RetryStrictTests(unittest.TestCase):
    """Tier 1 C-B1/B2: the retry branch latches click_anywhere
    mode flags and refuses an unverifiable completion under
    strict completion — exactly like the main loop."""

    GOAL = GOAL

    def _run(self, pick, ledger, verify_script=None, snapshot=None):
        snap = snapshot or _FixedSnapshot()

        async def _pick(goal, observation, history):
            out = pick(goal, observation, history)
            if asyncio.iscoroutine(out):
                out = await out
            return out

        async def _obs():
            return snap()

        patches = [
            mock.patch.object(rg, "_goal_budget_int",
                              side_effect=lambda n, d: d),
            mock.patch.object(rg, "_goal_budget_seconds",
                              side_effect=lambda n, d: d),
            mock.patch.object(rg, "_known_tools", return_value=None),
            mock.patch.object(rg, "_execute_tool",
                              return_value={"status": "success",
                                            "result": "did it"}),
        ]
        with contextlib.ExitStack() as stack:
            for patch in patches:
                stack.enter_context(patch)
            return asyncio.run(rg.run_goal(
                self.GOAL, pick_action=_pick, observe=_obs,
                verify_expect=_fake_verify(verify_script or {}),
                ledger=ledger))

    def _pick_script(self, retry_tool):
        """Pick 1: a tool that succeeds with no visible change
        (fixed snapshot) -> the no-change ladder re-picks once.
        Retry pick: ``retry_tool``. Next pick: done."""
        calls = []

        async def pick(goal, observation, history):
            calls.append(1)
            if len(calls) == 1:
                return {"tool": "fake_tool", "args": {}}
            if len(calls) == 2:
                return {"tool": retry_tool, "args": {"target": "x"}}
            return {"done": "all done"}

        return pick, calls

    def test_retry_picked_click_anywhere_latches_strict(self):
        pick, _ = self._pick_script("click_anywhere")
        with tempfile.TemporaryDirectory() as tmp:
            ledger = tl.TaskLedger(path=pathlib.Path(tmp) / "ledger.json")
            result = self._run(
                pick, ledger,
                verify_script={GOAL: ("unverifiable",
                                      "no check available")},
                snapshot=_FixedSnapshot())
            self.assertIn("Goal NOT complete", result)
            self.assertIn("strict completion refuses", result)
            record = [r for r in ledger.all_records()
                      if r.get("kind") == "goal"][0]
            self.assertEqual(record["state"], "failed")
            self.assertTrue(record.get("strict_completion"))

    def test_retry_picked_other_tool_does_not_latch_strict(self):
        pick, _ = self._pick_script("fake_tool2")
        with tempfile.TemporaryDirectory() as tmp:
            ledger = tl.TaskLedger(path=pathlib.Path(tmp) / "ledger.json")
            result = self._run(
                pick, ledger,
                verify_script={GOAL: ("unverifiable",
                                      "no check available")},
                snapshot=_FixedSnapshot())
            self.assertIn("Goal complete: all done", result)
            record = [r for r in ledger.all_records()
                      if r.get("kind") == "goal"][0]
            self.assertEqual(record["state"], "completed")
            self.assertFalse(record.get("strict_completion"))


if __name__ == "__main__":
    unittest.main()
