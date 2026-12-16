import contextlib
import datetime
import io
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from core import w6_wiring, w7_wiring, w10_wiring
from core.brain import routine_scheduler


class RoutineSchedulerStateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._state_path = Path(self._tmp.name) / "routine_state.json"
        self._now = datetime.datetime(2025, 1, 1, 9, 0)
        self._routine = {
            "name": "morning",
            "schedule": {"kind": "daily", "time": "09:00"},
        }
        self._fired = []
        self._scheduler = routine_scheduler.RoutineScheduler(
            on_fire=self._fired.append,
            now_fn=lambda: self._now,
        )

    def _patch_scheduler_inputs(self, stack):
        stack.enter_context(mock.patch.object(
            routine_scheduler, "_STATE_PATH", self._state_path))
        stack.enter_context(mock.patch.object(
            routine_scheduler.planner, "get_routines",
            return_value=[self._routine]))
        stack.enter_context(mock.patch.object(
            routine_scheduler.planner, "next_run",
            return_value=self._now))
        stack.enter_context(mock.patch.object(w7_wiring, "daily_tick"))
        stack.enter_context(mock.patch.object(w6_wiring, "w6_tick"))
        stack.enter_context(mock.patch.object(
            w10_wiring, "collect_portability_settings", return_value={}))
        stack.enter_context(mock.patch.object(w10_wiring, "backup_tick"))

    def test_corrupt_state_is_quarantined_and_routines_fire_again(self):
        # C-B9 fix: a corrupt routine_state.json used to disable
        # scheduling forever (every tick failed the same way).
        # It is now set aside (bytes preserved) and scheduling
        # resumes from an empty state.
        corrupt = b'{"unfinished":'
        self._state_path.write_bytes(corrupt)
        output = io.StringIO()
        with ExitStack() as stack:
            self._patch_scheduler_inputs(stack)
            with contextlib.redirect_stdout(output):
                fired = self._scheduler.tick()

        self.assertEqual(fired, ["morning"])
        self.assertEqual(len(self._fired), 1)
        self.assertEqual(self._fired[0]["name"], "morning")
        self.assertEqual(self._fired[0]["_late_seconds"], 0)
        quarantined = [p for p in Path(self._tmp.name).iterdir()
                       if p.name.startswith("routine_state.json.corrupt-")]
        self.assertEqual(len(quarantined), 1)
        self.assertEqual(quarantined[0].read_bytes(), corrupt)
        self.assertIn("routine state", output.getvalue())

    def test_bad_timestamp_skips_only_that_routine(self):
        # C-B8 fix: one bad timestamp in routine_state.json used
        # to abort the whole tick. Now only that routine is
        # skipped; the others still fire, and the bad entry is
        # kept (not deleted) for the next tick.
        import json

        good = {"name": "evening", "schedule": {"kind": "daily", "time": "09:00"}}
        self._state_path.write_text(json.dumps(
            {"morning": "not-a-timestamp",
             "evening": "2025-01-01T08:00:00"}), encoding="utf-8")
        output = io.StringIO()
        with ExitStack() as stack:
            self._patch_scheduler_inputs(stack)
            stack.enter_context(mock.patch.object(
                routine_scheduler.planner, "get_routines",
                return_value=[self._routine, good]))
            with contextlib.redirect_stdout(output):
                fired = self._scheduler.tick()

        self.assertEqual(fired, ["evening"])
        self.assertEqual(len(self._fired), 1)
        self.assertEqual(self._fired[0]["name"], "evening")
        state = json.loads(self._state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["morning"], "not-a-timestamp")
        self.assertIn("invalid timestamp", output.getvalue())

    def test_state_write_failure_prevents_routine_firing(self):
        output = io.StringIO()
        with ExitStack() as stack:
            self._patch_scheduler_inputs(stack)
            stack.enter_context(mock.patch.object(
                routine_scheduler.os, "replace",
                side_effect=PermissionError("write denied")))
            with contextlib.redirect_stdout(output):
                fired = self._scheduler.tick()

        self.assertEqual(fired, [])
        self.assertEqual(self._fired, [])
        self.assertIn("write denied", output.getvalue())
        self.assertFalse(self._state_path.exists())
        self.assertEqual(list(Path(self._tmp.name).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
