"""Phase 21 §5 — Timers, alarms, people reminders.

One voice surface over the two existing stores: a duration is a
one-shot scheduler timer, a clock time is an AlarmStore alarm, a
date + time is a scheduler reminder, a repeat is a repeating
reminder. People reminders gain the `trigger` field on the
scheduler record ({"kind": "call", "from": ...}) — stored now,
fired by Phase 14's call watcher later. Alarms carry the honest
wake caveat (L-21-12): VYUK cannot wake a sleeping PC.
"""

import datetime
import json
import pathlib
import tempfile
import unittest

from core import phase21_tools as p21
from core.daily_alarms import AlarmStore
from core.scheduler import ProactiveScheduler, ScheduledReminder

_NOW = datetime.datetime(2026, 12, 5, 15, 0, 0)


class TestClockAndDateParsing(unittest.TestCase):
    def test_clock_times(self):
        self.assertEqual(p21._parse_clock_time("7"), (7, 0))
        self.assertEqual(p21._parse_clock_time("7:30"), (7, 30))
        self.assertEqual(p21._parse_clock_time("7pm"), (19, 0))
        self.assertEqual(p21._parse_clock_time("7:30pm"), (19, 30))
        self.assertEqual(p21._parse_clock_time("12am"), (0, 0))
        self.assertEqual(p21._parse_clock_time("12pm"), (12, 0))
        self.assertEqual(p21._parse_clock_time("19:30"), (19, 30))
        self.assertIsNone(p21._parse_clock_time("25:00"))
        self.assertIsNone(p21._parse_clock_time("7:99"))
        self.assertIsNone(p21._parse_clock_time("abc"))
        self.assertIsNone(p21._parse_clock_time(""))

    def test_dates(self):
        self.assertEqual(p21._parse_date("today", _NOW),
                         datetime.date(2026, 12, 5))
        self.assertEqual(p21._parse_date("tomorrow", _NOW),
                         datetime.date(2026, 12, 6))
        self.assertEqual(p21._parse_date("2026-12-07", _NOW),
                         datetime.date(2026, 12, 7))
        self.assertIsNone(p21._parse_date("next tuesday", _NOW))


class TestResolveTimerWhen(unittest.TestCase):
    def test_duration_is_a_timer(self):
        fire, store, repeat, err = p21._resolve_timer_when(
            20, now=_NOW)
        self.assertEqual(fire, _NOW + datetime.timedelta(minutes=20))
        self.assertEqual(store, "scheduler")
        self.assertIsNone(repeat)
        self.assertIsNone(err)

    def test_clock_time_today_or_tomorrow(self):
        fire, store, _r, _e = p21._resolve_timer_when(
            None, at="19:30", now=_NOW)
        self.assertEqual(fire, datetime.datetime(2026, 12, 5, 19, 30))
        self.assertEqual(store, "alarm")
        fire, _s, _r, _e = p21._resolve_timer_when(
            None, at="7", now=_NOW)
        self.assertEqual(fire, datetime.datetime(2026, 12, 6, 7, 0))

    def test_date_plus_time_is_a_reminder(self):
        fire, store, _r, _e = p21._resolve_timer_when(
            None, at="9", date="tomorrow", now=_NOW)
        self.assertEqual(fire, datetime.datetime(2026, 12, 6, 9, 0))
        self.assertEqual(store, "scheduler")

    def test_repeat_needs_a_clock_time(self):
        fire, store, repeat, err = p21._resolve_timer_when(
            None, at="7", repeat="daily", now=_NOW)
        self.assertEqual(store, "scheduler")
        self.assertEqual(repeat, "daily")
        self.assertIsNone(err)
        _f, _s, _r, err = p21._resolve_timer_when(
            20, repeat="daily", now=_NOW)
        self.assertIn("clock time", err)

    def test_refusals(self):
        _f, _s, _r, err = p21._resolve_timer_when(0, now=_NOW)
        self.assertIn("positive", err)
        _f, _s, _r, err = p21._resolve_timer_when(-5, now=_NOW)
        self.assertIn("positive", err)
        _f, _s, _r, err = p21._resolve_timer_when(
            20, at="7", now=_NOW)
        self.assertIn("not both", err)
        _f, _s, _r, err = p21._resolve_timer_when(
            None, at="sometime", now=_NOW)
        self.assertIn("isn't a time", err)
        _f, _s, _r, err = p21._resolve_timer_when(
            None, at="7", repeat="hourly", now=_NOW)
        self.assertIn("daily, weekly or monthly", err)
        _f, _s, _r, err = p21._resolve_timer_when(
            None, at="7", date="today", now=_NOW)
        self.assertIn("already passed", err)
        _f, _s, _r, err = p21._resolve_timer_when(now=_NOW)
        self.assertIn("Say how long", err)


class TestTriggerField(unittest.TestCase):
    def test_trigger_round_trips(self):
        reminder = ScheduledReminder(
            "x", _NOW, "m",
            trigger={"kind": "call", "from": "mom"})
        record = reminder.to_record()
        back = ScheduledReminder.from_record(record)
        self.assertEqual(back.trigger, {"kind": "call", "from": "mom"})

    def test_malformed_trigger_is_dropped_not_fired(self):
        record = {"label": "x",
                  "fire_at": "2026-12-06T07:00:00+00:00",
                  "message": "m", "repeat": False,
                  "repeat_kind": None, "kind": "reminder",
                  "trigger": {"kind": "email", "from": "mom"}}
        self.assertIsNone(ScheduledReminder.from_record(record).trigger)
        record["trigger"] = {"kind": "call"}
        self.assertIsNone(ScheduledReminder.from_record(record).trigger)
        record["trigger"] = "mom"
        self.assertIsNone(ScheduledReminder.from_record(record).trigger)

    def test_old_record_without_trigger_loads(self):
        record = {"label": "x",
                  "fire_at": "2026-12-06T07:00:00+00:00",
                  "message": "m"}
        self.assertIsNone(ScheduledReminder.from_record(record).trigger)

    def test_add_reminder_validates_trigger(self):
        with tempfile.TemporaryDirectory() as tmp:
            sched = ProactiveScheduler(
                store_path=pathlib.Path(tmp) / "reminders.json")
            with self.assertRaises(ValueError):
                sched.add_reminder(
                    "x", datetime.datetime.now(datetime.timezone.utc)
                    + datetime.timedelta(hours=1), "m",
                    trigger={"kind": "call"})
            label = sched.add_reminder(
                "x", datetime.datetime.now(datetime.timezone.utc)
                + datetime.timedelta(hours=1), "m",
                trigger={"kind": "call", "from": "mom"})
            rows = sched.get_all_reminders()
            self.assertEqual(rows[0]["trigger"],
                             {"kind": "call", "from": "mom"})
            self.assertEqual(rows[0]["label"], label)


class _TimerStores(unittest.TestCase):
    def setUp(self):
        self._saved = dict(p21._PHASE21_INJECT)
        self._tmp = tempfile.TemporaryDirectory()
        base = pathlib.Path(self._tmp.name)
        self.sched = ProactiveScheduler(
            store_path=base / "reminders.json")
        self.alarms = AlarmStore(str(base / "daily.json"))
        p21._PHASE21_INJECT["scheduler"] = lambda: self.sched
        p21._PHASE21_INJECT["alarms"] = lambda: self.alarms
        self.now = datetime.datetime.now().replace(microsecond=0)
        p21._PHASE21_INJECT["now"] = lambda: self.now

    def tearDown(self):
        p21._PHASE21_INJECT.clear()
        p21._PHASE21_INJECT.update(self._saved)
        self._tmp.cleanup()

    def _ok(self, out):
        data = json.loads(out)
        self.assertTrue(data["ok"], out)
        return data


class TestSetTimer(_TimerStores):
    def test_duration_timer_persists(self):
        data = self._ok(p21.set_timer_handler(
            duration_minutes=20, message="the pasta"))
        self.assertIn("Timer set for 20 minutes", data["message"])
        rows = self.sched.get_all_reminders()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["message"], "the pasta")

    def test_clock_time_is_an_alarm_with_wake_caveat(self):
        future = self.now + datetime.timedelta(hours=2)
        at = future.strftime("%H:%M")
        data = self._ok(p21.set_timer_handler(at=at, message="wake up"))
        self.assertIn("can't wake a sleeping PC", data["message"])
        self.assertEqual(len(self.alarms.list(status="pending")), 1)
        self.assertEqual(len(self.sched.get_all_reminders()), 0)

    def test_date_plus_time_is_a_reminder(self):
        data = self._ok(p21.set_timer_handler(
            at="9", date="tomorrow", message="call the bank"))
        self.assertIn("tomorrow at 9:00 AM", data["message"])
        self.assertEqual(len(self.sched.get_all_reminders()), 1)

    def test_repeat_daily(self):
        data = self._ok(p21.set_timer_handler(
            at="7", repeat="daily", message="standup"))
        self.assertEqual(data["repeat"], "daily")
        rows = self.sched.get_all_reminders()
        self.assertTrue(rows[0]["repeat"])
        self.assertEqual(rows[0]["repeat_kind"], "daily")

    def test_trigger_only_stores_the_trigger(self):
        data = self._ok(p21.set_timer_handler(
            message="call her back", trigger_from="mom"))
        self.assertIn("when mom calls", data["message"])
        rows = self.sched.get_all_reminders()
        self.assertEqual(rows[0]["trigger"],
                         {"kind": "call", "from": "mom"})

    def test_trigger_with_time_forces_scheduler(self):
        future = self.now + datetime.timedelta(hours=2)
        data = self._ok(p21.set_timer_handler(
            at=future.strftime("%H:%M"), message="ring mom",
            trigger_from="mom"))
        self.assertEqual(data["trigger"], {"kind": "call", "from": "mom"})
        self.assertEqual(len(self.alarms.list()), 0)
        self.assertEqual(len(self.sched.get_all_reminders()), 1)

    def test_past_time_refuses(self):
        past = self.now - datetime.timedelta(hours=1)
        out = p21.set_timer_handler(at=past.strftime("%H:%M"),
                                    date="today")
        self.assertFalse(json.loads(out)["ok"])
        self.assertIn("already passed", json.loads(out)["message"])


class TestListSnoozeDismissCancel(_TimerStores):
    def _ringing_alarm(self, label="wake up", minutes_ago=60):
        fire_at = self.now - datetime.timedelta(minutes=minutes_ago)
        alarm = self.alarms.add(label, fire_at, label)
        self.alarms.tick(self.now)
        return alarm

    def test_list_shows_timers_alarms_and_triggers(self):
        p21.set_timer_handler(duration_minutes=20, message="pasta")
        p21.set_timer_handler(message="call her back",
                              trigger_from="mom")
        future = self.now + datetime.timedelta(hours=2)
        p21.set_timer_handler(at=future.strftime("%H:%M"),
                              message="wake up")
        out = p21.list_timers_handler()
        self.assertIn("pasta", out)
        self.assertIn("when mom calls", out)
        self.assertIn("Alarm: wake up", out)

    def test_snooze_by_label(self):
        self._ringing_alarm()
        data = self._ok(p21.snooze_alarm_handler(alarm_id="wake up"))
        self.assertIn("Snoozed 'wake up' for 10 minutes", data["message"])
        pending = self.alarms.list(status="pending")
        self.assertEqual(len(pending), 1)

    def test_snooze_no_ringing_alarm(self):
        out = p21.snooze_alarm_handler()
        self.assertIn("No alarm is ringing", json.loads(out)["message"])

    def test_snooze_two_ringing_asks_which(self):
        self._ringing_alarm("wake up")
        self._ringing_alarm("second alarm")
        out = p21.snooze_alarm_handler()
        self.assertIn("More than one alarm is ringing",
                      json.loads(out)["message"])

    def test_dismiss_by_label(self):
        self._ringing_alarm()
        data = self._ok(p21.dismiss_alarm_handler(alarm_id="wake up"))
        self.assertIn("Dismissed 'wake up'", data["message"])
        self.assertEqual(self.alarms.list(status="dismissed").__len__(), 1)

    def test_missed_alarm_lists_as_missed(self):
        self._ringing_alarm()
        missed = self.alarms.check_missed(self.now)
        self.assertEqual(len(missed), 0)  # already fired by tick
        alarm = self.alarms.add(
            "late one", self.now - datetime.timedelta(hours=2), "")
        missed = self.alarms.check_missed(self.now)
        self.assertEqual(len(missed), 1)
        self.assertIn("missed", p21.list_timers_handler())

    def test_cancel_timer_and_alarm(self):
        p21.set_timer_handler(duration_minutes=20, message="pasta")
        data = self._ok(p21.cancel_timer_handler(label="pasta"))
        self.assertIn("Cancelled 'pasta'", data["message"])
        self.assertEqual(self.sched.get_all_reminders(), [])
        future = self.now + datetime.timedelta(hours=2)
        p21.set_timer_handler(at=future.strftime("%H:%M"),
                              message="wake up")
        data = self._ok(p21.cancel_timer_handler(label="wake up"))
        self.assertIn("Cancelled the alarm", data["message"])

    def test_cancel_unknown_names_what_is_waiting(self):
        p21.set_timer_handler(duration_minutes=20, message="pasta")
        out = p21.cancel_timer_handler(label="nope")
        self.assertIn("Nothing waiting is called 'nope'",
                      json.loads(out)["message"])
        self.assertIn("pasta", json.loads(out)["message"])


if __name__ == "__main__":
    unittest.main()
