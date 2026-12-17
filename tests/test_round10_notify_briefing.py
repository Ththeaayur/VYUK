import datetime
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

from core import morning_briefing as mb
from core import scheduled_agents as sa
from core.daily_alarms import AlarmStore
from core.daily_helpers import local_zoneinfo
from core.daily_quiet import QuietHours, can_notify, can_speak
from core.google_services_calendar import _local_day_window
from core.scheduler import ProactiveScheduler

IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
NOW = datetime.datetime(2026, 12, 5, 7, 30, tzinfo=IST)


class FakeSettings:
    def __init__(self):
        self.store = {}

    def value(self, key, default=None):
        return self.store.get(key, default)

    def setValue(self, key, value):
        self.store[key] = value

    def remove(self, key):
        self.store.pop(key, None)

    def sync(self):
        pass

    def fileName(self):
        return ""


class QuietBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "daily.json")
        self.quiet = QuietHours(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_wrap_window_boundary_minutes(self):
        self.quiet.set_window("22:00", "07:00")
        self.assertFalse(self.quiet.is_quiet(datetime.time(21, 59, 59)))
        self.assertTrue(self.quiet.is_quiet(datetime.time(22, 0)))
        self.assertTrue(self.quiet.is_quiet(datetime.time(0, 0)))
        self.assertTrue(self.quiet.is_quiet(datetime.time(6, 59, 59)))
        self.assertFalse(self.quiet.is_quiet(datetime.time(7, 0)))

    def test_same_day_window_boundary_minutes(self):
        self.quiet.set_window("13:00", "14:00")
        self.assertFalse(self.quiet.is_quiet(datetime.time(12, 59, 59)))
        self.assertTrue(self.quiet.is_quiet(datetime.time(13, 0)))
        self.assertTrue(self.quiet.is_quiet(datetime.time(13, 59, 59)))
        self.assertFalse(self.quiet.is_quiet(datetime.time(14, 0)))

    def test_equal_window_is_all_day_quiet_never_never(self):
        self.quiet.set_window("22:00", "22:00")
        for moment in (datetime.time(22, 0), datetime.time(3, 0),
                       datetime.time(12, 0)):
            self.assertTrue(self.quiet.is_quiet(moment))
        self.assertFalse(can_speak(self.quiet, datetime.time(12, 0)))
        self.assertTrue(can_speak(self.quiet, datetime.time(12, 0),
                                   is_alarm=True))
        self.assertTrue(can_notify(self.quiet, datetime.time(12, 0),
                                   is_alarm=True))

    def test_aware_datetime_converted_to_local_wall(self):
        self.quiet.set_window("22:00", "07:00")
        local = datetime.datetime.now().astimezone()
        quiet_local = local.replace(hour=23, minute=0, second=0,
                                    microsecond=0)
        as_utc = quiet_local.astimezone(datetime.timezone.utc)
        self.assertTrue(self.quiet.is_quiet(as_utc))
        loud_local = local.replace(hour=12, minute=0, second=0,
                                   microsecond=0)
        self.assertFalse(self.quiet.is_quiet(
            loud_local.astimezone(datetime.timezone.utc)))

    def test_window_normalized_to_what_gate_enforces(self):
        window = self.quiet.set_window("7:00:45", "22:00:30")
        self.assertEqual(window, {"start": "07:00", "end": "22:00"})
        self.assertEqual(self.quiet.window(), window)


class AlarmStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.tmp.name) / "daily.json")
        self.store = AlarmStore(self.path)
        self.now = datetime.datetime(2026, 12, 16, 7, 0)

    def tearDown(self):
        self.tmp.cleanup()

    def test_aware_fire_at_never_raises_in_tick(self):
        aware = (self.now - datetime.timedelta(minutes=1)).replace(
            tzinfo=datetime.timezone.utc)
        alarm = self.store.add("wake", aware)
        self.assertEqual(alarm.fire_at, aware)
        due = self.store.tick(self.now.replace(
            tzinfo=datetime.timezone.utc) + datetime.timedelta(hours=12))
        self.assertEqual([a.id for a in due], [alarm.id])
        self.assertEqual(self.store.tick(self.now), [])

    def test_snooze_pending_pushes_later_never_earlier(self):
        alarm = self.store.add(
            "later", self.now + datetime.timedelta(hours=2))
        snoozed = self.store.snooze(alarm.id, minutes=10, now=self.now)
        self.assertEqual(
            snoozed.fire_at,
            (self.now + datetime.timedelta(hours=2, minutes=10)).astimezone())
        self.assertEqual(snoozed.status, "pending")

    def test_snooze_fired_and_missed_from_now(self):
        alarm = self.store.add(
            "wake", self.now - datetime.timedelta(minutes=5))
        self.store.tick(self.now)
        snoozed = self.store.snooze(alarm.id, minutes=10, now=self.now)
        self.assertEqual(
            snoozed.fire_at,
            (self.now + datetime.timedelta(minutes=10)).astimezone())
        again = self.store.snooze(alarm.id, minutes=10, now=self.now)
        self.assertEqual(
            again.fire_at,
            (self.now + datetime.timedelta(minutes=20)).astimezone())

    def test_finished_alarms_pruned_missed_kept(self):
        old = self.now - datetime.timedelta(days=40)
        fired = self.store.add("old fired", old)
        self.store.tick(old + datetime.timedelta(minutes=1))
        missed = self.store.add("old missed", old)
        self.store.check_missed(self.now)
        self.store.tick(self.now)
        remaining = {a.id: a.status for a in self.store.list()}
        self.assertNotIn(fired.id, remaining)
        self.assertEqual(remaining.get(missed.id), "missed")

    def test_clock_jump_backward_never_refires_alarm(self):
        alarm = self.store.add("wake", self.now)
        self.assertEqual(len(self.store.tick(self.now)), 1)
        self.assertEqual(
            self.store.tick(self.now - datetime.timedelta(hours=2)), [])
        self.assertEqual(
            self.store.tick(self.now + datetime.timedelta(hours=1)), [])
        self.assertEqual(self.store.get(alarm.id).status, "fired")

    def test_check_missed_grace_leaves_recent_pending(self):
        recent = self.store.add(
            "recent", self.now - datetime.timedelta(minutes=5))
        stale = self.store.add(
            "stale", self.now - datetime.timedelta(hours=2))
        missed = self.store.check_missed(
            self.now, grace=datetime.timedelta(minutes=30))
        self.assertEqual([a.id for a in missed], [stale.id])
        due = self.store.tick(self.now)
        self.assertEqual([a.id for a in due], [recent.id])


class DailyTickTests(unittest.TestCase):
    def setUp(self):
        from core import w7_wiring_daily as wd
        self.wd = wd
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        wd.reset_daily_state()
        wd.configure_daily_store(str(self.dir / "daily.json"))
        self.now = datetime.datetime(2026, 12, 16, 7, 0)

    def tearDown(self):
        self.wd.configure_daily_store(None)
        self.wd.reset_daily_state()
        self.tmp.cleanup()

    def test_startup_recent_alarm_fires_late_disclosed(self):
        self.wd.add_daily_alarm(
            "wake", self.now - datetime.timedelta(seconds=30))
        report = self.wd.daily_tick(self.now)
        self.assertEqual(len(report["fired"]), 1)
        self.assertEqual(report["fired"][0]["late_by_seconds"], 30)
        self.assertEqual(report["missed"], [])
        again = self.wd.daily_tick(self.now)
        self.assertEqual(again["fired"], [])

    def test_startup_stale_alarm_missed_not_fired(self):
        self.wd.add_daily_alarm(
            "wake", self.now - datetime.timedelta(hours=3))
        report = self.wd.daily_tick(self.now)
        self.assertEqual(report["fired"], [])
        self.assertEqual(len(report["missed"]), 1)

    def test_sleep_late_fire_discloses_lateness(self):
        self.wd.daily_tick(self.now)
        self.wd.add_daily_alarm(
            "wake", self.now + datetime.timedelta(minutes=10))
        report = self.wd.daily_tick(
            self.now + datetime.timedelta(hours=3))
        self.assertEqual(len(report["fired"]), 1)
        self.assertEqual(report["fired"][0]["late_by_seconds"],
                         2 * 3600 + 50 * 60)

    def test_startup_pass_runs_per_store(self):
        self.wd.daily_tick(self.now)
        other = str(self.dir / "other.json")
        self.wd.add_daily_alarm(
            "stale", self.now - datetime.timedelta(hours=3),
            store_path=other)
        report = self.wd.daily_tick(self.now, store_path=other)
        self.assertEqual(report["fired"], [])
        self.assertEqual(len(report["missed"]), 1)


class SchedulerLateAndDstTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_late_fire_discloses_due_time(self):
        store = self.dir / "sched.json"
        fire = datetime.datetime.now(datetime.timezone.utc) \
            - datetime.timedelta(hours=20)
        store.write_text(json.dumps({
            "version": 1,
            "reminders": [{"label": "rent", "message": "pay rent",
                           "repeat": False, "repeat_kind": None,
                           "kind": "reminder", "trigger": None,
                           "fire_at": fire.isoformat()}],
            "fired_history": [], "missed_history": []}))
        sched = ProactiveScheduler(store_path=store)
        got = []
        sched.on_trigger = lambda label, msg: got.append(msg)
        sched._load_and_apply_policy(
            datetime.datetime.now(datetime.timezone.utc))
        sched._tick()
        self.assertEqual(len(got), 1)
        self.assertIn("pay rent", got[0])
        self.assertIn("fired late", got[0])
        sched._tick()
        self.assertEqual(len(got), 1)

    def test_on_time_fire_message_unchanged(self):
        sched = ProactiveScheduler(store_path=self.dir / "s2.json",
                                   tz=ZoneInfo("Asia/Kolkata"))
        base = datetime.datetime.now(ZoneInfo("Asia/Kolkata")) \
            + datetime.timedelta(minutes=10)
        sched.add_reminder("soon", base, "stand up")
        got = []
        sched.on_trigger = lambda label, msg: got.append(msg)
        sched._tick(base.astimezone(datetime.timezone.utc)
                    + datetime.timedelta(seconds=30))
        self.assertEqual(got, ["stand up"])

    def test_daily_repeat_holds_wall_time_across_dst(self):
        zone = ZoneInfo("America/New_York")
        sched = ProactiveScheduler(store_path=self.dir / "s3.json",
                                   tz=zone)
        first = datetime.datetime(2027, 3, 13, 8, 0, tzinfo=zone)
        sched.add_reminder("daily8", first, "standup", repeat=True)
        sched.on_trigger = lambda label, msg: None
        sched._tick(first.astimezone(datetime.timezone.utc)
                    + datetime.timedelta(minutes=1))
        row = sched.get_all_reminders()[0]
        self.assertEqual(row["fire_at"], "2027-03-14 08:00")

    def test_clock_jump_backward_never_refires(self):
        sched = ProactiveScheduler(store_path=self.dir / "s4.json",
                                   tz=ZoneInfo("Asia/Kolkata"))
        base = datetime.datetime.now(ZoneInfo("Asia/Kolkata")) \
            + datetime.timedelta(minutes=10)
        sched.add_reminder("once", base, "stand up", repeat=True)
        got = []
        sched.on_trigger = lambda label, msg: got.append(msg)
        sched._tick(base.astimezone(datetime.timezone.utc))
        self.assertEqual(len(got), 1)
        sched._tick(base.astimezone(datetime.timezone.utc)
                    - datetime.timedelta(hours=2))
        sched._tick(base.astimezone(datetime.timezone.utc)
                    + datetime.timedelta(hours=1))
        self.assertEqual(len(got), 1)

    def test_local_zoneinfo_honours_tz_env(self):
        old = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        try:
            zone = local_zoneinfo()
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
        self.assertEqual(str(zone), "America/New_York")

    def test_local_day_window_dst_lengths(self):
        zone = ZoneInfo("America/New_York")
        old = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        try:
            spring = datetime.datetime(2027, 3, 14, 12, 0, tzinfo=zone)
            start, end = _local_day_window(spring)
            self.assertEqual(end.timestamp() - start.timestamp(), 23 * 3600)
            fall = datetime.datetime(2027, 11, 7, 12, 0, tzinfo=zone)
            start, end = _local_day_window(fall)
            self.assertEqual(end.timestamp() - start.timestamp(), 25 * 3600)
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old


class BriefingContentTests(unittest.TestCase):
    def _event(self, title, start, end):
        return {"summary": title,
                "start": {"dateTime": "2026-12-05T%s:00+05:30" % start},
                "end": {"dateTime": "2026-12-05T%s:00+05:30" % end}}

    def test_nested_overlap_invents_no_free_block(self):
        old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Kolkata"
        time.tzset()
        try:
            text = mb.render_morning_briefing(
                NOW,
                [self._event("Long", "09:00", "12:00"),
                 self._event("Nested", "10:00", "11:00"),
                 self._event("Later", "11:30", "12:30"),
                 self._event("After", "14:00", "15:00")],
                {"complete": True})
        finally:
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()
        self.assertNotIn("Free 11:00", text)
        self.assertIn("Free 12:30–14:00.", text)
        self.assertIn("Overlaps: 'Nested'", text)
        self.assertIn("Overlaps: 'Later'", text)

    def test_due_section_names_message_not_internal_label(self):
        files = mb.collect_files_due_section(
            now=NOW,
            reminders_fn=lambda: ([{"label": "reminder_093015",
                                    "message": "call mom",
                                    "fire_at": "2026-12-05 09:30"}], None))
        self.assertEqual(files["due"][0]["label"], "call mom")


class BriefingCatchupTests(unittest.TestCase):
    def setUp(self):
        self.old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Kolkata"
        time.tzset()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.warnings_path = self.dir / "meeting_warnings.json"
        self.activity_path = self.dir / "activity.log"
        self.quiet_path = self.dir / "daily.json"
        self.settings = FakeSettings()
        self.settings.setValue("presence/briefing_enabled", True)
        self.settings.setValue("presence/briefing_time", "07:30")
        self._old_data_dir = sa._DATA_DIR
        sa._DATA_DIR = self.dir
        self.spoken = []

    def tearDown(self):
        sa._DATA_DIR = self._old_data_dir
        self.tmp.cleanup()
        if self.old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old_tz
        time.tzset()

    def _speak(self, text):
        self.spoken.append(text)
        return {"ok": True, "reason": ""}

    def _fire(self, **kw):
        kw.setdefault("now", NOW)
        kw.setdefault("presence_fn", lambda: True)
        kw.setdefault("speak_fn", self._speak)
        kw.setdefault("briefing_fn",
                      lambda catchup=None: "BRIEFING TEXT")
        kw.setdefault("settings", self.settings)
        kw.setdefault("activity_path", self.activity_path)
        kw.setdefault("quiet_store_path", self.quiet_path)
        kw.setdefault("on_call_fn", lambda: False)
        kw.setdefault("warnings_path", self.warnings_path)
        return mb.fire_morning_briefing(**kw)

    def test_sleep_across_minute_speaks_late_once(self):
        out = self._fire(now=NOW + datetime.timedelta(hours=2))
        self.assertEqual(out["outcome"], "spoken")
        self.assertEqual(out["late_minutes"], 120)
        again = self._fire(now=NOW + datetime.timedelta(hours=2,
                                                        minutes=1))
        self.assertEqual(again["outcome"], "already_heard")
        self.assertEqual(len(self.spoken), 1)

    def test_past_window_stored_missed_once_never_spoken(self):
        out = self._fire(now=NOW + datetime.timedelta(hours=8))
        self.assertEqual(out["outcome"], "missed")
        self.assertTrue(out["stored"])
        self.assertEqual(self.spoken, [])
        self.assertIsNotNone(sa.load_last_digest())
        again = self._fire(now=NOW + datetime.timedelta(hours=9))
        self.assertEqual(again["outcome"], "not_time")
        feed = self.activity_path.read_text(encoding="utf-8")
        self.assertEqual(feed.count("morning_briefing | missed"), 1)

    def test_withheld_retries_store_once_then_speak(self):
        out = self._fire(presence_fn=lambda: False)
        self.assertEqual(out["outcome"], "no_presence")
        self.assertTrue(out["stored"])
        retry = self._fire(now=NOW + datetime.timedelta(minutes=30),
                           presence_fn=lambda: False)
        self.assertEqual(retry["outcome"], "no_presence")
        self.assertFalse(retry["stored"])
        self.assertTrue(retry["already_stored"])
        feed = self.activity_path.read_text(encoding="utf-8")
        self.assertEqual(feed.count("stored_unspoken"), 1)
        out = self._fire(now=NOW + datetime.timedelta(hours=1))
        self.assertEqual(out["outcome"], "spoken")
        self.assertEqual(len(self.spoken), 1)

    def test_quiet_at_target_speaks_after_quiet_ends(self):
        from core import w7_wiring_daily as wd
        wd.set_quiet_window("07:00", "08:00",
                            store_path=str(self.quiet_path))
        out = self._fire()
        self.assertEqual(out["outcome"], "quiet")
        self.assertEqual(self.spoken, [])
        out = self._fire(now=NOW + datetime.timedelta(minutes=45))
        self.assertEqual(out["outcome"], "spoken")
        self.assertEqual(out["late_minutes"], 45)

    def test_briefing_time_shape_heals(self):
        self.settings.setValue("presence/briefing_time", "7:30")
        self.assertEqual(self._fire()["outcome"], "spoken")

    def test_garbage_briefing_time_falls_back_to_default(self):
        self.settings.setValue("presence/briefing_time", "banana")
        self.assertEqual(self._fire()["outcome"], "spoken")


class MeetingWarningGateTests(unittest.TestCase):
    def setUp(self):
        self.old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Kolkata"
        time.tzset()
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.warnings_path = self.dir / "meeting_warnings.json"
        self.activity_path = self.dir / "activity.log"
        self.quiet_path = self.dir / "daily.json"
        self.spoken = []

    def tearDown(self):
        self.tmp.cleanup()
        if self.old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old_tz
        time.tzset()

    def _speak(self, text):
        self.spoken.append(text)
        return {"ok": True, "reason": ""}

    def _event(self, start, event_id="evt-1", title="Standup"):
        return {"id": event_id, "summary": title,
                "start": {"dateTime": start.isoformat()},
                "end": {"dateTime": (start + datetime.timedelta(
                    hours=1)).isoformat()}}

    def _warn(self, now, events, **kw):
        kw.setdefault("presence_fn", lambda: True)
        kw.setdefault("speak_fn", self._speak)
        kw.setdefault("state_path", self.warnings_path)
        kw.setdefault("activity_path", self.activity_path)
        kw.setdefault("quiet_store_path", str(self.quiet_path))
        return mb.check_meeting_warnings(
            now=now, calendar_fn=lambda: list(events), **kw)

    def test_quiet_hours_hold_warning_unmarked_then_fire(self):
        from core import w7_wiring_daily as wd
        wd.set_quiet_window("07:00", "07:35",
                            store_path=str(self.quiet_path))
        start = NOW + datetime.timedelta(minutes=10)
        out = self._warn(NOW, [self._event(start)])
        self.assertEqual(out["warned"], [])
        self.assertEqual(out["skipped_quiet"], 1)
        self.assertEqual(self.spoken, [])
        out = self._warn(NOW + datetime.timedelta(minutes=26),
                         [self._event(start)])
        self.assertEqual(out["warned"], [])
        self.assertEqual(out["missed"], ["Standup"])

    def test_quiet_ending_inside_lead_still_warns_once(self):
        from core import w7_wiring_daily as wd
        wd.set_quiet_window("07:00", "07:32",
                            store_path=str(self.quiet_path))
        start = NOW + datetime.timedelta(minutes=10)
        out = self._warn(NOW, [self._event(start)])
        self.assertEqual(out["skipped_quiet"], 1)
        out = self._warn(NOW + datetime.timedelta(minutes=3),
                         [self._event(start)])
        self.assertEqual(len(out["warned"]), 1)
        out = self._warn(NOW + datetime.timedelta(minutes=4),
                         [self._event(start)])
        self.assertEqual(out["warned"], [])
        self.assertEqual(len(self.spoken), 1)

    def test_speak_failure_rolls_back_claim(self):
        start = NOW + datetime.timedelta(minutes=10)
        out = self._warn(
            NOW, [self._event(start)],
            speak_fn=lambda text: {"ok": False, "reason": "down"})
        self.assertEqual(out["warned"], [])
        out = self._warn(NOW + datetime.timedelta(minutes=1),
                         [self._event(start)])
        self.assertEqual(len(out["warned"]), 1)

    def test_stale_missed_never_reported(self):
        self.warnings_path.write_text(json.dumps({
            "warned": {"2020-01-01": ["id:old"]},
            "missed": [{"key": "id:stale", "title": "Old meeting",
                        "start": "09:00", "date": "2020-01-01"}]}))
        self.assertIsNone(mb.take_missed_meetings(
            str(self.warnings_path), today=NOW.date()))
        state = json.loads(self.warnings_path.read_text())
        self.assertEqual(state["missed"], [])

    def test_yesterday_missed_still_reported_once(self):
        yesterday = (NOW.date() - datetime.timedelta(days=1)).isoformat()
        self.warnings_path.write_text(json.dumps({
            "warned": {},
            "missed": [{"key": "id:y", "title": "Retro",
                        "start": "16:00", "date": yesterday}]}))
        line = mb.take_missed_meetings(str(self.warnings_path),
                                       today=NOW.date())
        self.assertIn("Retro", line)
        self.assertIsNone(mb.take_missed_meetings(
            str(self.warnings_path), today=NOW.date()))

    def test_peek_does_not_consume(self):
        self.warnings_path.write_text(json.dumps({
            "warned": {},
            "missed": [{"key": "id:t", "title": "Retro",
                        "start": "16:00",
                        "date": NOW.date().isoformat()}]}))
        self.assertIn("Retro", mb.peek_missed_meetings(
            str(self.warnings_path), today=NOW.date()))
        self.assertIn("Retro", mb.take_missed_meetings(
            str(self.warnings_path), today=NOW.date()))


if __name__ == "__main__":
    unittest.main()
