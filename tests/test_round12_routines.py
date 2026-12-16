import datetime
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from core import scheduled_agents as sa
from core.brain import planner, planner_routines as pr, routine_scheduler as rs
import core.w6_wiring as w6
import core.w7_wiring as w7
import core.w10_wiring as w10
import core.senses_log as senses_log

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


class RoutineCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.routines_path = Path(self._tmp.name) / "routines.json"
        self.state_path = Path(self._tmp.name) / "routine_state.json"

    def save(self, records):
        self.routines_path.write_text(json.dumps(records),
                                      encoding="utf-8")

    def run_legacy(self, records, results, name="r"):
        self.save(records)
        fake = FakeRegistry(results)
        with mock.patch.object(planner, "_ROUTINES_PATH",
                               self.routines_path), \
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

    def tick(self, routine, now, state):
        self.state_path.write_text(json.dumps(state), encoding="utf-8")
        fired = []
        scheduler = rs.RoutineScheduler(
            on_fire=fired.append, now_fn=lambda: now)
        with mock.patch.object(rs, "_STATE_PATH", self.state_path), \
                mock.patch.object(rs.planner, "get_routines",
                                  return_value=[routine]), \
                mock.patch.object(w7, "daily_tick"), \
                mock.patch.object(w6, "w6_tick"), \
                mock.patch.object(
                    w10, "collect_portability_settings",
                    return_value={}), \
                mock.patch.object(w10, "backup_tick"), \
                mock.patch.object(senses_log, "maybe_compact_timeline"):
            names = scheduler.tick()
        return names, fired


class LegacyTallyTests(RoutineCase):
    def test_goto_forward_never_claims_all_completed(self):
        out, fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "a", "args": {}, "on_fail": {"goto": 3}},
                {"tool": "b", "args": {}},
                {"tool": "c", "args": {}}]}],
            {"a": FAIL, "b": OK, "c": OK})
        self.assertEqual([c[0] for c in fake.calls], ["a", "c"])
        self.assertNotIn("all 3 action(s) completed", out)
        self.assertIn("1 of 3 action(s) completed", out)
        self.assertIn("1 did not run", out)

    def test_clean_run_keeps_all_completed_line(self):
        out, _fake = self.run_legacy(
            [{"name": "r", "actions": [{"tool": "a", "args": {}}]}],
            {"a": OK})
        self.assertIn("all 1 action(s) completed", out)

    def test_nested_scheduled_agents_run_halts(self):
        out, fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "scheduled_agents",
                 "args": {"action": "run_routine", "name": "r"}}]}],
            {"scheduled_agents": OK})
        self.assertEqual(fake.calls, [])
        self.assertIn("routines cannot run other routines", out)


class ClaimLoopTests(RoutineCase):
    def test_same_thread_same_name_reentry_refused(self):
        claim = pr.claim_routine_run("loop")
        self.assertEqual(claim, "loop")
        try:
            self.assertIs(pr.claim_routine_run("Loop"), False)
            self.assertIn("already running",
                          pr.routine_claim_refusal_text("loop"))
        finally:
            pr.release_routine_run(claim)

    def test_internal_reenter_still_allowed(self):
        claim = pr.claim_routine_run("loop")
        try:
            again = pr.claim_routine_run("loop", reenter=True)
            self.assertEqual(again, "loop")
            pr.release_routine_run(again)
        finally:
            pr.release_routine_run(claim)

    def test_chain_depth_capped(self):
        claims = []
        try:
            for i in range(pr.MAX_ROUTINE_CHAIN_DEPTH):
                claim = pr.claim_routine_run("chain%d" % i)
                self.assertNotEqual(claim, False)
                claims.append(claim)
            self.assertIs(pr.claim_routine_run("chain-deep"), False)
            self.assertIn("chained",
                          pr.routine_claim_refusal_text("chain-deep"))
        finally:
            for claim in reversed(claims):
                pr.release_routine_run(claim)

    def test_other_thread_same_name_refused(self):
        claim = pr.claim_routine_run("busy")
        results = []
        worker = threading.Thread(
            target=lambda: results.append(pr.claim_routine_run("busy")))
        try:
            worker.start()
            worker.join(timeout=5)
        finally:
            pr.release_routine_run(claim)
        self.assertEqual(results, [False])


class StepsJobConditionalTests(RoutineCase):
    def test_when_false_skips_step(self):
        steps = [{"tool": "a", "args": {},
                  "when": {"tool": "probe", "args": {},
                           "expect_contains": "yes"}},
                 {"tool": "b", "args": {}}]
        result, fake = self.run_steps(
            steps, {"a": OK, "b": OK,
                    "probe": {"status": "success", "result": "no"}})
        self.assertTrue(result["ok"])
        self.assertEqual([c[0] for c in fake.calls], ["probe", "b"])
        self.assertEqual(result["outcomes"][0]["outcome"], "skipped")
        self.assertEqual(result["outcomes"][1]["outcome"], "done")

    def test_when_probe_outside_manifest_skips_fail_closed(self):
        steps = [{"tool": "a", "args": {},
                  "when": {"tool": "probe", "args": {}}}]
        result, fake = self.run_steps(
            steps, {"a": OK, "probe": OK}, allowed=["a"])
        self.assertEqual(fake.calls, [])
        self.assertEqual(result["outcomes"][0]["outcome"], "skipped")
        self.assertIn("outside the manifest",
                      result["outcomes"][0]["reason"])

    def test_on_fail_skip_continues(self):
        steps = [{"tool": "a", "args": {}, "on_fail": "skip"},
                 {"tool": "b", "args": {}}]
        result, fake = self.run_steps(steps, {"a": FAIL, "b": OK})
        self.assertTrue(result["ok"])
        self.assertEqual([c[0] for c in fake.calls], ["a", "b"])
        self.assertEqual(result["outcomes"][0]["outcome"], "skipped")

    def test_on_fail_goto_forward_reports_not_run(self):
        steps = [{"tool": "a", "args": {}, "on_fail": {"goto": 3}},
                 {"tool": "b", "args": {}},
                 {"tool": "c", "args": {}}]
        result, fake = self.run_steps(
            steps, {"a": FAIL, "b": OK, "c": OK})
        self.assertTrue(result["ok"])
        self.assertEqual([c[0] for c in fake.calls], ["a", "c"])
        self.assertEqual(result["outcomes"][1]["outcome"], "not_run")
        report = sa._routine_report("r", steps, result, 10, None)
        self.assertNotIn("all done", report["summary"])
        self.assertIn("1 done", report["summary"])
        self.assertIn("1 did not run", report["summary"])

    def test_goto_loop_bounded(self):
        steps = [{"tool": "a", "args": {}, "on_fail": {"goto": 1}}]
        result, fake = self.run_steps(steps, {"a": FAIL})
        self.assertFalse(result["ok"])
        self.assertIn("jump limit", result["reason"])
        self.assertLess(len(fake.calls), 30)

    def test_check_failure_halts(self):
        steps = [{"tool": "a", "args": {},
                  "check": {"contains": "expected"}},
                 {"tool": "b", "args": {}}]
        result, fake = self.run_steps(steps, {"a": OK, "b": OK})
        self.assertFalse(result["ok"])
        self.assertEqual([c[0] for c in fake.calls], ["a"])
        self.assertEqual(result["outcomes"][0]["outcome"], "failed")
        self.assertEqual(result["outcomes"][1]["outcome"], "not_run")

    def test_refusal_text_counts_refused_not_done(self):
        steps = [{"tool": "a", "args": {}}]
        result, _fake = self.run_steps(
            steps, {"a": {"status": "success",
                          "result": "Refused: needs confirmation"}})
        self.assertFalse(result["ok"])
        self.assertEqual(result["outcomes"][0]["outcome"], "refused")

    def test_nested_dispatch_refused_before_execution(self):
        for step in ({"tool": "run_routine", "args": {"name": "r"}},
                     {"tool": "scheduled_agents",
                      "args": {"action": "run_routine", "name": "r"}}):
            result, fake = self.run_steps(
                [step], {step["tool"]: OK})
            self.assertFalse(result["ok"])
            self.assertEqual(fake.calls, [])
            self.assertEqual(result["outcomes"][0]["outcome"],
                             "refused")


class ScheduledActionTests(RoutineCase):
    def run_action(self, records, name, results):
        self.save(records)
        fake = FakeRegistry(results)
        with mock.patch.object(planner, "_ROUTINES_PATH",
                               self.routines_path), \
                mock.patch.object(sa, "_record_run"), \
                mock.patch.object(sa, "store_manifest",
                                  return_value=(True, None)), \
                mock.patch.object(sa, "delete_manifest",
                                  return_value=(True, None)), \
                mock.patch.object(
                    sa, "get_manifest",
                    return_value=({"allowed_tools": list(results),
                                   "side_effects": ["run_tool"]},
                                  None)), \
                mock.patch.object(sa, "validate_manifest",
                                  return_value=(True, None)):
            return sa._run_routine_action(name, registry=fake), fake

    def test_case_insensitive_routine_lookup(self):
        report, fake = self.run_action(
            [{"name": "Morning",
              "actions": [{"tool": "a", "args": {}}]}],
            "morning", {"a": OK})
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["routine"], "Morning")
        self.assertEqual([c[0] for c in fake.calls], ["a"])

    def test_preview_shows_conditionals(self):
        text = sa.render_routine_steps_for_confirmation([
            {"tool": "a", "args": {},
             "when": {"tool": "probe", "expect_contains": "yes"},
             "on_fail": {"goto": 3}},
            {"tool": "b", "args": {}, "check": {"contains": "x"},
             "expect": "the thing is done"}])
        self.assertIn("only when probe succeeds", text)
        self.assertIn("jump to step 3", text)
        self.assertIn("result must match", text)
        self.assertIn("expected: the thing is done", text)


class SchedulerStateTests(RoutineCase):
    def test_case_only_rename_does_not_refire(self):
        routine = {"name": "morning",
                   "schedule": {"kind": "daily", "time": "07:30"}}
        names, fired = self.tick(
            routine, datetime.datetime(2026, 12, 16, 8, 0),
            {"Morning": "2026-12-16T07:30:00"})
        self.assertEqual(names, [])
        self.assertEqual(fired, [])

    def test_missed_daily_fires_once_with_lateness(self):
        routine = {"name": "morning",
                   "schedule": {"kind": "daily", "time": "07:30"}}
        names, fired = self.tick(
            routine, datetime.datetime(2026, 12, 16, 8, 0),
            {"morning": "2026-12-13T07:30:00"})
        self.assertEqual(names, ["morning"])
        self.assertEqual(fired[0]["_late_seconds"], 1800)
        self.assertEqual(fired[0]["_due_at"], "2026-12-16T07:30:00")

    def test_delete_clears_firing_state(self):
        self.save([{"name": "morning",
                    "actions": [{"tool": "a", "args": {}}],
                    "schedule": {"kind": "daily", "time": "07:30"}}])
        self.state_path.write_text(
            json.dumps({"Morning": "2026-12-16T07:30:00"}),
            encoding="utf-8")
        with mock.patch.object(planner, "_ROUTINES_PATH",
                               self.routines_path), \
                mock.patch.object(rs, "_STATE_PATH", self.state_path):
            out = pr.delete_routine("morning")
        self.assertIn("deleted", out)
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state, {})

    def test_edit_while_running_keeps_snapshot(self):
        records = [{"name": "r",
                    "actions": [{"tool": "a", "args": {}},
                                {"tool": "b", "args": {}}]}]

        def edit_then_ok(_args):
            self.save([{"name": "r",
                        "actions": [{"tool": "c", "args": {}}]}])
            return dict(OK)

        out, fake = self.run_legacy(
            records, {"a": edit_then_ok, "b": OK, "c": OK})
        self.assertEqual([c[0] for c in fake.calls], ["a", "b"])
        self.assertIn("all 2 action(s) completed", out)


if __name__ == "__main__":
    unittest.main()
