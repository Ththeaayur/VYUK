"""Phase 14 (14d) — proactive daily briefing.

D-RET-1 answered D1-A (owner, 2026-12-05 17:32 IST): Gmail +
Calendar + files + browser. The briefing covers meetings +
email triage + files due + browser tabs; one proactive speak
per morning + one per meeting + one daily nudge (C-14d-2);
presence-gated, claim-then-speak, quiet-hours respected, and a
failed section disclosed, never smoothed over (C-14d-3).

Budgets (§4e, ESTIMATE): briefing fire p50 <= 5 s, meeting
warning <= 2 s after its scheduled minute, presence check
<= 1 s. The timings asserted here are local fake-source
timings (no network, no real Gmail) — the field check replaces
them with measured Windows numbers.
"""

import datetime
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from core import morning_briefing as mb
from core import scheduled_agents as sa


class FakeSettings:
    """Dict-backed QSettings double: value / setValue / remove /
    sync / fileName — the shapes qsettings_get/set consult.
    No status() (the config_spec doubles precedent: no status
    means nothing to report) and fileName "" (nothing on disk
    to be corrupt)."""

    def __init__(self):
        self.store = {}

    def value(self, key, default=None):
        return self.store.get(key, default)

    def setValue(self, key, value):
        self.store[key] = value

    def remove(self, key):
        self.store.pop(key, None)

    def contains(self, key):
        return key in self.store

    def sync(self):
        return None

    def fileName(self):
        return ""


def _speak_ok(text):
    return {"ok": True, "reason": ""}


def _speak_fail(text):
    return {"ok": False, "reason": "speaker down"}


def _event(summary, start, event_id="evt-1"):
    return {"id": event_id, "summary": summary,
            "start": {"dateTime": start.isoformat()},
            "end": {"dateTime": (start + datetime.timedelta(hours=1)).isoformat()}}


_TRIAGE_OK = {"ok": True, "unread": 3,
              "needs_reply": [{"sender": "Alice", "subject": "Secret subject A"},
                              {"sender": "Bob", "subject": "Secret subject B"}],
              "fyi": [{"sender": "Carol", "subject": "FYI subject"}],
              "snoozed": []}

_TRIAGE_FAIL = {"ok": False,
                "error": "Couldn't read your mail just now (boom)."}

_NOW = datetime.datetime(2026, 12, 5, 7, 30,
                         tzinfo=datetime.timezone(
                             datetime.timedelta(hours=5, minutes=30)))


class _BriefingCase(unittest.TestCase):
    def setUp(self):
        # The product renders event times in the machine's local
        # zone (the owner's PC is Asia/Kolkata); this VM is UTC,
        # so pin the process zone for the warning-time assertions.
        self._old_tz = os.environ.get("TZ")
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
        # The digest store (load_last_digest / _store_digest) reads
        # the module-global data dir — point it at the temp dir.
        self._old_data_dir = sa._DATA_DIR
        sa._DATA_DIR = self.dir
        self.spoken = []

    def tearDown(self):
        sa._DATA_DIR = self._old_data_dir
        self.tmp.cleanup()
        if self._old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._old_tz
        time.tzset()

    def _speak(self, text):
        self.spoken.append(text)
        return {"ok": True, "reason": ""}

    def _fire(self, **kw):
        kw.setdefault("now", _NOW)
        kw.setdefault("presence_fn", lambda: True)
        kw.setdefault("speak_fn", self._speak)
        kw.setdefault("briefing_fn", lambda catchup=None: "BRIEFING TEXT"
                      + (("\nWhile you were away: %s" % catchup)
                         if catchup else ""))
        kw.setdefault("settings", self.settings)
        kw.setdefault("activity_path", self.activity_path)
        kw.setdefault("quiet_store_path", self.quiet_path)
        kw.setdefault("on_call_fn", lambda: False)
        kw.setdefault("warnings_path", self.warnings_path)
        return mb.fire_morning_briefing(**kw)

    def _activity_text(self):
        try:
            return self.activity_path.read_text(encoding="utf-8")
        except OSError:
            return ""


class TestSurfacesAndRender(_BriefingCase):
    def test_daily_job_surfaces_are_d1a(self):
        self.assertEqual(mb.daily_job_surfaces(),
                         ("gmail", "calendar", "files", "browser"))
        self.assertEqual(mb.MEETING_WARNING_LEAD_MINUTES, 10)

    def test_email_section_names_senders_not_subjects(self):
        section = mb.collect_email_section(
            triage_fn=lambda: dict(_TRIAGE_OK))
        text = mb.render_morning_briefing(
            _NOW, [], {"complete": True}, email=section)
        self.assertIn("Email: 3 unread — 2 need a reply — from Alice, Bob.",
                      text)
        self.assertNotIn("Secret subject", text)

    def test_email_section_inbox_zero(self):
        section = mb.collect_email_section(
            triage_fn=lambda: {"ok": True, "unread": 0, "needs_reply": [],
                               "fyi": [], "snoozed": []})
        text = mb.render_morning_briefing(
            _NOW, [], {"complete": True}, email=section)
        self.assertIn("Email: inbox zero.", text)

    def test_email_failure_disclosed_rest_intact(self):
        section = mb.collect_email_section(
            triage_fn=lambda: dict(_TRIAGE_FAIL))
        event = {"summary": "Standup",
                 "start": {"dateTime": "2026-12-05T09:00:00+05:30"},
                 "end": {"dateTime": "2026-12-05T09:30:00+05:30"}}
        text = mb.render_morning_briefing(
            _NOW, [event], {"complete": True}, email=section)
        self.assertIn("Couldn't read your mail just now (boom).", text)
        self.assertIn("Standup", text)
        self.assertNotIn("schedule is clear", text)

    def test_files_due_and_tabs_sections(self):
        def _reminders():
            return ([{"label": "File report",
                      "fire_at": "2026-12-05T09:00:00"},
                     {"label": "Call bank",
                      "fire_at": "2026-12-05T18:00:00"},
                     {"label": "Tomorrow thing",
                      "fire_at": "2026-12-06T09:00:00"}], None)

        files = mb.collect_files_due_section(now=_NOW, reminders_fn=_reminders)
        tabs = mb.collect_browser_tabs_section(
            tabs_fn=lambda: ("3 tab(s) open:\n0: Inbox - Gmail\n"
                             "1: Docs\n2: News <- active"))
        text = mb.render_morning_briefing(
            _NOW, [], {"complete": True}, files_due=files, browser_tabs=tabs)
        self.assertIn("Due today: 2 — File report, Call bank.", text)
        self.assertNotIn("Tomorrow thing", text)
        self.assertIn("Browser tabs: 3 open — Inbox - Gmail, Docs, News.",
                      text)

    def test_tabs_failure_disclosed_not_empty_browser(self):
        tabs = mb.collect_browser_tabs_section(
            tabs_fn=lambda: "browser not connected")
        text = mb.render_morning_briefing(
            _NOW, [], {"complete": True}, browser_tabs=tabs)
        self.assertIn("Browser tabs: browser not connected", text)
        self.assertNotIn("none open", text)

    def test_files_due_failure_disclosed(self):
        files = mb.collect_files_due_section(
            now=_NOW, reminders_fn=lambda: ([], "reminders unreadable: boom"))
        text = mb.render_morning_briefing(
            _NOW, [], {"complete": True}, files_due=files)
        self.assertIn("Due today: reminders unreadable: boom", text)

    def test_catchup_line_renders(self):
        text = mb.render_morning_briefing(
            _NOW, [], {"complete": True},
            catchup="'Standup' started at 09:00.")
        self.assertIn("While you were away: 'Standup' started at 09:00.",
                      text)


class TestTriageStructured(_BriefingCase):
    def test_triage_inbox_structured_matches_string_render(self):
        import core.google_services_gmail as gmail

        rows = [
            {"id": "m1", "sender": "Alice", "subject": "Can you review?",
             "when": "09:00", "snippet": "Can you review this?",
             "body": "Can you review this?"},
            {"id": "m2", "sender": "Carol", "subject": "FYI notes",
             "when": "08:00", "snippet": "For your info",
             "body": "For your info"},
        ]
        orig = (gmail._service_or_failure, gmail._read_scope_failure,
                gmail._list_messages, gmail._triage_fetch,
                gmail._active_snooze_ids, gmail._load_snoozed)
        try:
            gmail._service_or_failure = lambda *a: (object(), None)
            gmail._read_scope_failure = lambda *a: None
            gmail._list_messages = lambda svc, q, limit: {
                "messages": [{"id": "m1"}, {"id": "m2"}], "complete": True}
            gmail._triage_fetch = lambda svc, stub, today: next(
                r for r in rows if r["id"] == stub["id"])
            gmail._active_snooze_ids = lambda: set()
            gmail._load_snoozed = lambda: []
            data = gmail.triage_inbox()
            self.assertTrue(data["ok"])
            self.assertEqual(data["unread"], 2)
            self.assertEqual([r["sender"] for r in data["needs_reply"]],
                             ["Alice"])
            self.assertEqual([r["sender"] for r in data["fyi"]], ["Carol"])
            rendered = gmail.get_email_triage()
            self.assertIn("I read 2 unread emails", rendered)
            self.assertIn("Alice", rendered)
        finally:
            (gmail._service_or_failure, gmail._read_scope_failure,
             gmail._list_messages, gmail._triage_fetch,
             gmail._active_snooze_ids,
             gmail._load_snoozed) = orig


class TestFire(_BriefingCase):
    def test_fires_once_at_time_with_presence(self):
        out = self._fire()
        self.assertEqual(out["outcome"], "spoken")
        self.assertEqual(self.spoken, ["BRIEFING TEXT"])
        self.assertLessEqual(out["elapsed_ms"], 5000)
        feed = self._activity_text()
        self.assertIn("morning_briefing | spoken", feed)
        self.assertIn("trigger 07:30", feed)
        self.assertIn("claim 2026-12-05", feed)
        stored = sa.load_last_digest()
        self.assertIsNotNone(stored)
        self.assertEqual(stored["kind"], "briefing")
        self.assertEqual(stored["text"], "BRIEFING TEXT")

    def test_second_fire_same_morning_refused_with_claim(self):
        self.assertEqual(self._fire()["outcome"], "spoken")
        out = self._fire()
        self.assertEqual(out["outcome"], "already_heard")
        self.assertIn("already heard today's briefing", out["reason"])
        self.assertEqual(out["stored_text"], "BRIEFING TEXT")
        self.assertEqual(len(self.spoken), 1)

    def test_not_the_configured_minute(self):
        out = self._fire(now=_NOW.replace(hour=7, minute=29))
        self.assertEqual(out["outcome"], "not_time")
        self.assertEqual(self.spoken, [])
        out = self._fire(now=_NOW.replace(hour=7, minute=31))
        self.assertEqual(out["outcome"], "spoken")
        self.assertEqual(out["late_minutes"], 1)

    def test_disabled(self):
        self.settings.setValue("presence/briefing_enabled", False)
        out = self._fire()
        self.assertEqual(out["outcome"], "disabled")
        self.assertEqual(self.spoken, [])

    def test_no_presence_stores_never_speaks(self):
        out = self._fire(presence_fn=lambda: False)
        self.assertEqual(out["outcome"], "no_presence")
        self.assertEqual(self.spoken, [])
        self.assertIn("stored, not spoken", out["reason"])
        stored = sa.load_last_digest()
        self.assertIsNotNone(stored)
        self.assertFalse(stored["spoken"]["ok"])
        self.assertIn("stored_unspoken", self._activity_text())
        # The day is NOT claimed: a later fire in the same minute
        # with presence may still speak.
        out2 = self._fire()
        self.assertEqual(out2["outcome"], "spoken")

    def test_unknown_presence_is_not_presence(self):
        out = self._fire(presence_fn=lambda: None)
        self.assertEqual(out["outcome"], "no_presence")
        self.assertEqual(self.spoken, [])

    def test_on_call_suppresses_and_stores(self):
        out = self._fire(on_call_fn=lambda: True)
        self.assertEqual(out["outcome"], "on_call")
        self.assertEqual(self.spoken, [])
        self.assertIsNotNone(sa.load_last_digest())

    def test_quiet_hours_stay_silent_and_store(self):
        from core import w7_wiring_daily as _wd

        _wd.set_quiet_window("07:00", "08:00", store_path=self.quiet_path)
        out = self._fire()
        self.assertEqual(out["outcome"], "quiet")
        self.assertEqual(self.spoken, [])
        self.assertIsNotNone(sa.load_last_digest())
        self.assertIn("morning_briefing | quiet", self._activity_text())

    def test_speak_failure_consumes_the_day(self):
        out = self._fire(speak_fn=_speak_fail)
        self.assertEqual(out["outcome"], "speak_failed")
        self.assertEqual(self._fire()["outcome"], "already_heard")

    def test_spam_ceiling_refuses_second_briefing(self):
        self.activity_path.write_text(
            "2026-12-05T07:30:00 | morning_briefing | spoken"
            " — trigger 07:30, claim 2026-12-05\n",
            encoding="utf-8")
        allowed, reason = mb.proactive_speak_allowed(
            "briefing", now=_NOW, activity_path=self.activity_path)
        self.assertFalse(allowed)
        self.assertIn("spam ceiling", reason)
        out = self._fire()
        self.assertEqual(out["outcome"], "ceiling")
        self.assertEqual(self.spoken, [])

    def test_ceiling_counts_only_spoken(self):
        mb._record_briefing_activity(
            "morning_briefing", "stored_unspoken", "trigger 07:30",
            activity_path=self.activity_path)
        allowed, _reason = mb.proactive_speak_allowed(
            "briefing", now=_NOW, activity_path=self.activity_path)
        self.assertTrue(allowed)

    def test_unknown_proactive_kind_refused(self):
        allowed, reason = mb.proactive_speak_allowed(
            "shout", now=_NOW, activity_path=self.activity_path)
        self.assertFalse(allowed)
        self.assertIn("unknown proactive kind", reason)


class TestMeetingWarnings(_BriefingCase):
    def _warn(self, now, events, **kw):
        kw.setdefault("presence_fn", lambda: True)
        kw.setdefault("speak_fn", self._speak)
        kw.setdefault("state_path", self.warnings_path)
        kw.setdefault("activity_path", self.activity_path)
        kw.setdefault("quiet_store_path", self.quiet_path)
        return mb.check_meeting_warnings(
            now=now, calendar_fn=lambda: list(events), **kw)

    def test_one_warning_per_meeting_no_duplicates(self):
        start = _NOW.replace(hour=10, minute=0)
        events = [_event("Standup", start)]
        at = _NOW.replace(hour=9, minute=50)
        out = self._warn(at, events)
        self.assertEqual(out["warned"],
                         ["In 10 minutes: Standup at 10:00."])
        self.assertEqual(len(self.spoken), 1)
        self.assertLessEqual(out["elapsed_ms"], 2000)
        out2 = self._warn(at, events)
        self.assertEqual(out2["warned"], [])
        self.assertEqual(len(self.spoken), 1)
        feed = self._activity_text()
        self.assertIn("meeting_warning | spoken", feed)
        self.assertIn("claim id:evt-1", feed)

    def test_no_warning_outside_lead(self):
        start = _NOW.replace(hour=10, minute=0)
        out = self._warn(_NOW.replace(hour=9, minute=20),
                         [_event("Standup", start)])
        self.assertEqual(out["warned"], [])

    def test_all_day_event_ignored(self):
        event = {"id": "allday", "summary": "Holiday",
                 "start": {"date": "2026-12-05"},
                 "end": {"date": "2026-12-06"}}
        out = self._warn(_NOW.replace(hour=9, minute=50), [event])
        self.assertEqual(out["warned"], [])
        self.assertEqual(out["missed"], [])

    def test_no_presence_skips_then_missed_becomes_catchup(self):
        start = _NOW.replace(hour=10, minute=0)
        events = [_event("Standup", start)]
        out = self._warn(_NOW.replace(hour=9, minute=50), events,
                         presence_fn=lambda: False)
        self.assertEqual(out["warned"], [])
        self.assertEqual(out["skipped_no_presence"], 1)
        out2 = self._warn(_NOW.replace(hour=10, minute=1), events)
        self.assertEqual(out2["missed"], ["Standup"])
        line = mb.take_missed_meetings(self.warnings_path, today=_NOW.date())
        self.assertIn("'Standup' started at 10:00.", line)
        self.assertIsNone(mb.take_missed_meetings(self.warnings_path, today=_NOW.date()))

    def test_missed_meetings_collapse_to_one_line(self):
        events = [_event("A", _NOW.replace(hour=8, minute=0), "a"),
                  _event("B", _NOW.replace(hour=8, minute=30), "b"),
                  _event("C", _NOW.replace(hour=9, minute=0), "c")]
        out = self._warn(_NOW.replace(hour=9, minute=5), events)
        self.assertEqual(sorted(out["missed"]), ["A", "B", "C"])
        line = mb.take_missed_meetings(self.warnings_path, today=_NOW.date())
        self.assertIn("3 meetings started", line)
        self.assertNotIn("B' started", line)

    def test_catchup_rides_the_next_briefing(self):
        events = [_event("Standup", _NOW.replace(hour=10, minute=0))]
        self._warn(_NOW.replace(hour=10, minute=1), events)
        out = self._fire()
        self.assertEqual(out["outcome"], "spoken")
        self.assertIn("While you were away: 'Standup' started at 10:00.",
                      self.spoken[0])

    def test_calendar_failure_disclosed(self):
        out = mb.check_meeting_warnings(
            now=_NOW, calendar_fn=lambda: (_ for _ in ()).throw(
                RuntimeError("calendar down")),
            state_path=self.warnings_path,
            activity_path=self.activity_path)
        self.assertFalse(out["ok"])
        self.assertIn("couldn't read your calendar", out["reason"])


class TestDigestEmailInput(_BriefingCase):
    def test_collect_includes_email_counts_and_senders(self):
        items = sa.collect_digest_inputs(
            now=_NOW, activity=self.activity_path,
            calendar_fn=lambda: [],
            triage_fn=lambda: dict(_TRIAGE_OK))
        self.assertTrue(items["email"]["available"])
        self.assertEqual(items["email"]["unread"], 3)
        self.assertEqual(items["email"]["needs"], 2)
        self.assertEqual(items["email"]["senders"], ["Alice", "Bob"])

    def test_extractive_digest_names_email_without_titles(self):
        items = sa.collect_digest_inputs(
            now=_NOW, activity=self.activity_path,
            calendar_fn=lambda: [],
            triage_fn=lambda: dict(_TRIAGE_OK))
        text = sa._extractive_digest(items)
        self.assertIn("Email: 3 unread, 2 need a reply — from Alice, Bob.",
                      text)
        self.assertNotIn("Secret subject", text)

    def test_email_failure_disclosed_in_digest(self):
        items = sa.collect_digest_inputs(
            now=_NOW, activity=self.activity_path,
            calendar_fn=lambda: [],
            triage_fn=lambda: dict(_TRIAGE_FAIL))
        self.assertFalse(items["email"]["available"])
        text = sa._extractive_digest(items)
        self.assertIn("Email unavailable: Couldn't read your mail", text)

    def test_digest_manifest_allows_email(self):
        manifest = sa.digest_manifest()
        self.assertIn("email", manifest["allowed_data"])
        ok, reason = sa.validate_manifest(
            manifest, known_tools={"speak_text"})
        self.assertTrue(ok, reason)

    def test_run_digest_without_email_manifest_skips_mail(self):
        out = sa.run_digest(
            now=_NOW, summariser=None, speak_fn=_speak_ok,
            registry=None, activity=self.activity_path,
            calendar_fn=lambda: [],
            triage_fn=lambda: (_ for _ in ()).throw(
                AssertionError("triage must not be called")),
            include_email=False)
        self.assertTrue(out["ok"], out)
        self.assertIn("Email unavailable: email not allowed by this manifest",
                      out["digest"]["text"])


if __name__ == "__main__":
    unittest.main()
