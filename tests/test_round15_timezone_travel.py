import datetime
import json
import os
import tempfile
import unittest
from zoneinfo import ZoneInfo

from core import morning_briefing as mb
from core.brain.planner_routines import next_run
from core.daily_alarms import AlarmStore
from core.daily_quiet import QuietHours
from core.scheduler import ProactiveScheduler
import core.scheduler as scheduler_mod

UTC = datetime.timezone.utc
IST = ZoneInfo("Asia/Kolkata")
LONDON = ZoneInfo("Europe/London")
TOKYO = ZoneInfo("Asia/Tokyo")
LA = ZoneInfo("America/Los_Angeles")
NY = ZoneInfo("America/New_York")


class SchedulerZoneTravelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "reminders.json")
        self.now = [datetime.datetime(2026, 12, 17, 14, 30, tzinfo=UTC)]

    def _scheduler(self, **kw):
        return ProactiveScheduler(
            store_path=self.path, now_fn=lambda: self.now[0], **kw)

    def test_zone_change_after_construction_is_picked_up(self):
        zone = [IST]
        original = scheduler_mod._default_tz
        scheduler_mod._default_tz = lambda: zone[0]
        self.addCleanup(setattr, scheduler_mod, "_default_tz", original)
        sched = self._scheduler()
        sched.add_reminder("a", datetime.datetime(2026, 12, 18, 9, 0), "hi")
        zone[0] = LONDON
        sched.add_reminder("b", datetime.datetime(2026, 12, 18, 9, 0), "hi")
        rows = {r["label"]: r for r in sched.get_all_reminders()}
        self.assertEqual(rows["b"]["fire_at"], "2026-12-18 09:00")
        self.assertEqual(rows["a"]["fire_at"], "2026-12-18 03:30")

    def test_pinned_zone_never_moves(self):
        sched = self._scheduler(tz=IST)
        sched.add_reminder("a", datetime.datetime(2026, 12, 18, 9, 0), "hi")
        self.assertEqual(
            sched.get_all_reminders()[0]["fire_at"], "2026-12-18 09:00")

    def test_daily_anchor_keeps_wall_time_in_new_zone(self):
        zone = [IST]
        original = scheduler_mod._default_tz
        scheduler_mod._default_tz = lambda: zone[0]
        self.addCleanup(setattr, scheduler_mod, "_default_tz", original)
        sched = self._scheduler()
        sched.add_reminder("standup", datetime.datetime(2026, 12, 18, 8, 0),
                           "standup", repeat=True)
        zone[0] = LONDON
        fired = []
        sched.on_trigger = lambda label, msg: fired.append((label, msg))
        sched._tick(datetime.datetime(2026, 12, 18, 2, 30, tzinfo=UTC))
        self.assertEqual(len(fired), 1)
        self.assertEqual(
            sched.get_all_reminders()[0]["fire_at"], "2026-12-18 08:00")

    def test_clock_jump_forward_fires_once_late_disclosed(self):
        sched = self._scheduler(tz=IST)
        sched.add_reminder("once", datetime.datetime(2026, 12, 17, 21, 0),
                           "call mum")
        fired = []
        sched.on_trigger = lambda label, msg: fired.append(msg)
        sched._tick(datetime.datetime(2026, 12, 20, 0, 0, tzinfo=UTC))
        sched._tick(datetime.datetime(2026, 12, 20, 1, 0, tzinfo=UTC))
        self.assertEqual(len(fired), 1)
        self.assertIn("fired late", fired[0])

    def test_clock_jump_back_never_refires(self):
        sched = self._scheduler(tz=IST)
        sched.add_reminder("once", datetime.datetime(2026, 12, 17, 21, 0),
                           "call mum")
        fired = []
        sched.on_trigger = lambda label, msg: fired.append(msg)
        sched._tick(datetime.datetime(2026, 12, 17, 15, 30, tzinfo=UTC))
        sched._tick(datetime.datetime(2026, 12, 17, 10, 0, tzinfo=UTC))
        sched._tick(datetime.datetime(2026, 12, 17, 16, 0, tzinfo=UTC))
        self.assertEqual(len(fired), 1)

    def test_dst_spring_forward_daily_stays_wall(self):
        sched = ProactiveScheduler(
            store_path=self.path, tz=NY,
            now_fn=lambda: datetime.datetime(2026, 3, 7, 12, 0, tzinfo=UTC))
        sched.add_reminder("d", datetime.datetime(2026, 3, 7, 8, 0),
                           "d", repeat=True)
        sched.on_trigger = lambda label, msg: None
        sched._tick(datetime.datetime(2026, 3, 7, 13, 0, tzinfo=UTC))
        self.assertEqual(
            sched.get_all_reminders()[0]["fire_at"], "2026-03-08 08:00")
        sched._tick(datetime.datetime(2026, 3, 8, 12, 0, tzinfo=UTC))
        self.assertEqual(
            sched.get_all_reminders()[0]["fire_at"], "2026-03-09 08:00")

    def test_dst_fall_back_nonexistent_and_ambiguous(self):
        sched = ProactiveScheduler(
            store_path=self.path, tz=NY,
            now_fn=lambda: datetime.datetime(2026, 10, 31, 12, 0, tzinfo=UTC))
        sched.add_reminder("amb", datetime.datetime(2026, 11, 1, 1, 30), "a")
        epoch = sched.get_all_reminders_with_epoch()[0]["fire_at_epoch"]
        first = datetime.datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=0)
        self.assertEqual(epoch, first.timestamp())


class RoutineTravelTests(unittest.TestCase):
    def test_daily_clock_back_no_second_fire(self):
        routine = {"schedule": {"kind": "daily", "time": "08:00"}}
        due = next_run(routine, datetime.datetime(2026, 12, 17, 7, 0),
                       datetime.datetime(2026, 12, 17, 8, 0))
        self.assertEqual(due, datetime.datetime(2026, 12, 18, 8, 0))

    def test_daily_normal_morning_still_due_today(self):
        routine = {"schedule": {"kind": "daily", "time": "08:00"}}
        due = next_run(routine, datetime.datetime(2026, 12, 17, 7, 0),
                       datetime.datetime(2026, 12, 16, 8, 0))
        self.assertEqual(due, datetime.datetime(2026, 12, 17, 8, 0))

    def test_interval_aware_last_run_is_absolute(self):
        routine = {"schedule": {"kind": "interval", "minutes": 60}}
        last = datetime.datetime(2026, 12, 17, 10, 0, tzinfo=IST)
        due = next_run(routine, datetime.datetime(2026, 12, 17, 5, 0), last)
        self.assertEqual(due.astimezone(UTC),
                         datetime.datetime(2026, 12, 17, 5, 30, tzinfo=UTC))

    def test_once_after_east_travel_due_immediately(self):
        routine = {"schedule": {"kind": "once", "at": "2026-12-18 09:00"}}
        due = next_run(routine, datetime.datetime(2026, 12, 18, 10, 0), None)
        self.assertEqual(due, datetime.datetime(2026, 12, 18, 9, 0))


class AlarmInstantTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "daily.json")

    def test_aware_alarm_keeps_instant(self):
        store = AlarmStore(self.path)
        alarm = store.add("wake", datetime.datetime(2026, 12, 18, 9, 0,
                                                    tzinfo=IST))
        self.assertEqual(alarm.fire_at.astimezone(UTC),
                         datetime.datetime(2026, 12, 18, 3, 30, tzinfo=UTC))
        fired = store.tick(datetime.datetime(2026, 12, 18, 4, 0, tzinfo=UTC))
        self.assertEqual([a.label for a in fired], ["wake"])

    def test_alarm_not_moved_by_zone_change(self):
        store = AlarmStore(self.path)
        store.add("wake", datetime.datetime(2026, 12, 18, 9, 0, tzinfo=IST))
        early = store.tick(datetime.datetime(2026, 12, 18, 3, 0, tzinfo=UTC))
        self.assertEqual(early, [])
        rows = json.load(open(self.path))["alarms"]
        self.assertIn("+05:30", rows[0]["fire_at"])

    def test_legacy_naive_alarm_reads_as_local_wall(self):
        with open(self.path, "w") as fh:
            json.dump({"alarms": [{
                "id": "x", "label": "old",
                "fire_at": "2026-12-18T09:00:00", "message": "",
                "kind": "alarm", "status": "pending",
                "fired_at": None, "snoozed_from": None}]}, fh)
        store = AlarmStore(self.path)
        alarm = store.list()[0]
        self.assertEqual(alarm.fire_at.replace(tzinfo=None),
                         datetime.datetime(2026, 12, 18, 9, 0))
        self.assertIsNotNone(alarm.fire_at.tzinfo)

    def test_snooze_is_absolute_minutes(self):
        store = AlarmStore(self.path)
        alarm = store.add("wake", datetime.datetime(2026, 12, 18, 9, 0,
                                                    tzinfo=IST))
        store.tick(datetime.datetime(2026, 12, 18, 3, 30, tzinfo=UTC))
        snoozed = store.snooze(
            alarm.id, 10,
            now=datetime.datetime(2026, 12, 18, 3, 35, tzinfo=UTC))
        self.assertEqual(snoozed.fire_at.astimezone(UTC),
                         datetime.datetime(2026, 12, 18, 3, 45, tzinfo=UTC))


class BriefingDateLineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _settings(self):
        from PySide6.QtCore import QSettings
        return QSettings(os.path.join(self.tmp.name, "s.ini"),
                         QSettings.Format.IniFormat)

    def test_repeated_date_in_new_zone_is_new_morning(self):
        settings = self._settings()
        tokyo = datetime.datetime(2026, 12, 17, 7, 30, tzinfo=TOKYO)
        ok, _ = mb.claim_briefing_day(tokyo.date(), settings=settings,
                                      moment=tokyo)
        self.assertTrue(ok)
        self.assertTrue(mb.briefing_claimed_today(
            tokyo.date(), settings=settings, moment=tokyo))
        la = datetime.datetime(2026, 12, 17, 7, 30, tzinfo=LA)
        self.assertFalse(mb.briefing_claimed_today(
            la.date(), settings=settings, moment=la))

    def test_legacy_plain_date_claim_still_counts(self):
        from core.config_spec import qsettings_set
        settings = self._settings()
        qsettings_set("presence/briefing_last_date", "2026-12-17",
                      settings=settings)
        la = datetime.datetime(2026, 12, 17, 7, 30, tzinfo=LA)
        self.assertTrue(mb.briefing_claimed_today(
            la.date(), settings=settings, moment=la))

    def test_ceiling_ignores_other_zone_briefing(self):
        path = os.path.join(self.tmp.name, "activity.log")
        with open(path, "w") as fh:
            fh.write("2026-12-17T07:30:00 | morning_briefing | spoken"
                     " — trigger 07:30, claim 2026-12-17@Asia/Tokyo\n")
        la = datetime.datetime(2026, 12, 17, 7, 30, tzinfo=LA)
        counts = mb.count_proactive_speaks_today(now=la, activity_path=path)
        self.assertEqual(counts["briefing"], 0)
        tokyo = datetime.datetime(2026, 12, 17, 8, 0, tzinfo=TOKYO)
        counts = mb.count_proactive_speaks_today(now=tokyo,
                                                 activity_path=path)
        self.assertEqual(counts["briefing"], 1)


class QuietAndCapPinTests(unittest.TestCase):
    def test_quiet_window_is_local_wall_after_travel(self):
        with tempfile.TemporaryDirectory() as tmp:
            quiet = QuietHours(os.path.join(tmp, "daily.json"))
            quiet.set_window("22:00", "07:00")
            self.assertTrue(quiet.is_quiet(datetime.time(23, 30)))
            self.assertFalse(quiet.is_quiet(datetime.time(12, 0)))

    def test_cap_day_is_pacific_not_local(self):
        from core.cost_ledger import _pacific_today
        moment = datetime.datetime(2026, 12, 17, 20, 0, tzinfo=IST)
        self.assertEqual(_pacific_today(moment), "2026-12-17")
        moment = datetime.datetime(2026, 12, 18, 8, 0, tzinfo=IST)
        self.assertEqual(_pacific_today(moment), "2026-12-17")


if __name__ == "__main__":
    unittest.main()
