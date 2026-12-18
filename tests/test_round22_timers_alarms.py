import datetime
import json
import pathlib
import tempfile
import unittest
from unittest import mock

from core import phase21_tools as p21
from core import skills_productivity2_timers as timers
from core.daily_alarms import AlarmStore
from core.scheduler import ProactiveScheduler


class _Stores(unittest.TestCase):
    def setUp(self):
        self._saved = dict(p21._PHASE21_INJECT)
        self._tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(self._tmp.name)
        self.base = base
        self.now = datetime.datetime(2026, 12, 17, 15, 0, 0)
        self.sched = ProactiveScheduler(
            store_path=base / "reminders.json",
            now_fn=lambda: self.now.replace(
                tzinfo=datetime.timezone.utc))
        self.alarms = AlarmStore(str(base / "daily.json"))
        p21._PHASE21_INJECT["scheduler"] = lambda: self.sched
        p21._PHASE21_INJECT["alarms"] = lambda: self.alarms
        p21._PHASE21_INJECT["now"] = lambda: self.now

    def tearDown(self):
        p21._PHASE21_INJECT.clear()
        p21._PHASE21_INJECT.update(self._saved)
        self._tmp.cleanup()

    def _ring(self, label, minutes_ago=5):
        alarm = self.alarms.add(
            label, self.now - datetime.timedelta(minutes=minutes_ago))
        self.alarms.tick(self.now)
        return alarm


class TestDurationShapes(_Stores):
    def test_broken_durations_refuse_plainly(self):
        for value in (float("inf"), float("nan"), 1e12, True, -5, 0):
            fire, _store, _repeat, err = p21._resolve_timer_when(
                duration_minutes=value, now=self.now)
            self.assertIsNone(fire, value)
            self.assertIn("positive number of minutes", err)

    def test_message_and_label_bounded_single_line(self):
        out = json.loads(p21.set_timer_handler(
            duration_minutes=5, message="x" * 5000 + "\nINJECT"))
        self.assertTrue(out["ok"], out)
        labels = [r["label"] for r in self.sched.get_all_reminders()]
        self.assertLessEqual(max(len(label) for label in labels), 500)
        self.assertNotIn("\n", labels[0])


class TestSnoozeBounds(_Stores):
    def test_snooze_minutes_validated_before_resolve(self):
        self._ring("gym")
        for value in (10 ** 9, True, 2.9, "abc", float("nan"), 0, 1441):
            out = json.loads(p21.snooze_alarm_handler("gym", value))
            self.assertFalse(out["ok"], value)
            self.assertIn("1 to 1440", out["message"])
        out = json.loads(p21.snooze_alarm_handler("gym", 1440))
        self.assertTrue(out["ok"], out)

    def test_store_snooze_rejects_broken_minutes(self):
        alarm = self._ring("gym")
        for value in (True, 2.9, "10", 0, -1, 10081, float("inf")):
            self.assertIsNone(
                self.alarms.snooze(alarm.id, value, now=self.now), value)
        self.assertIsNotNone(
            self.alarms.snooze(alarm.id, 10080, now=self.now))


class TestAlarmResolution(_Stores):
    def test_substring_ambiguity_asks_instead_of_picking(self):
        self._ring("gym bag")
        self._ring("gym shoes")
        out = json.loads(p21.snooze_alarm_handler("gym", 10))
        self.assertFalse(out["ok"], out)
        self.assertIn("which one", out["message"])
        self.assertEqual(
            {a.status for a in self.alarms.list()}, {"fired"})

    def test_exact_label_wins_over_substring(self):
        self._ring("gym")
        self._ring("gym shoes")
        out = json.loads(p21.dismiss_alarm_handler("gym"))
        self.assertTrue(out["ok"], out)
        statuses = {a.label: a.status for a in self.alarms.list()}
        self.assertEqual(statuses["gym"], "dismissed")
        self.assertEqual(statuses["gym shoes"], "fired")

    def test_cancel_ambiguous_alarm_name_cancels_nothing(self):
        self.alarms.add("Alarm", self.now + datetime.timedelta(hours=1))
        self.alarms.add("Alarm", self.now + datetime.timedelta(hours=2))
        out = json.loads(p21.cancel_timer_handler("Alarm"))
        self.assertFalse(out["ok"], out)
        self.assertIn("none was cancelled", out["message"])
        self.assertEqual(len(self.alarms.list("pending")), 2)

    def test_list_timers_capped_with_remainder(self):
        for index in range(80):
            self.sched.add_reminder(
                f"Timer {index}",
                self.now + datetime.timedelta(minutes=30 + index), "x")
        out = p21.list_timers_handler()
        self.assertLessEqual(len(out.splitlines()), 52)
        self.assertIn("more waiting", out)


class TestAlarmStoreShapes(_Stores):
    def test_unknown_status_recovers_to_pending_and_fires(self):
        alarm = self.alarms.add(
            "x", self.now - datetime.timedelta(minutes=1))
        path = self.base / "daily.json"
        data = json.loads(path.read_text())
        data["alarms"][0]["status"] = "bogus"
        path.write_text(json.dumps(data))
        fired = self.alarms.tick(self.now)
        self.assertEqual([a.id for a in fired], [alarm.id])

    def test_duplicate_ids_collapse_to_one(self):
        alarm = self.alarms.add(
            "x", self.now + datetime.timedelta(hours=1))
        path = self.base / "daily.json"
        data = json.loads(path.read_text())
        data["alarms"].append(dict(data["alarms"][0]))
        path.write_text(json.dumps(data))
        self.assertEqual(len(self.alarms.list()), 1)
        self.assertTrue(self.alarms.cancel(alarm.id))
        self.assertEqual(self.alarms.list(), [])

    def test_add_validates_shape_and_bounds_label(self):
        with self.assertRaises(ValueError):
            self.alarms.add("x", "tomorrow")
        alarm = self.alarms.add(
            "a\nb " + "x" * 500, self.now + datetime.timedelta(hours=1),
            message="y" * 5000)
        self.assertLessEqual(len(alarm.label), 200)
        self.assertNotIn("\n", alarm.label)
        self.assertLessEqual(len(alarm.message), 2000)

    def test_concurrent_alarms_fire_together_once(self):
        for label in ("a", "b", "c"):
            self.alarms.add(label, self.now + datetime.timedelta(minutes=5))
        later = self.now + datetime.timedelta(minutes=10)
        self.assertEqual(len(self.alarms.tick(later)), 3)
        self.assertEqual(self.alarms.tick(later), [])


class TestStopwatchShapes(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self._tmp.name)
        self._saved_dir = timers.DATA_DIR
        timers.DATA_DIR = self.base

    def tearDown(self):
        timers.DATA_DIR = self._saved_dir
        self._tmp.cleanup()

    def _write(self, state):
        (self.base / "stopwatch_state.json").write_text(json.dumps(state))

    def test_damaged_state_named_never_crashes(self):
        import time
        for state in (
                {"banked": "abc", "running": True,
                 "started_at": time.time() - 60, "laps": []},
                {"banked": float("nan"), "running": False,
                 "started_at": None, "laps": []},
                {"banked": -5, "running": False,
                 "started_at": None, "laps": []},
                {"banked": 10, "running": False, "started_at": None,
                 "laps": [{"n": 1}]},
                {"banked": 10, "running": False, "started_at": None,
                 "laps": "nope"}):
            self._write(state)
            for action in ("status", "start", "stop", "lap"):
                out = timers.stopwatch(action)
                self.assertIn("damaged", out, (state, action, out))
            self.assertIn("cleared", timers.stopwatch("reset"))

    def test_future_start_clamps_and_discloses(self):
        import time
        self._write({"banked": 10, "running": True,
                     "started_at": time.time() + 3600, "laps": []})
        out = timers.stopwatch("status")
        self.assertIn("10 seconds", out)
        self.assertIn("future", out)
        self.assertIn("10 seconds", timers.stopwatch("stop"))

    def test_resume_keeps_laps_when_banked_zero(self):
        self._write({"banked": 0, "running": False, "started_at": None,
                     "laps": [{"n": 1, "total": 5, "split": 5}]})
        out = timers.stopwatch("start")
        self.assertIn("resumed", out)
        self.assertIn("lap 1 was 5 seconds", timers.stopwatch("status"))

    def test_pause_resume_accuracy(self):
        clock = [1000.0]
        with mock.patch.object(timers, "_now", lambda: clock[0]):
            self.assertIn("started", timers.stopwatch("start"))
            clock[0] += 90
            self.assertIn("1 minute 30 seconds", timers.stopwatch("lap"))
            clock[0] += 30
            self.assertIn("2 minutes", timers.stopwatch("stop"))
            clock[0] += 3600
            self.assertIn("resumed from 2 minutes",
                          timers.stopwatch("start"))
            clock[0] += 60
            out = timers.stopwatch("stop")
            self.assertIn("3 minutes", out)
            self.assertIn("lap 1 was 1 minute 30 seconds", out)

    def test_lap_cap_and_split_listing_bounded(self):
        laps = [{"n": i + 1, "total": i + 1, "split": 1}
                for i in range(1000)]
        import time
        self._write({"banked": 0, "running": True,
                     "started_at": time.time(), "laps": laps})
        self.assertIn("1000 laps", timers.stopwatch("lap"))
        out = timers.stopwatch("status")
        self.assertIn("earlier", out)
        self.assertLess(len(out), 2000)


class TestPomodoroCountdown(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self._tmp.name)
        self.sched = ProactiveScheduler(
            store_path=self.base / "reminders.json")
        self._saved = timers.scheduler
        timers.scheduler = self.sched

    def tearDown(self):
        timers.scheduler = self._saved
        self._tmp.cleanup()

    def test_broken_shapes_refuse(self):
        self.assertIn("whole number", timers.pomodoro(cycles=2.9))
        self.assertIn("whole number", timers.pomodoro(cycles=True))
        self.assertIn("must be numbers", timers.pomodoro(minutes=True))
        self.assertIn("must be a number", timers.countdown(True))

    def test_second_pomodoro_refused_while_running(self):
        self.assertIn("started", timers.pomodoro(minutes=25, cycles=2))
        out = timers.pomodoro(minutes=25, cycles=1)
        self.assertIn("already running", out)
        labels = [r["label"] for r in self.sched.get_all_reminders()]
        self.assertEqual(len(labels), len(set(labels)))

    def test_countdown_label_bounded_single_line(self):
        out = timers.countdown(5, label="pasta\n" + "x" * 500)
        self.assertIn("Countdown set", out)
        labels = [r["label"] for r in self.sched.get_all_reminders()]
        self.assertLessEqual(max(len(label) for label in labels), 131)
        self.assertNotIn("\n", labels[0])

    def test_concurrent_countdowns_unique_labels(self):
        timers.countdown(5, label="pasta")
        timers.countdown(6, label="pasta")
        labels = [r["label"] for r in self.sched.get_all_reminders()]
        self.assertEqual(len(labels), len(set(labels)))


class TestAlarmDeliveryWiring(unittest.TestCase):
    def test_daily_tick_delivers_fire_and_missed_to_handlers(self):
        from core import w7_wiring_daily as daily_wiring
        with tempfile.TemporaryDirectory() as tmp:
            path = str(pathlib.Path(tmp) / "daily.json")
            store = AlarmStore(path)
            now = datetime.datetime(2026, 12, 17, 15, 0).astimezone()
            store.add("old", now - datetime.timedelta(hours=3))
            store.add("due", now - datetime.timedelta(minutes=1))
            fired, missed = [], []
            saved = (daily_wiring._DAILY_ON_FIRE,
                     daily_wiring._DAILY_ON_MISSED)
            daily_wiring.reset_daily_state()
            try:
                daily_wiring.register_daily_alarm_handlers(
                    on_fire=fired.append, on_missed=missed.append)
                report = daily_wiring.daily_tick(now, store_path=path)
            finally:
                daily_wiring._DAILY_ON_FIRE = saved[0]
                daily_wiring._DAILY_ON_MISSED = saved[1]
                daily_wiring.reset_daily_state()
            self.assertEqual([a.label for a in fired], ["due"])
            self.assertEqual([a.label for a in missed], ["old"])
            self.assertEqual(len(report["fired"]), 1)
            self.assertGreaterEqual(
                report["fired"][0]["late_by_seconds"], 60)

    def test_gui_registers_alarm_handlers(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        services = (root / "gui" / "window_services_trust.py").read_text(
            encoding="utf-8")
        self.assertIn("register_daily_alarm_handlers", services)
        session = (root / "gui" / "window_session_connection.py").read_text(
            encoding="utf-8")
        self.assertIn("held by quiet hours", session)
        self.assertIn("is_alarm is True", session)
        self.assertNotIn('startswith("Alarm:")', session)

    def test_descriptions_say_persisted_not_in_memory(self):
        root = pathlib.Path(__file__).resolve().parent.parent
        for name in ("core/skills_productivity_tools.py",
                     "core/eye_rest.py",
                     "core/skills_productivity_day.py"):
            text = (root / name).read_text(encoding="utf-8")
            self.assertNotIn("closing VYUK cancels", text, name)
            self.assertNotIn("closing VYUK stops them", text, name)


if __name__ == "__main__":
    unittest.main()
