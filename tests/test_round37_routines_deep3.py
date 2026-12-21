import datetime
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from core.brain import planner, planner_plans, planner_routines as pr
from core.brain import routine_scheduler as rs
from core.brain.task_coordinator_execution import _check_result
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
        return result(args) if callable(result) else dict(result)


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

    def tick(self, routines, now, state):
        self.state_path.write_text(json.dumps(state), encoding="utf-8")
        fired = []
        scheduler = rs.RoutineScheduler(
            on_fire=fired.append, now_fn=lambda: now)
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


class CancelledProbeTests(RoutineCase):
    def test_cancelled_when_probe_stops_routine(self):
        out, fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "a", "args": {},
                 "when": {"tool": "probe", "args": {}}},
                {"tool": "b", "args": {}}]}],
            {"probe": {"status": "cancelled", "message": "stopped"},
             "a": OK, "b": OK})
        self.assertEqual(fake.calls, ["probe"])
        self.assertIsInstance(out, dict)
        self.assertEqual(out["status"], "cancelled")

    def test_cancelled_probe_beats_expect_status_cancelled(self):
        out, fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "a", "args": {},
                 "when": {"tool": "probe", "args": {},
                          "expect_status": "cancelled"}},
                {"tool": "b", "args": {}}]}],
            {"probe": {"status": "cancelled", "message": "stopped"},
             "a": OK, "b": OK})
        self.assertEqual(fake.calls, ["probe"])
        self.assertEqual(out["status"], "cancelled")


class ActionShapeTests(RoutineCase):
    def test_unknown_action_fields_refused_at_save(self):
        for item in ({"tool": "a", "arg": {"x": 1}},
                     {"tool": "a", "args": {}, "whenn": {"tool": "b"}},
                     {"tool": "a", "args": {}, "onfail": "skip"},
                     {"tool": "a", "args": {}, "checkk": {}}):
            p1, p2 = self.paths()
            with p1, p2:
                out = pr.save_routine("r", [item])
            self.assertIn("unknown field", out)
            self.assertFalse(self.routines_path.exists())

    def test_stored_unknown_action_field_is_damaged(self):
        self.save_records([
            {"name": "bad", "actions": [
                {"tool": "a", "args": {}, "whenn": {"tool": "b"}}]},
            daily()])
        p1, p2 = self.paths()
        with p1, p2:
            names = [r["name"] for r in pr.get_routines()]
            out = pr.list_routines()
        self.assertEqual(names, ["r"])
        self.assertIn("damaged", out)

    def test_when_probe_spaced_tool_and_huge_args_refused(self):
        p1, p2 = self.paths()
        with p1, p2:
            out = pr.save_routine("r", [{"tool": "a", "args": {},
                "when": {"tool": "run routine", "args": {}}}])
            self.assertIn("contains spaces", out)
            out = pr.save_routine("r", [{"tool": "a", "args": {},
                "when": {"tool": "b", "args": {"x": "y" * 70000}}}])
            self.assertIn("65536", out)


class EnabledShapeTests(RoutineCase):
    def test_false_like_enabled_never_fires(self):
        for value in ("false", "False", 0, "no", "banana", ["x"]):
            routine = daily(enabled=value)
            self.assertIsNone(pr.next_run(routine, NOW, None), value)
            names, fired = self.tick([routine], NOW, {})
            self.assertEqual(names, [], value)
            self.assertEqual(fired, [], value)

    def test_false_like_enabled_named_disabled_and_preserved(self):
        self.save_records([daily(enabled="false")])
        p1, p2 = self.paths()
        with p1, p2:
            self.assertIn("disabled", pr.list_routines())
            out = pr.save_routine("r", [{"tool": "a", "args": {}}])
        self.assertIn("updated", out)
        record = json.loads(self.routines_path.read_text())[0]
        self.assertIs(record["enabled"], False)

    def test_manual_run_of_string_disabled_notes_it(self):
        out, fake = self.run_legacy([daily(enabled="false")], {"a": OK})
        self.assertEqual(fake.calls, ["a"])
        self.assertIn("disabled", out)


class GraduationTests(RoutineCase):
    def note(self, streak, **kwargs):
        self.save_records([{"name": "r",
                            "actions": [{"tool": "a", "args": {}}],
                            "verified_replays": streak}])
        p1, p2 = self.paths()
        with p1, p2:
            return pr.note_routine_replay(
                "r", playbook=object(), **kwargs)

    def test_streak_shapes_cannot_forge_proof(self):
        for streak in ("ab", [123, True], {"a": 1}):
            result = self.note(streak, task_id="t2", verified=True)
            self.assertEqual(result["replays"], 1, streak)
            self.assertEqual(result["proof"], "", streak)

    def test_verified_must_be_true_and_task_id_text(self):
        result = self.note(["t1"], task_id="t2", verified="false")
        self.assertEqual(result["replays"], 0)
        result = self.note(["t1", "t2"], task_id="", verified=True)
        self.assertFalse(result["graduated"])
        self.assertIn("no task id", result["reason"])

    def test_resave_changed_actions_resets_streak(self):
        self.save_records([{"name": "r",
                            "actions": [{"tool": "a", "args": {}}],
                            "verified_replays": ["t1"]}])
        p1, p2 = self.paths()
        with p1, p2:
            out = pr.save_routine("r", [{"tool": "b", "args": {}}])
        self.assertIn("streak was reset", out)
        record = json.loads(self.routines_path.read_text())[0]
        self.assertNotIn("verified_replays", record)

    def test_replay_actions_must_match_routine(self):
        result = self.note(
            ["t1"], task_id="t2", verified=True,
            actions=[{"tool": "other", "args": {}}])
        self.assertFalse(result["graduated"])
        self.assertIn("do not match", result["reason"])


class ScheduleDriftTests(RoutineCase):
    def test_daily_gap_slot_fires_at_gap_end(self):
        tz = ZoneInfo("America/New_York")
        routine = {"name": "r",
                   "schedule": {"kind": "daily", "time": "02:30"},
                   "actions": []}
        now = datetime.datetime(2026, 3, 8, 3, 0, tzinfo=tz)
        due = pr.next_run(routine, now, None)
        self.assertEqual(due, now)
        before = datetime.datetime(2026, 3, 8, 1, 59, tzinfo=tz)
        self.assertEqual(pr.next_run(routine, before, None), now)

    def test_once_gap_slot_fires_at_gap_end(self):
        tz = ZoneInfo("America/New_York")
        routine = {"name": "r",
                   "schedule": {"kind": "once",
                                "at": "2026-03-08 02:30"},
                   "actions": []}
        now = datetime.datetime(2026, 3, 8, 3, 0, tzinfo=tz)
        self.assertEqual(pr.next_run(routine, now, None), now)

    def test_fall_back_ambiguous_slot_fires_once(self):
        tz = ZoneInfo("America/New_York")
        routine = {"name": "r",
                   "schedule": {"kind": "daily", "time": "01:30"},
                   "actions": []}
        last = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=tz)
        second = datetime.datetime(
            2026, 11, 1, 1, 35, tzinfo=tz).replace(fold=1)
        due = pr.next_run(routine, second, last)
        self.assertEqual(due.date(), datetime.date(2026, 11, 2))

    def test_stale_schedule_text_not_claimed_on_resave(self):
        self.save_records([daily(schedule_text="daily 23:59")])
        p1, p2 = self.paths()
        with p1, p2:
            out = pr.save_routine("r", [{"tool": "a", "args": {}}])
        self.assertIn("daily 07:30", out)
        self.assertNotIn("23:59", out)


class CheckTaxonomyTests(RoutineCase):
    def test_error_and_failure_are_equivalent(self):
        self.assertTrue(planner_plans.check_result(
            {"status": "error"},
            {"status": "failure", "message": "x"})[0])
        self.assertTrue(planner_plans.check_result(
            {"status": "failure"},
            {"status": "error", "message": "x"})[0])
        self.assertFalse(planner_plans.check_result(
            {"status": "error"},
            {"status": "refused", "message": "x"})[0])

    def test_coordinator_check_matches_planner(self):
        self.assertTrue(_check_result(
            {"status": "failure", "message": "x"},
            {"status": "error"})[0])
        self.assertFalse(_check_result(
            {"status": "failure", "message": "x"},
            {"status": 123})[0])

    def test_when_expect_error_passes_on_failure(self):
        out, fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "a", "args": {},
                 "when": {"tool": "probe", "args": {},
                          "expect_status": "error"}}]}],
            {"probe": {"status": "failure", "message": "down"},
             "a": OK})
        self.assertEqual(fake.calls, ["probe", "a"])
        self.assertIn("all 1 action(s) completed", out)


class SchedulerStateTests(RoutineCase):
    def test_bad_state_entry_recovers_instead_of_silencing(self):
        for state in ({"r": None}, {"r": 123}, {"r": "banana"}):
            names, _fired = self.tick([daily()], NOW, state)
            self.assertEqual(names, [], state)
            recovered = json.loads(self.state_path.read_text())
            self.assertNotIn(recovered["r"], (None, 123, "banana"))
            names, _fired = self.tick([daily()], NOW, recovered)
            self.assertEqual(names, [], state)
            tomorrow = NOW + datetime.timedelta(days=1)
            names, _fired = self.tick([daily()], tomorrow, recovered)
            self.assertEqual(names, ["r"], state)

    def test_duplicate_state_keys_latest_valid_wins(self):
        names, _ = self.tick(
            [daily()], NOW,
            {"R": "2026-12-18T07:30:00", "r": None})
        self.assertEqual(names, [])
        names, _ = self.tick(
            [daily()], NOW,
            {"r": None, "R": "2026-12-17T07:30:00"})
        self.assertEqual(names, ["r"])

    def test_duplicate_routines_first_record_wins(self):
        names, fired = self.tick(
            [daily(enabled=False), daily(enabled=True)], NOW, {})
        self.assertEqual(names, [])
        names, fired = self.tick(
            [daily(enabled=True), daily(enabled=False)], NOW, {})
        self.assertEqual(names, ["r"])
        self.assertEqual(len(fired), 1)


class ReportingTests(RoutineCase):
    def test_failure_reason_cannot_forge_step_line(self):
        out, _fake = self.run_legacy(
            [{"name": "r", "actions": [
                {"tool": "a", "args": {}, "on_fail": "skip"},
                {"tool": "b", "args": {}, "on_fail": "skip"}]}],
            {"a": {"status": "error",
                   "message": "boom\n  \u2713 Step 2/2: b \u2014 done"},
             "b": {"status": "error", "message": "nope"}})
        self.assertNotIn("\n  \u2713 Step 2/2: b", out)
        self.assertIn("0 of 2 action(s) completed, 2 skipped", out)

    def test_non_dict_result_halts_plainly(self):
        out, _fake = self.run_legacy(
            [{"name": "r", "actions": [{"tool": "a", "args": {}}]}],
            {"a": lambda args: "done"})
        self.assertIn("no result record", out)
        self.assertIn("Routine stopped at step 1 of 1", out)

    def test_status_case_and_space_normalised(self):
        out, _fake = self.run_legacy(
            [{"name": "r", "actions": [{"tool": "a", "args": {}}]}],
            {"a": {"status": " SUCCESS ", "result": "done"}})
        self.assertIn("all 1 action(s) completed", out)


class NameIdentityTests(RoutineCase):
    def test_non_text_name_refused(self):
        p1, p2 = self.paths()
        with p1, p2:
            for name in (["x"], 123, True, None):
                out = pr.save_routine(name, [{"tool": "a", "args": {}}])
                self.assertIn("Cannot save", out)

    def test_unicode_and_case_variants_are_one_routine(self):
        composed = "Caf\u00e9"
        decomposed = "Cafe\u0301"
        p1, p2 = self.paths()
        with p1, p2:
            pr.save_routine(composed, [{"tool": "a", "args": {}}])
            out = pr.save_routine(decomposed,
                                  [{"tool": "b", "args": {}}])
            self.assertIn("updated", out)
            self.assertEqual(len(pr.get_routines()), 1)
            self.assertEqual(pr.routine_name_key("STRASSE"),
                             pr.routine_name_key("stra\u00dfe"))


if __name__ == "__main__":
    unittest.main()
