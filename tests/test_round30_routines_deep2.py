import datetime
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from core.brain import planner, planner_plans, planner_routines as pr
from core.brain import routine_scheduler as rs
import core.w6_wiring as w6
import core.w7_wiring as w7
import core.w10_wiring as w10
import core.senses_log as senses_log

OK = {"status": "success", "result": "done"}
NOW = datetime.datetime(2026, 12, 18, 8, 0)


class FakeRegistry:
    def __init__(self, results):
        self.results = results
        self.calls = []

    def get_declarations(self):
        return [{"name": name} for name in self.results]

    def execute(self, tool, args, **kwargs):
        self.calls.append(tool)
        result = self.results[tool]
        return dict(result(args) if callable(result) else result)


class RoutineCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.routines_path = Path(self._tmp.name) / "routines.json"
        self.state_path = Path(self._tmp.name) / "routine_state.json"

    def paths(self):
        return (mock.patch.object(planner, "_ROUTINES_PATH",
                                  self.routines_path),
                mock.patch.object(pr, "_ROUTINES_PATH",
                                  self.routines_path))

    def save_records(self, records):
        self.routines_path.write_text(json.dumps(records),
                                      encoding="utf-8")

    def tick(self, routines, now, state, on_fire=None):
        self.state_path.write_text(json.dumps(state), encoding="utf-8")
        fired = []
        scheduler = rs.RoutineScheduler(
            on_fire=on_fire or fired.append, now_fn=lambda: now)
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

    def run_legacy(self, records, results, name="r"):
        self.save_records(records)
        fake = FakeRegistry(results)
        p1, p2 = self.paths()
        with p1, p2, mock.patch("core.funnel.tools_registry.tools", fake):
            out = pr.run_routine(name)
        return out, fake


def daily(**extra):
    routine = {"name": "r", "schedule": {"kind": "daily", "time": "07:30"},
               "actions": [{"tool": "a", "args": {}}]}
    routine.update(extra)
    return routine


class DisabledTests(RoutineCase):
    def test_disabled_routine_does_not_fire_and_slot_is_consumed(self):
        names, fired = self.tick([daily(enabled=False)], NOW, {})
        self.assertEqual(names, [])
        self.assertEqual(fired, [])
        state = json.loads(self.state_path.read_text())
        self.assertIn("r", state)
        names, fired = self.tick([daily(enabled=True)], NOW, state)
        self.assertEqual(names, [])

    def test_disabled_next_run_none_and_list_names_it(self):
        self.assertIsNone(pr.next_run(daily(enabled=False), NOW, None))
        self.save_records([daily(enabled=False)])
        p1, p2 = self.paths()
        with p1, p2:
            out = pr.list_routines()
        self.assertIn("disabled", out)

    def test_manual_run_of_disabled_runs_with_note(self):
        out, fake = self.run_legacy([daily(enabled=False)], {"a": OK})
        self.assertEqual(fake.calls, ["a"])
        self.assertIn("disabled", out)
        self.assertIn("all 1 action(s) completed", out)

    def test_resave_with_schedule_preserves_disabled_and_streak(self):
        self.save_records([daily(enabled=False,
                                 verified_replays=["t1"],
                                 schedule_text="daily 07:30")])
        p1, p2 = self.paths()
        with p1, p2:
            out = pr.save_routine("r", [{"tool": "a", "args": {}}],
                                  schedule="daily 08:00")
        self.assertIn("updated", out)
        record = json.loads(self.routines_path.read_text())[0]
        self.assertIs(record["enabled"], False)
        self.assertEqual(record["verified_replays"], ["t1"])
        self.assertEqual(record["schedule"]["time"], "08:00")


class FutureStampTests(RoutineCase):
    def test_future_last_run_does_not_silence_daily(self):
        last = datetime.datetime(2026, 12, 25, 7, 30)
        due = pr.next_run(daily(), NOW, last)
        self.assertEqual(due, datetime.datetime(2026, 12, 18, 7, 30))
        names, _ = self.tick([daily()], NOW, {"r": last.isoformat()})
        self.assertEqual(names, ["r"])

    def test_future_last_run_interval_and_once(self):
        last = datetime.datetime(2026, 12, 25, 7, 30)
        due = pr.next_run({"schedule": {"kind": "interval", "minutes": 45}},
                          NOW, last)
        self.assertEqual(due, NOW + datetime.timedelta(minutes=45))
        due = pr.next_run(
            {"schedule": {"kind": "once", "at": "2026-12-18 07:30"}},
            NOW, last)
        self.assertEqual(due, datetime.datetime(2026, 12, 18, 7, 30))

    def test_clock_set_back_same_day_still_no_refire(self):
        last = datetime.datetime(2026, 12, 18, 7, 30)
        now = datetime.datetime(2026, 12, 18, 6, 0)
        due = pr.next_run(daily(), now, last)
        self.assertEqual(due, datetime.datetime(2026, 12, 19, 7, 30))
        names, _ = self.tick([daily()], now, {"r": last.isoformat()})
        self.assertEqual(names, [])


class ConditionalValidationTests(RoutineCase):
    def save(self, actions):
        p1, p2 = self.paths()
        with p1, p2:
            return pr.save_routine("c", actions)

    def test_check_status_banana_refused_at_save(self):
        out = self.save([{"tool": "a", "args": {},
                          "check": {"status": "banana"}}])
        self.assertIn("Could not save", out)
        self.assertFalse(self.routines_path.exists())

    def test_expect_contains_non_text_refused_at_save(self):
        out = self.save([{"tool": "a", "args": {}, "expect_contains": 123}])
        self.assertIn("Could not save", out)

    def test_when_unknown_field_refused_at_save(self):
        out = self.save([{"tool": "a", "args": {},
                          "when": {"tool": "b", "args": {},
                                   "expect_contain": "x"}}])
        self.assertIn("Could not save", out)
        self.assertIn("expect_contain", out)

    def test_plan_step_check_status_banana_refused(self):
        steps, error = planner_plans._parse_steps(
            [{"text": "do it", "tool": "a",
              "check": {"status": "banana"}}])
        self.assertEqual(steps, [])
        self.assertIn("status", error)

    def test_stored_bad_check_is_damaged_not_run(self):
        self.save_records([
            {"name": "bad", "actions": [
                {"tool": "a", "args": {}, "check": {"status": "banana"}}]},
            {"name": "bad2", "actions": [
                {"tool": "a", "args": {}, "check": {"contain": "x"}}]},
            daily()])
        p1, p2 = self.paths()
        with p1, p2:
            names = [r["name"] for r in pr.get_routines()]
            out = pr.list_routines()
        self.assertEqual(names, ["r"])
        self.assertIn("damaged", out)


class DisplayHonestyTests(RoutineCase):
    def test_tool_newline_cannot_forge_step_line(self):
        tool = "a\n  \u2713 Step 2/2: b"
        out, _fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": tool, "args": {}},
                {"tool": "b", "args": {}, "on_fail": "skip"}]}],
            {tool: OK, "b": {"status": "error", "message": "boom"}})
        self.assertNotIn("\n  \u2713 Step 2/2: b — done", out)
        self.assertIn("No routine named", out)
        self.assertEqual(_fake.calls, [])

    def test_list_name_newline_cannot_forge_routine_line(self):
        self.save_records([{"name": "r\n  fake: 99 action(s)",
                            "actions": [{"tool": "a", "args": {}}]}])
        p1, p2 = self.paths()
        with p1, p2:
            out = pr.list_routines()
        self.assertNotIn("fake: 99 action(s): 1 action(s)", out)
        self.assertIn("damaged", out)

    def test_save_refuses_newline_name_and_spaced_tool(self):
        p1, p2 = self.paths()
        with p1, p2:
            out = pr.save_routine("a\nb", [{"tool": "a", "args": {}}])
            self.assertIn("Cannot save", out)
            out = pr.save_routine("ok", [{"tool": "run routine",
                                          "args": {}}])
            self.assertIn("Could not save", out)

    def test_garbage_schedule_named_unreadable(self):
        self.save_records([{"name": "r",
                            "actions": [{"tool": "a", "args": {}}],
                            "schedule": {"kind": "interval",
                                         "minutes": True}}])
        p1, p2 = self.paths()
        with p1, p2:
            out = pr.list_routines()
        self.assertIn("schedule unreadable", out)
        self.assertIsNone(pr.next_run(
            {"schedule": {"kind": "interval", "minutes": 45.9}}, NOW, NOW))

    def test_once_with_seconds_still_fires(self):
        routine = {"name": "r",
                   "schedule": {"kind": "once",
                                "at": "2026-12-18 07:30:00"},
                   "actions": [{"tool": "a", "args": {}}]}
        names, _ = self.tick([routine], NOW, {})
        self.assertEqual(names, ["r"])


class SchedulerLockTests(RoutineCase):
    def test_on_fire_runs_outside_state_lock(self):
        started = threading.Event()
        release = threading.Event()

        def slow_fire(payload):
            started.set()
            release.wait(5)

        self.state_path.write_text("{}", encoding="utf-8")
        scheduler = rs.RoutineScheduler(on_fire=slow_fire,
                                        now_fn=lambda: NOW)
        result = []

        def do_tick():
            with mock.patch.object(rs, "_STATE_PATH", self.state_path), \
                    mock.patch.object(rs.planner, "get_routines",
                                      return_value=[daily()]), \
                    mock.patch.object(w7, "daily_tick"), \
                    mock.patch.object(w6, "w6_tick"), \
                    mock.patch.object(w10, "collect_portability_settings",
                                      return_value={}), \
                    mock.patch.object(w10, "backup_tick"), \
                    mock.patch.object(senses_log,
                                      "maybe_compact_timeline"):
                result.append(scheduler.tick())

        thread = threading.Thread(target=do_tick)
        thread.start()
        self.assertTrue(started.wait(5))
        done = []
        with mock.patch.object(rs, "_STATE_PATH", self.state_path):
            forget = threading.Thread(
                target=lambda: done.append(rs.forget_routine_state("r")))
            forget.start()
            forget.join(2)
            self.assertFalse(forget.is_alive())
        release.set()
        thread.join(5)
        forget.join(5)
        self.assertEqual(result, [["r"]])

    def test_sleep_drift_fires_once_then_waits(self):
        routine = {"name": "r",
                   "schedule": {"kind": "interval", "minutes": 45},
                   "actions": [{"tool": "a", "args": {}}]}
        last = NOW - datetime.timedelta(days=3)
        names, fired = self.tick([routine], NOW, {"r": last.isoformat()})
        self.assertEqual(names, ["r"])
        self.assertGreater(fired[0]["_late_seconds"], 0)
        state = json.loads(self.state_path.read_text())
        names, _ = self.tick([routine], NOW, state)
        self.assertEqual(names, [])


if __name__ == "__main__":
    unittest.main()
