import datetime
import os
import time
import unittest
from unittest import mock

os.environ["TZ"] = "America/New_York"
if hasattr(time, "tzset"):
    time.tzset()

from core import google_services_calendar as cal
from core import morning_briefing as mb


class _Req:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error

    def execute(self):
        if self.error is not None:
            raise self.error
        return self.response


class _Events:
    def __init__(self, items=None, existing=None):
        self.items = items or []
        self.existing = existing or {}
        self.inserted = []
        self.patched = []
        self.deleted = []

    def insert(self, **kwargs):
        self.inserted.append(kwargs)
        return _Req(dict(kwargs["body"], id="new-1"))

    def list(self, **kwargs):
        return _Req({"items": self.items})

    def get(self, **kwargs):
        if self.deleted:
            return _Req(error=Exception("404 not found"))
        return _Req(self.existing)

    def patch(self, **kwargs):
        self.patched.append(kwargs)
        merged = dict(self.existing)
        merged.update(kwargs["body"])
        self.existing = merged
        return _Req(merged)

    def delete(self, **kwargs):
        self.deleted.append(kwargs)
        return _Req({})


class _Svc:
    def __init__(self, events):
        self._events = events

    def events(self):
        return self._events

    def calendarList(self):
        class _CL:
            def list(self, **kwargs):
                return _Req({"items": [
                    {"id": "primary", "primary": True}]})
        return _CL()


def _ev(**kw):
    base = {"id": "1", "summary": "Meet",
            "start": {"dateTime": "2026-12-20T10:00:00-05:00"},
            "end": {"dateTime": "2026-12-20T11:00:00-05:00"}}
    base.update(kw)
    return base


def _invite(**kw):
    return _ev(
        organizer={"email": "boss@example.com", "self": False},
        attendees=[
            {"email": "me@example.com", "self": True,
             "responseStatus": "accepted"},
            {"email": "boss@example.com", "organizer": True,
             "responseStatus": "accepted"}], **kw)


class InviteResponseTests(unittest.TestCase):
    def test_self_false_string_is_not_declined(self):
        for value in ("false", "no", 0):
            event = _ev(attendees=[
                {"self": value, "responseStatus": "declined"}])
            self.assertFalse(cal._is_self_declined(event), value)
        for value in ("true", 1):
            event = _ev(attendees=[
                {"self": value, "responseStatus": "declined"}])
            self.assertTrue(cal._is_self_declined(event), value)
        event = _ev(attendees=[
            {"self": True, "responseStatus": "declined"}])
        self.assertTrue(cal._is_self_declined(event))

    def test_unreplied_and_tentative_named(self):
        day = datetime.date(2026, 12, 20)
        for status, note in (("needsAction", "not replied"),
                             ("tentative", "replied maybe")):
            event = _ev(attendees=[
                {"self": True, "responseStatus": status}])
            self.assertIn(note, cal._format_event(event, day, False))
        event = _ev(attendees=[
            {"self": True, "responseStatus": "accepted"}])
        self.assertNotIn("replied", cal._format_event(event, day, False))

    def test_cancel_invite_declines_not_deletes(self):
        events = _Events(existing=_invite())
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.cancel_event(event_id="1")
        self.assertIn("Declined", result)
        self.assertIn("organizer's event itself is unchanged", result)
        self.assertEqual(events.deleted, [])
        patched = events.patched[0]["body"]["attendees"]
        self.assertEqual(patched[0]["responseStatus"], "declined")
        self.assertEqual(events.patched[0]["sendUpdates"], "all")

    def test_cancel_already_declined_invite(self):
        invite = _invite()
        invite["attendees"][0]["responseStatus"] = "declined"
        events = _Events(existing=invite)
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.cancel_event(event_id="1")
        self.assertIn("Already declined", result)
        self.assertEqual(events.patched, [])
        self.assertEqual(events.deleted, [])

    def test_reschedule_and_update_invite_refuse(self):
        for call in (
                lambda: cal.reschedule_event(
                    event_id="1", new_start="2026-12-20T12:00:00"),
                lambda: cal.update_calendar_event(
                    event_id="1", title="Changed")):
            events = _Events(existing=_invite())
            with mock.patch.object(cal, "_write_service_or_failure",
                                   return_value=(_Svc(events), "")):
                result = call()
            self.assertIn("someone else's invite", str(result))
            self.assertEqual(events.patched, [])

    def test_shared_calendar_organizer_write_still_works(self):
        events = _Events(existing=_invite())
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.update_calendar_event(
                event_id="1", title="Changed",
                calendar_id="family@example.com")
        self.assertIn("Changed", result)
        self.assertEqual(len(events.patched), 1)


class TimezoneTests(unittest.TestCase):
    def test_dst_gap_create_refused(self):
        events = _Events()
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.create_event(
                "Early", "2026-03-08T02:30:00",
                "2026-03-08T03:30:00")
        self.assertIn("does not happen", str(result))
        self.assertEqual(events.inserted, [])

    def test_dst_ambiguous_create_refused(self):
        events = _Events()
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.create_event(
                "Early", "2026-11-01T01:30:00",
                "2026-11-01T02:30:00")
        self.assertIn("happens twice", str(result))
        self.assertEqual(events.inserted, [])

    def test_dst_ambiguous_with_offset_accepted(self):
        events = _Events()
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.create_event(
                "Early", "2026-11-01T01:30:00-04:00",
                "2026-11-01T02:30:00-05:00")
        self.assertIn("Event created", result)
        self.assertIn("America/New_York", result)

    def test_bad_stored_timezone_named(self):
        day = datetime.date(2026, 12, 20)
        event = _ev(start={"dateTime": "2026-12-20T10:00:00",
                           "timeZone": "Mars/Olympus"})
        self.assertIn("time zone unreadable",
                      cal._format_event(event, day, False))

    def test_offset_timezone_disagreement_named(self):
        day = datetime.date(2026, 12, 20)
        event = _ev(start={"dateTime": "2026-12-20T10:00:00+05:30",
                           "timeZone": "America/New_York"})
        self.assertIn("disagrees with its offset",
                      cal._format_event(event, day, False))
        event = _ev(start={"dateTime": "2026-12-20T10:00:00-05:00",
                           "timeZone": "America/New_York"})
        self.assertNotIn("disagrees",
                         cal._format_event(event, day, False))


class DuplicateTests(unittest.TestCase):
    def test_identical_create_disclosed(self):
        existing = _ev(id="old-1", summary="Dentist")
        events = _Events(items=[existing])
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.create_event(
                "Dentist", "2026-12-20T10:00:00",
                "2026-12-20T11:00:00")
        self.assertIn("identical event already exists", result)
        self.assertIn("old-1", result)
        self.assertIn("second copy", result)
        self.assertEqual(len(events.inserted), 1)

    def test_different_time_no_duplicate_note(self):
        existing = _ev(id="old-1", summary="Dentist")
        events = _Events(items=[existing])
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.create_event(
                "Dentist", "2026-12-20T12:00:00",
                "2026-12-20T13:00:00")
        self.assertNotIn("identical event", result)

    def test_same_invite_two_calendars_no_uid_deduped(self):
        a = _ev(id="a")
        b = _ev(id="b")
        out = cal._dedupe_events(
            [("primary", a), ("shared", b)], "primary")
        self.assertEqual(len(out), 1)

    def test_same_calendar_twins_kept(self):
        a = _ev(id="a")
        b = _ev(id="b")
        out = cal._dedupe_events(
            [("primary", a), ("primary", b)], "primary")
        self.assertEqual(len(out), 2)


class AllDayAndShapeTests(unittest.TestCase):
    def test_allday_until_names_year(self):
        event = {"summary": "Long",
                 "start": {"date": "2026-12-20"},
                 "end": {"date": "2027-12-20"}}
        line = cal._format_event(
            event, datetime.date(2026, 12, 20), True)
        self.assertIn("until 19 Dec 2027", line)

    def test_reversed_stored_end_named(self):
        event = _ev(end={"dateTime": "2026-12-20T09:00:00-05:00"})
        line = cal._format_event(
            event, datetime.date(2026, 12, 20), False)
        self.assertIn("stored end is not after the start", line)
        self.assertNotIn("10:00–09:00", line)

    def test_title_newline_cannot_forge_line(self):
        event = _ev(summary="Real\nFake event",
                    location="Room\nInjected")
        line = cal._format_event(
            event, datetime.date(2026, 12, 20), False)
        self.assertNotIn("\n", line)

    def test_create_shapes_refuse_plainly(self):
        for kwargs in (
                dict(title=123, start="2026-12-20T10:00:00",
                     end="2026-12-20T11:00:00"),
                dict(title="X\nFake", start="2026-12-20T10:00:00",
                     end="2026-12-20T11:00:00"),
                dict(title="X", start=123,
                     end="2026-12-20T11:00:00")):
            result = cal.create_event(**kwargs)
            self.assertTrue(str(result), kwargs)

    def test_attendee_shapes_and_cap(self):
        for value in (["a@b..com"], ["a@.com"],
                      ["x" * 300 + "@b.com"],
                      [f"u{i}@b.com" for i in range(101)]):
            emails, error = cal._parse_attendees(value)
            self.assertEqual(emails, [])
            self.assertTrue(error, value)
        emails, error = cal._parse_attendees(["a@b.com", "A@B.COM"])
        self.assertEqual(emails, ["a@b.com"])
        self.assertIsNone(error)


class ReminderTimingTests(unittest.TestCase):
    def _warn(self, tmp, **kw):
        now = datetime.datetime(
            2026, 12, 20, 9, 59, 36,
            tzinfo=datetime.timezone(datetime.timedelta(hours=-5)))
        event = {"id": "m1", "summary": "Standup\nSecond line",
                 "start": {"dateTime": "2026-12-20T10:00:00-05:00"},
                 "end": {"dateTime": "2026-12-20T10:30:00-05:00"}}
        spoken = []
        result = mb.check_meeting_warnings(
            now=now, presence_fn=lambda: True,
            speak_fn=lambda t: (spoken.append(t),
                                {"ok": True})[1],
            calendar_fn=lambda: [event],
            state_path=tmp + "/state.json",
            activity_path=tmp + "/activity.json", **kw)
        return result, spoken

    def test_under_a_minute_not_zero_minutes(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            result, spoken = self._warn(tmp, lead_minutes=10)
        self.assertEqual(len(spoken), 1)
        self.assertIn("under a minute", spoken[0])
        self.assertNotIn("0 minutes", spoken[0])
        self.assertNotIn("\n", spoken[0])

    def test_bad_lead_falls_back_never_raises(self):
        import tempfile
        for lead in (float("inf"), float("nan"), True, "x", -5, 0):
            with tempfile.TemporaryDirectory() as tmp:
                result, spoken = self._warn(tmp, lead_minutes=lead)
            self.assertTrue(result["ok"], lead)
            self.assertEqual(len(spoken), 1, lead)


if __name__ == "__main__":
    unittest.main()
