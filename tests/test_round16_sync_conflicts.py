import datetime
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from core import connector_sync as cs
from core import google_services_calendar as cal
from core import google_services_gmail as gmail
from core import google_services_sync as sync


class _Req:
    def __init__(self, value=None, error=None):
        self.value = value
        self.error = error

    def execute(self):
        if self.error is not None:
            raise self.error
        return self.value


def _event(eid, summary="Meet", start="2026-12-20T09:00:00Z",
           end="2026-12-20T10:00:00Z", **extra):
    event = {"id": eid, "summary": summary,
             "start": {"dateTime": start},
             "end": {"dateTime": end}}
    event.update(extra)
    return event


class DedupeConflictTests(unittest.TestCase):
    def test_same_instant_different_timezone_text_is_one_event(self):
        first = _event("a", start="2026-12-20T09:00:00+05:30",
                       end="2026-12-20T10:00:00+05:30",
                       iCalUID="uid-1")
        second = _event("b", start="2026-12-20T03:30:00Z",
                        end="2026-12-20T04:30:00Z",
                        iCalUID="uid-1")
        got = cal._dedupe_events(
            [("primary", first), ("shared", second)], "primary")
        self.assertEqual(len(got), 1)

    def test_freshest_copy_wins_over_stale_primary(self):
        stale = _event("a", summary="Old room", iCalUID="uid-2",
                       updated="2026-12-10T00:00:00Z")
        fresh = _event("b", summary="New room", iCalUID="uid-2",
                       updated="2026-12-16T00:00:00Z")
        got = cal._dedupe_events(
            [("primary", stale), ("shared", fresh)], "primary")
        self.assertEqual(got[0]["summary"], "New room")

    def test_newer_cancellation_beats_older_live_copy(self):
        live = _event("a", iCalUID="uid-3",
                      updated="2026-12-10T00:00:00Z")
        cancelled = _event("b", iCalUID="uid-3", status="cancelled",
                           updated="2026-12-16T00:00:00Z")
        got = cal._dedupe_events(
            [("primary", live), ("shared", cancelled)], "primary")
        self.assertEqual(got[0].get("status"), "cancelled")

    def test_equal_stamps_live_primary_still_wins(self):
        cancelled = _event("a", iCalUID="uid-4", status="cancelled",
                           updated="2026-12-16T00:00:00Z")
        live = _event("b", iCalUID="uid-4",
                      updated="2026-12-16T00:00:00Z")
        got = cal._dedupe_events(
            [("shared", cancelled), ("primary", live)], "primary")
        self.assertEqual(got[0]["id"], "b")


class TimezoneShiftTests(unittest.TestCase):
    def test_naive_summer_time_uses_summer_offset(self):
        if not hasattr(time, "tzset"):
            self.skipTest("tzset unavailable")
        old = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        time.tzset()
        cal._LOCAL_TZ_CACHE.update(key=None, zone=None, at=0.0)
        try:
            when = cal._parse_event_dt("2026-07-01T09:00:00")
            self.assertEqual(
                when.astimezone(datetime.timezone.utc).hour, 13)
            winter = cal._parse_event_dt("2026-01-15T09:00:00")
            self.assertEqual(
                winter.astimezone(datetime.timezone.utc).hour, 14)
        finally:
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()
            cal._LOCAL_TZ_CACHE.update(key=None, zone=None, at=0.0)


class _FakeEvents:
    def __init__(self, existing=None, insert_error=None,
                 patch_error=None, delete_error=None,
                 get_sequence=None):
        self.existing = existing or {}
        self.insert_error = insert_error
        self.patch_error = patch_error
        self.delete_error = delete_error
        self.get_sequence = list(get_sequence or [])
        self.inserted = []
        self.patched = []
        self.deleted = []
        self.apply_on_error = False

    def insert(self, **kwargs):
        self.inserted.append(kwargs)
        if self.insert_error is not None:
            if self.apply_on_error:
                self.existing = dict(kwargs["body"])
            return _Req(error=self.insert_error)
        self.existing = dict(kwargs["body"])
        return _Req(dict(kwargs["body"]))

    def get(self, **kwargs):
        if self.get_sequence:
            item = self.get_sequence.pop(0)
            if isinstance(item, Exception):
                return _Req(error=item)
            if item is None:
                return _Req(error=Exception("404 not found"))
            return _Req(item)
        if self.deleted and not self.delete_error:
            return _Req(error=Exception("404 not found"))
        if not self.existing:
            return _Req(error=Exception("404 not found"))
        return _Req(self.existing)

    def patch(self, **kwargs):
        self.patched.append(kwargs)
        if self.patch_error is not None:
            if self.apply_on_error:
                merged = dict(self.existing)
                merged.update(kwargs["body"])
                self.existing = merged
            return _Req(error=self.patch_error)
        merged = dict(self.existing)
        merged.update(kwargs["body"])
        self.existing = merged
        return _Req(merged)

    def delete(self, **kwargs):
        self.deleted.append(kwargs)
        if self.delete_error is not None:
            if self.apply_on_error:
                self.existing = {}
            return _Req(error=self.delete_error)
        self.existing = {}
        return _Req({})


class _FakeCalendarService:
    def __init__(self, events):
        self._events = events

    def events(self):
        return self._events


class WriteConflictTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        from core import abuse_guard
        orig = abuse_guard.counters_path
        abuse_guard.counters_path = (
            lambda: Path(self._tmp.name) / "counters.json")
        self.addCleanup(
            setattr, abuse_guard, "counters_path", orig)

    def _service(self, events):
        svc = _FakeCalendarService(events)
        patcher = mock.patch.object(
            cal, "_write_service_or_failure", return_value=(svc, ""))
        patcher.start()
        self.addCleanup(patcher.stop)
        return svc

    def test_create_timeout_but_landed_reports_created_once(self):
        events = _FakeEvents(
            insert_error=TimeoutError("timed out"))
        events.apply_on_error = True
        self._service(events)
        result = cal.create_event(
            "Meet", "2026-12-20T09:00:00", "2026-12-20T10:00:00")
        self.assertIn("Event created", result)
        self.assertTrue(events.inserted[0]["body"]["id"])

    def test_create_timeout_and_absent_is_safe_to_retry(self):
        events = _FakeEvents(
            insert_error=TimeoutError("timed out"))
        self._service(events)
        result = cal.create_event(
            "Meet", "2026-12-20T09:00:00", "2026-12-20T10:00:00")
        self.assertIn("not created", result)
        self.assertIn("safe to try again", result)

    def test_create_timeout_and_unverifiable_warns_duplicate(self):
        events = _FakeEvents(
            insert_error=TimeoutError("timed out"),
            get_sequence=[Exception("503 Backend Error")])
        self._service(events)
        result = cal.create_event(
            "Meet", "2026-12-20T09:00:00", "2026-12-20T10:00:00")
        self.assertIn("may have been created", result)
        self.assertIn("twice", result)

    def test_reschedule_refuses_when_event_changed_since_read(self):
        target = _event("e1", updated="2026-12-10T00:00:00Z")
        moved = _event("e1", start="2026-12-21T09:00:00Z",
                       end="2026-12-21T10:00:00Z",
                       updated="2026-12-16T00:00:00Z")
        events = _FakeEvents(existing=target,
                             get_sequence=[target, moved])
        self._service(events)
        result = cal.reschedule_event(
            event_id="e1", new_start="2026-12-22T09:00:00Z")
        self.assertIn("changed after I read it", result)
        self.assertIn("Nothing was changed", result)
        self.assertEqual(events.patched, [])

    def test_cancel_refuses_when_event_changed_since_read(self):
        target = _event("e1", updated="2026-12-10T00:00:00Z")
        moved = _event("e1", start="2026-12-21T09:00:00Z",
                       end="2026-12-21T10:00:00Z",
                       updated="2026-12-16T00:00:00Z")
        events = _FakeEvents(existing=target,
                             get_sequence=[target, moved])
        self._service(events)
        result = cal.cancel_event(event_id="e1")
        self.assertIn("changed after I read it", result)
        self.assertEqual(events.deleted, [])

    def test_update_timeout_but_applied_reports_changed(self):
        target = _event("e1", summary="Old")
        events = _FakeEvents(
            existing=target,
            patch_error=TimeoutError("timed out"))
        events.apply_on_error = True
        self._service(events)
        result = cal.update_calendar_event(
            event_id="e1", title="New")
        self.assertIn("Changed", result)

    def test_multiday_allday_move_keeps_duration(self):
        target = {"id": "e1", "summary": "Trip",
                  "start": {"date": "2026-12-20"},
                  "end": {"date": "2026-12-23"}}
        events = _FakeEvents(existing=target)
        self._service(events)
        result = cal.reschedule_event(
            event_id="e1", new_start="2026-12-27")
        self.assertIn("Moved", result)
        body = events.patched[0]["body"]
        self.assertEqual(body["start"]["date"], "2026-12-27")
        self.assertEqual(body["end"]["date"], "2026-12-30")


class _GmailSvc:
    def __init__(self, fail_render=False):
        self.fail_render = fail_render
        self.queries = []

    def users(self):
        svc = self

        class Messages:
            def list(self, **kwargs):
                svc.queries.append(kwargs.get("q"))
                return _Req({
                    "messages": [{"id": "m1"}],
                    "resultSizeEstimate": 1})

            def get(self, **kwargs):
                if svc.fail_render:
                    return _Req(error=Exception("503 Backend"))
                return _Req({
                    "snippet": "hi",
                    "payload": {"headers": [
                        {"name": "From",
                         "value": "A <a@example.com>"},
                        {"name": "Subject", "value": "Hello"},
                        {"name": "Date",
                         "value": "Mon, 01 Dec 2026 09:00:00 "
                                  "+0000"}]}})

        class Users:
            def messages(self):
                return Messages()

        return Users()


class _CalendarSvc:
    def __init__(self, items=None, error=None):
        self.items = items or []
        self.error = error
        self.list_kwargs = []

    def calendarList(self):
        class CalendarList:
            def list(self, **kwargs):
                return _Req({"items": [
                    {"id": "primary", "primary": True}]})
        return CalendarList()

    def events(self):
        svc = self

        class Events:
            def list(self, **kwargs):
                svc.list_kwargs.append(kwargs)
                if svc.error is not None:
                    return _Req(error=svc.error)
                return _Req({"items": svc.items})

        return Events()


def _upcoming(eid, summary="Meet", updated="2026-12-15T00:00:00Z",
              **extra):
    start = (datetime.datetime.now().astimezone()
             + datetime.timedelta(days=1))
    event = {"id": eid, "summary": summary, "updated": updated,
             "start": {"dateTime": start.isoformat()},
             "end": {"dateTime": (start + datetime.timedelta(
                 hours=1)).isoformat()}}
    event.update(extra)
    return event


class SyncConflictTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state_path = Path(self._tmp.name) / "state.json"

    def _state(self):
        return cs.SyncState(self.state_path)

    def test_render_failure_does_not_advance_mail_watermark(self):
        svc = _GmailSvc(fail_render=True)
        out = sync._sync_gmail(svc, self._state(), False)
        self.assertIn("watermark did not advance", out)
        saved = self._state().get("gmail_unread")
        self.assertEqual(saved.get("since_date"), "")
        svc.fail_render = False
        out = sync._sync_gmail(svc, self._state(), False)
        self.assertEqual(svc.queries[-1], "is:unread")
        self.assertIn("Hello", out)

    def test_corrupt_mail_state_values_read_as_first_sync(self):
        state = self._state()
        state.put("gmail_unread", {
            "last_sync": "not-a-date",
            "since_date": "garbage",
            "seen_ids": "m1"})
        svc = _GmailSvc()
        out = sync._sync_gmail(svc, state, False)
        self.assertEqual(svc.queries[-1], "is:unread")
        self.assertIn("1 new", out)

    def test_calendar_failure_does_not_swallow_mail_section(self):
        orig_state = sync.SyncState
        orig_mail = sync._mail_read_service_or_failure
        orig_cal = sync._service_or_failure
        sync.SyncState = lambda: cs.SyncState(self.state_path)
        sync._mail_read_service_or_failure = (
            lambda thing: (_GmailSvc(), ""))
        sync._service_or_failure = (
            lambda kind, thing: (
                _CalendarSvc(error=Exception("503 Backend")), ""))
        try:
            out = sync.sync_updates(sources="both")
        finally:
            sync.SyncState = orig_state
            sync._mail_read_service_or_failure = orig_mail
            sync._service_or_failure = orig_cal
        self.assertIn("Hello", out)
        self.assertIn("Couldn't sync your calendar", out)
        self.assertIn("watermark did not advance", out)

    def test_changed_event_reported_as_changed_with_old_label(self):
        state = self._state()
        first = _upcoming("e1", summary="Meet",
                          updated="2026-12-15T00:00:00Z")
        sync._sync_calendar(_CalendarSvc([first]), state, False)
        moved = dict(first)
        start = (datetime.datetime.now().astimezone()
                 + datetime.timedelta(days=2))
        moved["start"] = {"dateTime": start.isoformat()}
        moved["end"] = {"dateTime": (start + datetime.timedelta(
            hours=1)).isoformat()}
        moved["updated"] = "2026-12-16T00:00:00Z"
        out = sync._sync_calendar(_CalendarSvc([moved]), state, False)
        self.assertIn("1 changed", out)
        self.assertIn("Changed", out)
        self.assertIn("->", out)
        self.assertNotIn("1 new", out)

    def test_same_invite_new_copy_id_is_not_reported_twice(self):
        state = self._state()
        first = _upcoming("a", iCalUID="uid-9")
        sync._sync_calendar(_CalendarSvc([first]), state, False)
        copy = dict(first, id="b")
        out = sync._sync_calendar(_CalendarSvc([copy]), state, False)
        self.assertIn("nothing new", out)

    def test_known_events_survive_a_sync_that_fetches_none(self):
        state = self._state()
        first = _upcoming("e1", updated="2026-12-15T00:00:00Z")
        sync._sync_calendar(_CalendarSvc([first]), state, False)
        sync._sync_calendar(_CalendarSvc([]), state, False)
        changed = dict(first, summary="Meet moved",
                       updated="2026-12-16T00:00:00Z")
        out = sync._sync_calendar(
            _CalendarSvc([changed]), state, False)
        self.assertIn("1 changed", out)

    def test_sync_window_starts_at_local_midnight(self):
        svc = _CalendarSvc([])
        sync._sync_calendar(svc, self._state(), False)
        time_min = svc.list_kwargs[0]["timeMin"]
        parsed = datetime.datetime.fromisoformat(time_min)
        self.assertEqual(
            (parsed.hour, parsed.minute, parsed.second), (0, 0, 0))

    def test_corrupt_calendar_watermark_reads_as_first_sync(self):
        state = self._state()
        state.put("calendar_upcoming", {
            "last_sync": "garbage", "known": "nope"})
        svc = _CalendarSvc([_upcoming("e1")])
        out = sync._sync_calendar(svc, state, False)
        self.assertIn("first sync", out)
        self.assertNotIn("updatedMin", svc.list_kwargs[0])


class SyncStateConflictTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = Path(self._tmp.name) / "state.json"

    def test_older_watermark_never_overwrites_newer(self):
        state = cs.SyncState(self.path)
        ok, _err = state.put("gmail_unread", {
            "last_sync": "2026-12-16T12:00:00+00:00"})
        self.assertTrue(ok)
        ok, err = state.put("gmail_unread", {
            "last_sync": "2026-12-16T11:00:00+00:00"})
        self.assertFalse(ok)
        self.assertIn("newer sync", err)
        self.assertEqual(
            state.get("gmail_unread")["last_sync"],
            "2026-12-16T12:00:00+00:00")

    def test_concurrent_puts_keep_both_sources(self):
        barrier = threading.Barrier(2)
        results = []

        def put(key):
            barrier.wait()
            results.append(cs.SyncState(self.path).put(
                key, {"last_sync": "2026-12-16T12:00:00+00:00"}))

        threads = [threading.Thread(target=put, args=(key,))
                   for key in ("gmail_unread", "calendar_upcoming")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertTrue(all(ok for ok, _err in results))
        sources = cs.SyncState(self.path).load()["sources"]
        self.assertEqual(
            sorted(sources), ["calendar_upcoming", "gmail_unread"])


class DraftConflictTests(unittest.TestCase):
    def test_draft_timeout_warns_it_may_have_saved(self):
        class Drafts:
            def create(self, **kwargs):
                return _Req(error=TimeoutError("timed out"))

        class Users:
            def drafts(self):
                return Drafts()

        class Svc:
            def users(self):
                return Users()

        with mock.patch.object(
                gmail, "_write_service_or_failure",
                return_value=(Svc(), "")):
            result = gmail.save_email_draft(
                to="a@example.com", subject="Hi", body="Body")
        self.assertIn("may have been saved", result)
        self.assertIn("two", result)


if __name__ == "__main__":
    unittest.main()
