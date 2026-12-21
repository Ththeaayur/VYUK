import datetime
import json
import tempfile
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
from core import w7_wiring_anticipation as wa

OK = {"status": "success", "result": "done"}
NOW = datetime.datetime(2026, 12, 21, 10, 50)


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


class RoutineCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.routines_path = Path(self._tmp.name) / "routines.json"
        self.state_path = Path(self._tmp.name) / "routine_state.json"

    def patched_paths(self):
        return mock.patch.multiple(
            planner, _ROUTINES_PATH=self.routines_path)

    def write_records(self, records):
        self.routines_path.write_text(
            json.dumps(records), encoding="utf-8")

    def run_named(self, name, records, results):
        self.write_records(records)
        fake = FakeRegistry(results)
        with mock.patch.object(planner, "_ROUTINES_PATH",
                               self.routines_path), \
                mock.patch.object(pr, "_ROUTINES_PATH",
                                  self.routines_path), \
                mock.patch("core.funnel.tools_registry.tools", fake):
            out = pr.run_routine(name)
        return out, fake

    def tick(self, routines, now=NOW, state_raw="{}", started=None):
        self.state_path.write_text(state_raw, encoding="utf-8")
        fired = []
        scheduler = rs.RoutineScheduler(
            on_fire=fired.append, now_fn=lambda: now)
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
        return names, fired, scheduler


def daily_routine(**extra):
    routine = {"name": "r",
               "schedule": {"kind": "daily", "time": "07:30"},
               "actions": [{"tool": "a", "args": {}}]}
    routine.update(extra)
    return routine


class TriggerNegationTests(unittest.TestCase):
    def setUp(self):
        self.routine = Routine("morning", "start morning", ["open mail"])

    def test_long_range_negation_blocks(self):
        self.assertFalse(trigger_matches_text(
            self.routine, "please don't ever in your life start morning"))

    def test_negation_in_earlier_clause_does_not_block(self):
        self.assertTrue(trigger_matches_text(
            self.routine, "cancel the meeting and start morning"))
        self.assertTrue(trigger_matches_text(
            self.routine, "don't start morning, then start morning"))

    def test_trailing_negation_blocks_but_deadline_does_not(self):
        self.assertFalse(trigger_matches_text(
            self.routine, "start morning, not today"))
        self.assertTrue(trigger_matches_text(
            self.routine, "start morning no later than seven"))

    def test_hidden_characters_and_junk_shapes(self):
        self.assertTrue(trigger_matches_text(
            self.routine, "start\u200b morning"))
        self.assertFalse(trigger_matches_text(
            {"trigger": "start morning"}, "start morning"))
        odd = Routine("x", "go", ["a"])
        odd.trigger = 123
        self.assertFalse(trigger_matches_text(odd, "123"))


class AnticipationShapeTests(unittest.TestCase):
    def test_hidden_and_control_fields_refused(self):
        for kwargs in (
                {"name": "a\u202eb", "trigger": "go", "actions": ["a"]},
                {"name": "\u200b", "trigger": "go", "actions": ["a"]},
                {"name": "x", "trigger": "go\nnow", "actions": ["a"]},
                {"name": "x", "trigger": "go", "actions": ["a\u202eb"]}):
            with self.assertRaises(ValueError):
                Routine(**kwargs)

    def test_store_junk_names_do_not_coerce(self):
        store = RoutineStore()
        store.create(Routine("true", "go", ["a"]))
        store.create(Routine("123", "go", ["a"]))
        self.assertIsNone(store.get(True))
        self.assertFalse(store.delete(123))
        self.assertIsNotNone(store.get("123"))
        with self.assertRaises(ValueError):
            store.create("x")

    def test_external_mutation_cannot_rewrite_stored_routine(self):
        store = RoutineStore()
        created = store.create(Routine("morning", "go", ["open mail"]))
        created.name = "evening"
        created.actions.clear()
        stored = store.get("morning")
        self.assertEqual(stored.name, "morning")
        self.assertEqual(stored.actions, ["open mail"])
        stored.actions.clear()
        self.assertEqual(store.get("morning").actions, ["open mail"])

    def test_emptied_actions_fail_instead_of_completing(self):
        routine = Routine("morning", "go", ["open mail"])
        routine.actions.clear()
        result = RoutineRunner(executor=lambda step, name: True).run(routine)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.executed_steps, [])
        self.assertIn("nothing was executed", result.error)


class PlannerNameIdentityTests(RoutineCase):
    def test_junk_names_do_not_run_or_delete(self):
        records = [
            {"name": "true", "actions": [{"tool": "a", "args": {}}]},
            {"name": "123", "actions": [{"tool": "a", "args": {}}]},
        ]
        out, fake = self.run_named(True, records, {"a": OK})
        self.assertIn("No routine named", out)
        self.assertEqual(fake.calls, [])
        self.write_records(records)
        with mock.patch.object(planner, "_ROUTINES_PATH",
                               self.routines_path), \
                mock.patch.object(pr, "_ROUTINES_PATH",
                                  self.routines_path):
            out = pr.delete_routine(True)
        self.assertIn("No routine named", out)
        self.assertEqual(
            len(json.loads(self.routines_path.read_text())), 2)

    def test_hidden_names_refused_at_save(self):
        with mock.patch.object(planner, "_ROUTINES_PATH",
                               self.routines_path), \
                mock.patch.object(pr, "_ROUTINES_PATH",
                                  self.routines_path):
            for name in ("a\u202eb", "\u200b", "a\nb"):
                out = pr.save_routine(name, [{"tool": "a", "args": {}}])
                self.assertIn("Cannot save", out)
        self.assertFalse(self.routines_path.exists())


class StoredRecordValidationTests(RoutineCase):
    def test_junk_records_are_damaged_not_listed(self):
        records = [
            {"actions": [{"tool": "a", "args": {}}]},
            {"name": 123, "actions": [{"tool": "a", "args": {}}]},
            {"name": "bad tool", "actions": [{"tool": 123, "args": {}}]},
            {"name": "bad expect",
             "actions": [{"tool": "a", "args": {}, "expect": 123}]},
            {"name": "bad flat",
             "actions": [{"tool": "a", "args": {},
                          "contains": 123, "status": "banana"}]},
            {"name": "good", "actions": [{"tool": "a", "args": {}}]},
        ]
        self.write_records(records)
        with mock.patch.object(planner, "_ROUTINES_PATH",
                               self.routines_path), \
                mock.patch.object(pr, "_ROUTINES_PATH",
                                  self.routines_path):
            out = pr.list_routines()
        self.assertIn("good", out)
        self.assertNotIn("bad tool", out)
        self.assertNotIn("bad flat", out)
        self.assertIn("damaged", out.lower())

    def test_duplicate_keys_in_routines_file_are_corrupt(self):
        self.routines_path.write_text(
            '[{"name": "r", "enabled": false, "enabled": true,'
            ' "actions": [{"tool": "a", "args": {}}]}]',
            encoding="utf-8")
        with mock.patch.object(planner, "_ROUTINES_PATH",
                               self.routines_path), \
                mock.patch.object(pr, "_ROUTINES_PATH",
                                  self.routines_path):
            out = pr.list_routines()
        self.assertIn("damaged", out.lower())
        self.assertIn("duplicate", out.lower())


class ActionParseShapeTests(unittest.TestCase):
    def test_duplicate_json_keys_refused(self):
        parsed, error = pr._parse_actions(
            '[{"tool": "a", "tool": "b", "args": {}}]')
        self.assertEqual(parsed, [])
        self.assertIn("duplicate", error)
        parsed, error = pr._parse_actions(
            [{"tool": "a", "when": {"tool": "b",
                                    "args": '{"x": 1, "x": 2}'}}])
        self.assertEqual(parsed, [])
        self.assertIsNotNone(error)

    def test_hidden_tool_and_junk_args_refused(self):
        for action in (
                {"tool": "send\u202eemail", "args": {}},
                {"tool": "a", "args": {1: "x", True: "y"}},
                {"tool": "a", "args": {"x": float("nan")}},
                {"tool": "a", "args": {"x": (1, 2)}}):
            parsed, error = pr._parse_actions([action])
            self.assertEqual(parsed, [])
            self.assertIsNotNone(error)

    def test_unbounded_conditional_text_refused(self):
        for action in (
                {"tool": "a", "expect": "x" * 1001},
                {"tool": "a", "check": {"contains": "x" * 1001}},
                {"tool": "a",
                 "when": {"tool": "b", "expect_contains": "x" * 1001}}):
            parsed, error = pr._parse_actions([action])
            self.assertEqual(parsed, [])
            self.assertIsNotNone(error)


class ConditionalHonestyTests(RoutineCase):
    def test_conflicting_and_flat_check_forms_refused(self):
        for action in (
                {"tool": "a", "check": {"contains": "x"},
                 "expect_contains": "y"},
                {"tool": "a", "contains": 123},
                {"tool": "a", "status": "banana"},
                {"tool": "a", "check": "banana"},
                {"tool": "a", "expect": 123},
                {"tool": "a",
                 "when": {"tool": "b", "expect_contains": "x",
                          "contains": "y"}}):
            parsed, error = pr._parse_actions([action])
            self.assertEqual(parsed, [], action)
            self.assertIsNotNone(error, action)

    def test_timeout_halts_despite_on_fail_skip(self):
        records = [{"name": "r", "actions": [
            {"tool": "a", "args": {}, "on_fail": "skip"},
            {"tool": "b", "args": {}}]}]
        out, fake = self.run_named(
            "r", records,
            {"a": {"status": "timeout", "message": "timed out"},
             "b": OK})
        self.assertEqual(fake.calls, ["a"])
        self.assertIn("outcome unknown", out)
        self.assertIn("may already have landed", out)

    def test_unknown_outcome_halts_despite_goto(self):
        records = [{"name": "r", "actions": [
            {"tool": "a", "args": {}, "on_fail": {"goto": 2}},
            {"tool": "b", "args": {}}]}]
        out, fake = self.run_named(
            "r", records,
            {"a": {"status": "success", "outcome": "unknown",
                   "result": "maybe"},
             "b": OK})
        self.assertEqual(fake.calls, ["a"])
        self.assertIn("outcome unknown", out)


class SchedulerStateTests(RoutineCase):
    def test_duplicate_state_keys_keep_latest_stamp(self):
        today = NOW.replace(hour=7, minute=30).isoformat()
        yesterday = (NOW - datetime.timedelta(days=1)).isoformat()
        raw = ('{"r": "%s", "r": "%s"}' % (today, yesterday))
        names, fired, _s = self.tick([daily_routine()], state_raw=raw)
        self.assertEqual(names, [])
        self.assertEqual(fired, [])

    def test_hidden_state_key_is_same_routine(self):
        today = NOW.replace(hour=7, minute=30).isoformat()
        raw = json.dumps({"r\u200b": today})
        names, fired, _s = self.tick([daily_routine()], state_raw=raw)
        self.assertEqual(names, [])
        self.assertEqual(fired, [])

    def test_forget_junk_name_deletes_nothing(self):
        self.state_path.write_text(
            json.dumps({"true": NOW.isoformat()}), encoding="utf-8")
        with mock.patch.object(rs, "_STATE_PATH", self.state_path):
            self.assertFalse(rs.forget_routine_state(True))
        self.assertIn("true", self.state_path.read_text())


class SchedulerClockAnchorTests(RoutineCase):
    def test_raising_clock_does_not_crash(self):
        def boom():
            raise RuntimeError("clock broke")
        scheduler = rs.RoutineScheduler(on_fire=lambda r: None,
                                        now_fn=boom)
        self.assertEqual(scheduler.tick(), [])
        scheduler.start()
        self.assertTrue(scheduler.stop())

    def test_future_started_at_does_not_silence_interval(self):
        routine = {"name": "r",
                   "schedule": {"kind": "interval", "minutes": 45},
                   "actions": [{"tool": "a", "args": {}}]}
        names, fired, scheduler = self.tick(
            [routine], started=datetime.datetime(9999, 1, 1))
        self.assertEqual(names, [])
        self.assertLessEqual(scheduler.started_at, NOW)
        later = NOW + datetime.timedelta(minutes=46)
        names, fired, _s = self.tick(
            [routine], now=later, started=scheduler.started_at)
        self.assertEqual(names, ["r"])


class NextRunShapeTests(unittest.TestCase):
    def test_junk_now_and_last_run_return_none(self):
        routine = daily_routine()
        self.assertIsNone(pr.next_run(routine, None))
        self.assertIsNone(pr.next_run(
            routine, datetime.date(2026, 12, 21)))
        self.assertIsNone(pr.next_run(routine, NOW, "junk"))

    def test_daily_at_date_max_does_not_overflow(self):
        now = datetime.datetime(9999, 12, 31, 8, 0)
        last = datetime.datetime(9999, 12, 31, 7, 30)
        self.assertIsNone(pr.next_run(daily_routine(), now, last))

    def test_unicode_digits_refused_consistently(self):
        for text in ("once \u0662\u0660\u0662\u0666-01-01 07:30",
                     "daily \u0660\u0667:\u0663\u0660"):
            with self.assertRaises(ValueError):
                pr.parse_schedule(text)
        self.assertEqual(pr._schedule_text(
            {"kind": "interval", "minutes": "45"}), "")
        self.assertEqual(pr._schedule_text(
            {"kind": "once", "at": 123}), "")


class AnticipationWiringTests(unittest.TestCase):
    def test_plan_routine_string_actions_refused(self):
        with self.assertRaises(ValueError):
            wa.plan_routine("x", "go", "open mail")

    def test_explicit_step_duplicate_and_unknown_fields(self):
        _tool, _args, error = wa._parse_explicit_step(
            '{"tool": "a", "tool": "b", "args": {}}')
        self.assertIsNotNone(error)
        _tool, _args, error = wa._parse_explicit_step(
            '{"tool": "a", "args": {}, "confirm": true}')
        self.assertIsNotNone(error)
        _tool, _args, error = wa._parse_explicit_step(
            '{"tool": "a", "args": {"x": NaN}}')
        self.assertIsNotNone(error)

    def test_duplicate_steps_report_their_own_resolution(self):
        routine = Routine("r", "go", ["same step", "same step"])
        result = RoutineRunner(
            executor=lambda step, name: True).run(routine)
        out = wa._format_routine_result(
            result, [("same step", "tool_one", {}),
                     ("same step", "tool_two", {})])
        self.assertIn("tool_one", out)
        self.assertIn("tool_two", out)


if __name__ == "__main__":
    unittest.main()
