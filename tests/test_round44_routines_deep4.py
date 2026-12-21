import datetime
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from core.anticipation_routines import (
    Routine, RoutineRunner, RoutineStore, trigger_matches_text)
from core.brain import planner, planner_routines as pr
from core.brain import routine_scheduler as rs
import core.w6_wiring as w6
import core.w7_wiring as w7
import core.w10_wiring as w10
import core.senses_log as senses_log

OK = {"status": "success", "result": "done"}
NOW = datetime.datetime(2026, 12, 20, 10, 50)


class FakeRegistry:
    def __init__(self, results):
        self.results = results
        self.calls = []

    def get_declarations(self):
        return [{"name": name} for name in self.results]

    def execute(self, tool, args, **kwargs):
        self.calls.append(tool)
        result = self.results[tool]
        return result(args) if callable(result) else dict(result)


class Token:
    def __init__(self, cancelled=False, by=None):
        self.cancelled = cancelled
        self.cancelled_by = by


class RoutineCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.routines_path = Path(self._tmp.name) / "routines.json"
        self.state_path = Path(self._tmp.name) / "routine_state.json"

    def run_legacy(self, records, results, token=None, verify=None):
        self.routines_path.write_text(json.dumps(records),
                                      encoding="utf-8")
        fake = FakeRegistry(results)
        with mock.patch.object(planner, "_ROUTINES_PATH",
                               self.routines_path), \
                mock.patch.object(pr, "_ROUTINES_PATH",
                                  self.routines_path), \
                mock.patch("core.funnel.tools_registry.tools", fake):
            out = pr.run_routine("r", verify_expect=verify,
                                 cancel_token=token)
        return out, fake

    def tick(self, routines, now=NOW, state=None, started=None,
             on_fire=None):
        self.state_path.write_text(json.dumps(state or {}),
                                   encoding="utf-8")
        fired = []
        scheduler = rs.RoutineScheduler(
            on_fire=on_fire or fired.append, now_fn=lambda: now)
        if started is not None:
            scheduler.started_at = started
        with mock.patch.object(rs, "_STATE_PATH", self.state_path), \
                mock.patch.object(rs.planner, "get_routines",
                                  return_value=routines), \
                mock.patch.object(w7, "daily_tick"), \
                mock.patch.object(w6, "w6_tick"), \
                mock.patch.object(w10, "collect_portability_settings",
                                  return_value={}), \
                mock.patch.object(w10, "backup_tick"), \
                mock.patch.object(senses_log, "maybe_compact_timeline"):
            names = scheduler.tick()
        return names, fired


def interval_routine(**extra):
    routine = {"name": "r",
               "schedule": {"kind": "interval", "minutes": 45},
               "actions": [{"tool": "a", "args": {}}]}
    routine.update(extra)
    return routine


class CancelPastStopTests(RoutineCase):
    def test_stop_during_verify_never_retries(self):
        token = Token()

        def verify(*_args):
            token.cancelled = True
            token.cancelled_by = "stop"
            return ("not-met", "nope")

        out, fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "a", "args": {}, "expect": "thing"},
                {"tool": "b", "args": {}}]}],
            {"a": OK, "b": OK}, token=token, verify=verify)
        self.assertEqual(fake.calls, ["a"])
        self.assertIsInstance(out, dict)
        self.assertEqual(out["status"], "cancelled")

    def test_stop_during_when_probe_blocks_action(self):
        token = Token()

        def probe(_args):
            token.cancelled = True
            token.cancelled_by = "stop"
            return dict(OK)

        out, fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "a", "args": {},
                 "when": {"tool": "probe", "args": {}}}]}],
            {"probe": probe, "a": OK}, token=token)
        self.assertEqual(fake.calls, ["probe"])
        self.assertEqual(out["status"], "cancelled")

    def test_cancel_token_shapes(self):
        out, fake = self.run_legacy(
            [{"name": "r", "actions": [{"tool": "a", "args": {}}]}],
            {"a": OK}, token=Token(True, " Stop "))
        self.assertEqual(fake.calls, [])
        self.assertEqual(out["status"], "cancelled")
        out, fake = self.run_legacy(
            [{"name": "r", "actions": [{"tool": "a", "args": {}}]}],
            {"a": OK}, token=Token("false", "stop"))
        self.assertEqual(fake.calls, ["a"])
        out, fake = self.run_legacy(
            [{"name": "r", "actions": [{"tool": "a", "args": {}}]}],
            {"a": OK}, token=Token(True, "deadline"))
        self.assertEqual(fake.calls, ["a"])


class IntervalAnchorTests(RoutineCase):
    def test_interval_created_after_start_waits_full_interval(self):
        names, fired = self.tick(
            [interval_routine(created_at="2026-12-20T10:50:00")],
            started=datetime.datetime(2026, 12, 20, 10, 0))
        self.assertEqual(names, [])
        self.assertEqual(fired, [])

    def test_interval_created_before_start_anchors_at_start(self):
        names, _fired = self.tick(
            [interval_routine(created_at="2026-12-20T09:00:00")],
            started=datetime.datetime(2026, 12, 20, 10, 0))
        self.assertEqual(names, ["r"])

    def test_resave_preserves_created_at(self):
        with mock.patch.object(planner, "_ROUTINES_PATH",
                               self.routines_path), \
                mock.patch.object(pr, "_ROUTINES_PATH",
                                  self.routines_path):
            pr.save_routine("r", [{"tool": "a", "args": {}}],
                            schedule="interval 45m")
            first = json.loads(self.routines_path.read_text(
                encoding="utf-8"))[0]["created_at"]
            pr.save_routine("r", [{"tool": "b", "args": {}}])
            second = json.loads(self.routines_path.read_text(
                encoding="utf-8"))[0]["created_at"]
        self.assertEqual(first, second)


class ScheduleShapeTests(unittest.TestCase):
    def test_stored_schedule_shapes_never_claim_a_run(self):
        for sched in ({"kind": "interval", "minutes": 10 ** 12},
                      {"kind": "interval", "minutes": 525601},
                      {"kind": "daily", "time": "+7:+5"},
                      {"kind": "daily", "time": "7:5"},
                      {"kind": "daily", "time": "24:00"},
                      {"kind": "daily", "time": 730}):
            routine = {"name": "r", "schedule": sched,
                       "actions": [{"tool": "a", "args": {}}]}
            self.assertFalse(pr._schedule_readable(sched), sched)
            self.assertIsNone(pr.next_run(routine, NOW), sched)
            self.assertIn("unreadable", pr._schedule_suffix(routine))

    def test_daily_suffix_normalises_time(self):
        routine = {"schedule": {"kind": "daily", "time": "7:05"}}
        self.assertIn("07:05", pr._schedule_suffix(routine))
        self.assertEqual(pr._schedule_text(routine["schedule"]),
                         "daily 07:05")

    def test_parse_schedule_shapes_refuse_plainly(self):
        for text in (123, ["daily 07:30"], {"kind": "daily"}, True,
                     "interval " + "9" * 5000 + "m",
                     "interval ٤٥m"):
            with self.assertRaises(ValueError) as caught:
                pr.parse_schedule(text)
            self.assertNotIn("Exceeds the limit", str(caught.exception))


class SchedulerShapeTests(RoutineCase):
    def test_constructor_shapes(self):
        with self.assertRaises(ValueError):
            rs.RoutineScheduler(on_fire="nope")
        with self.assertRaises(ValueError):
            rs.RoutineScheduler(on_fire=lambda r: None, now_fn="nope")
        for bad in (0, -5, float("nan"), float("inf"), "20", None, True):
            scheduler = rs.RoutineScheduler(
                on_fire=lambda r: None, interval_seconds=bad)
            self.assertGreaterEqual(scheduler._interval, 1)
            self.assertLessEqual(scheduler._interval, 3600)
        scheduler = rs.RoutineScheduler(
            on_fire=lambda r: None, now_fn=lambda: "soon")
        self.assertIsInstance(scheduler.started_at, datetime.datetime)
        self.assertEqual(scheduler.tick(), [])

    def test_tick_survives_unreadable_routines(self):
        self.state_path.write_text("{}", encoding="utf-8")
        scheduler = rs.RoutineScheduler(
            on_fire=lambda r: None, now_fn=lambda: NOW)
        with mock.patch.object(rs, "_STATE_PATH", self.state_path), \
                mock.patch.object(rs.planner, "get_routines",
                                  side_effect=RuntimeError("boom")), \
                mock.patch.object(w7, "daily_tick") as daily, \
                mock.patch.object(w6, "w6_tick"), \
                mock.patch.object(w10, "collect_portability_settings",
                                  return_value={}), \
                mock.patch.object(w10, "backup_tick"), \
                mock.patch.object(senses_log, "maybe_compact_timeline"):
            self.assertEqual(scheduler.tick(), [])
        daily.assert_called_once()

    def test_tick_skips_non_dict_and_non_text_names(self):
        names, fired = self.tick([
            "junk", None,
            {"name": 123, "schedule": {"kind": "daily", "time": "07:30"},
             "actions": []},
            {"name": ["r"], "schedule": {"kind": "daily",
                                         "time": "07:30"},
             "actions": []}])
        self.assertEqual(names, [])
        self.assertEqual(fired, [])

    def test_failed_callback_not_reported_fired(self):
        def boom(_routine):
            raise RuntimeError("emit failed")

        routine = {"name": "r",
                   "schedule": {"kind": "daily", "time": "07:30"},
                   "actions": [{"tool": "a", "args": {}}]}
        names, _fired = self.tick([routine], on_fire=boom)
        self.assertEqual(names, [])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertIn("r", state)

    def test_stop_then_start_never_two_loops(self):
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def slow_tick():
            calls.append(1)
            entered.set()
            release.wait(timeout=5)
            return []

        scheduler = rs.RoutineScheduler(
            on_fire=lambda r: None, interval_seconds=60)
        scheduler.tick = slow_tick
        scheduler.start()
        self.assertTrue(entered.wait(timeout=5))
        first_thread = scheduler._thread
        self.assertFalse(scheduler.stop())
        scheduler.start()
        self.assertIs(scheduler._thread, first_thread)
        self.assertFalse(scheduler._stop_event.is_set())
        release.set()
        self.assertTrue(scheduler.stop())
        self.assertIsNone(scheduler._thread)


class AnticipationTriggerTests(unittest.TestCase):
    def test_trigger_boundaries_and_negation(self):
        routine = Routine(name="Morning", trigger="start morning",
                          actions=["a"])
        self.assertTrue(trigger_matches_text(
            routine, "please start morning now"))
        self.assertFalse(trigger_matches_text(
            routine, "don't start morning routine"))
        self.assertFalse(trigger_matches_text(
            routine, "never start morning"))
        self.assertFalse(trigger_matches_text(
            routine, "restart morningx"))
        stop = Routine(name="s", trigger="stop", actions=["a"])
        self.assertFalse(trigger_matches_text(stop, "open stopwatch"))
        self.assertTrue(trigger_matches_text(stop, "stop"))
        self.assertFalse(trigger_matches_text(routine, None))
        self.assertFalse(trigger_matches_text(routine, 123))

    def test_executor_outcome_shapes(self):
        routine = Routine(name="r", trigger="go", actions=["a", "b"])
        for outcome in ("false", 0, None, "", [], {"ok": False}, 1):
            result = RoutineRunner(
                executor=lambda s, n, o=outcome: o).run(routine)
            self.assertEqual(result.status, "failed", outcome)
            self.assertEqual(result.executed_steps, [])
        result = RoutineRunner(executor=lambda s, n: True).run(routine)
        self.assertEqual(result.status, "completed")

    def test_store_casefold_and_atomic_update(self):
        store = RoutineStore()
        store.create(Routine(name="Morning", trigger="go",
                             actions=["a"]))
        with self.assertRaises(ValueError):
            store.create(Routine(name="morning", trigger="x",
                                 actions=["b"]))
        self.assertIsNotNone(store.get(" MORNING "))
        with self.assertRaises(ValueError):
            store.update("Morning", trigger="new", actions=[])
        self.assertEqual(store.get("Morning").trigger, "go")
        with self.assertRaises(ValueError):
            store.update("Morning", trigger="x" * 5000)
        self.assertEqual(store.get("Morning").trigger, "go")
        self.assertTrue(store.delete("morning"))
        self.assertIsNone(store.get("Morning"))

    def test_routine_field_shapes(self):
        for kwargs in ({"name": 123, "trigger": "go", "actions": ["a"]},
                       {"name": "r", "trigger": ["go"], "actions": ["a"]},
                       {"name": "r", "trigger": "go", "actions": [123]},
                       {"name": "r", "trigger": "go", "actions": [None]}):
            with self.assertRaises(ValueError):
                Routine(**kwargs)


if __name__ == "__main__":
    unittest.main()
