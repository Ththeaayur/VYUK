import os
import time
import unittest
from unittest import mock

os.environ["TZ"] = "America/New_York"
if hasattr(time, "tzset"):
    time.tzset()

from core import google_services_calendar as cal


class _Req:
    def __init__(self, response=None):
        self.response = response

    def execute(self):
        return self.response


class _Events:
    def __init__(self, items=None, existing=None, insert_resp=None,
                 page_token=None):
        self.items = items or []
        self.existing = existing or {}
        self.insert_resp = insert_resp
        self.page_token = page_token
        self.inserted = []
        self.patched = []
        self.deleted = []

    def insert(self, **kwargs):
        self.inserted.append(kwargs)
        if self.insert_resp is not None:
            return _Req(self.insert_resp)
        return _Req(dict(kwargs["body"], id="new-1"))

    def list(self, **kwargs):
        result = {"items": self.items}
        if self.page_token and not kwargs.get("pageToken"):
            result["nextPageToken"] = self.page_token
        return _Req(result)

    def get(self, **kwargs):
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
    def __init__(self, events, calendars=None):
        self._events = events
        self.calendars = calendars

    def events(self):
        return self._events

    def calendarList(self):
        calendars = self.calendars
        if calendars is None:
            calendars = [{"id": "primary", "primary": True,
                          "selected": True}]

        class _CL:
            def list(self, **kwargs):
                return _Req({"items": calendars})

        return _CL()


def _timed(eid, title, start="2026-12-23T10:00:00-05:00",
           end="2026-12-23T11:00:00-05:00", **extra):
    event = {"id": eid, "summary": title, "status": "confirmed",
             "start": {"dateTime": start},
             "end": {"dateTime": end}}
    event.update(extra)
    return event


class SelfFlagShapeTests(unittest.TestCase):
    def test_organizer_self_false_string_is_attendee_copy(self):
        target = {"organizer": {"self": "false",
                                "email": "boss@example.com"}}
        self.assertTrue(cal._is_attendee_copy(target, "primary"))

    def test_organizer_self_zero_is_attendee_copy(self):
        target = {"organizer": {"self": 0,
                                "email": "boss@example.com"}}
        self.assertTrue(cal._is_attendee_copy(target, "primary"))

    def test_organizer_self_true_string_is_own_event(self):
        target = {"organizer": {"self": "true",
                                "email": "me@example.com"}}
        self.assertFalse(cal._is_attendee_copy(target, "primary"))

    def test_self_response_string_and_int_shapes(self):
        for flag in ("true", 1):
            event = {"attendees": [
                {"self": flag, "responseStatus": "declined"}]}
            self.assertEqual(cal._self_response(event), "declined")
            self.assertTrue(cal._is_self_declined(event))

    def test_cancel_declines_instead_of_deleting_invite(self):
        invite = _timed(
            "inv-1", "Boss sync",
            organizer={"self": "false", "email": "boss@example.com"},
            attendees=[{"email": "me@example.com", "self": "true",
                        "responseStatus": "accepted"}])
        events = _Events(items=[invite], existing=dict(invite))
        svc = _Svc(events)
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.cancel_event("Boss sync", "2026-12-23")
        self.assertIn("Declined", result)
        self.assertEqual(events.deleted, [])
        self.assertEqual(len(events.patched), 1)

    def test_guest_kwargs_self_shapes_not_guests(self):
        for flag in (True, "true", 1):
            target = {"attendees": [
                {"email": "me@example.com", "self": flag}]}
            self.assertEqual(cal._guest_kwargs(target), {})


class AttendeeMergeTests(unittest.TestCase):
    def test_bare_name_before_angled_guest_refused(self):
        emails, err = cal._parse_attendees(
            "Priya, Rahul <rahul@example.com>")
        self.assertEqual(emails, [])
        self.assertIn("isn't an email address", err)

    def test_bare_name_list_element_refused(self):
        emails, err = cal._parse_attendees(
            ["Priya", "Rahul <rahul@example.com>"])
        self.assertEqual(emails, [])
        self.assertIn("isn't an email address", err)

    def test_quoted_comma_name_still_works(self):
        emails, err = cal._parse_attendees(
            '"Smith, John" <john@example.com>')
        self.assertIsNone(err)
        self.assertEqual(emails, ["john@example.com"])


class RecurrencePhraseTests(unittest.TestCase):
    def test_fresh_recurrence_forms_warn(self):
        for title in ("Everyday standup", "Every single morning run",
                      "Once a week sync", "Every 2nd Monday",
                      "Mon/Wed/Fri standup", "Nightly backup",
                      "Day after day", "Every few days",
                      "Mondays and Wednesdays", "Every fortnight",
                      "Once a month review"):
            self.assertTrue(
                cal._recurrence_phrase_note(title, ""), title)

    def test_one_off_still_quiet(self):
        self.assertEqual(
            cal._recurrence_phrase_note("Dentist", ""), "")


class CreateResponseTests(unittest.TestCase):
    def _create(self, events, *args):
        svc = _Svc(events)
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            return cal.create_event(*args)

    def test_empty_response_unverified(self):
        events = _Events(insert_resp={})
        result = self._create(
            events, "Dentist", "2026-12-23T10:00:00",
            "2026-12-23T11:00:00")
        self.assertIn("cannot confirm it was created", str(result))

    def test_response_without_start_unverified(self):
        events = _Events(insert_resp={"id": "x", "summary": "Dentist"})
        result = self._create(
            events, "Dentist", "2026-12-23T10:00:00",
            "2026-12-23T11:00:00")
        self.assertIn("cannot confirm it was created", str(result))

    def test_all_day_end_mismatch_unverified(self):
        events = _Events(insert_resp={
            "id": "x", "summary": "Trip",
            "start": {"date": "2026-12-23"},
            "end": {"date": "2026-12-30"}})
        result = self._create(events, "Trip", "2026-12-23",
                              "2026-12-24")
        self.assertIn("different event", str(result))

    def test_declined_identical_not_duplicate_note(self):
        declined = _timed(
            "d1", "Dentist",
            attendees=[{"self": True,
                        "responseStatus": "declined"}])
        events = _Events(items=[declined])
        result = self._create(
            events, "Dentist", "2026-12-23T10:00:00",
            "2026-12-23T11:00:00")
        self.assertIn("Event created", str(result))
        self.assertNotIn("second copy", str(result))


class DayAndIntShapeTests(unittest.TestCase):
    def test_parse_day_rejects_impossible_time(self):
        self.assertIsNone(cal._parse_day("2026-11-23T25:99"))
        self.assertIsNone(cal._parse_day("2026-11-23T10:99"))
        self.assertIsNotNone(cal._parse_day("2026-11-23T10:30"))

    def test_whole_int_huge_digits_bounded(self):
        self.assertEqual(cal._whole_int("9" * 5000, 60), 10 ** 15)
        self.assertEqual(cal._whole_int("-" + "9" * 5000, 60),
                         -(10 ** 15))


class FreeSlotInviteTests(unittest.TestCase):
    def _slots(self, items):
        svc = _Svc(_Events(items=items))
        with mock.patch.object(
                cal, "_service_or_failure", return_value=(svc, "")):
            return cal.find_free_slots("2026-12-23", 60, 8, 20)

    def test_unreplied_invite_busy_disclosed(self):
        invite = _timed(
            "i1", "Pitch", "2026-12-23T08:00:00-05:00",
            "2026-12-23T20:00:00-05:00",
            attendees=[{"self": True,
                        "responseStatus": "needsAction"}])
        result = self._slots([invite])
        self.assertIn("not replied to", result)

    def test_tentative_invite_busy_disclosed(self):
        invite = _timed(
            "i1", "Pitch", "2026-12-23T08:00:00-05:00",
            "2026-12-23T20:00:00-05:00",
            attendees=[{"self": True,
                        "responseStatus": "tentative"}])
        result = self._slots([invite])
        self.assertIn("replied maybe", result)

    def test_unreplied_all_day_disclosed(self):
        invite = {"id": "i1", "summary": "Offsite",
                  "status": "confirmed",
                  "start": {"date": "2026-12-23"},
                  "end": {"date": "2026-12-24"},
                  "attendees": [{"self": True,
                                 "responseStatus": "needsAction"}]}
        result = self._slots([invite])
        self.assertIn("not replied to", result)


class ResolveFragmentTests(unittest.TestCase):
    def test_whitespace_and_hidden_fragment_matches(self):
        items = [_timed("1", "Dentist  Visit")]
        svc = _Svc(_Events(items=items))
        matches, failure = cal._resolve_event(
            svc, "dentist visit", "2026-12-23", "primary")
        self.assertEqual(failure, "")
        self.assertEqual([m["id"] for m in matches], ["1"])
        matches, failure = cal._resolve_event(
            svc, "Dentist\u200b Visit", "2026-12-23", "primary")
        self.assertEqual([m["id"] for m in matches], ["1"])


class DedupeExceptionTests(unittest.TestCase):
    def test_newer_live_beats_stale_cancelled_exception(self):
        exception = _timed(
            "e1", "Standup", status="cancelled",
            iCalUID="u1", recurringEventId="m",
            originalStart={"dateTime": "2026-12-23T10:00:00-05:00"},
            updated="2026-11-01T00:00:00Z")
        live = _timed("e2", "Standup", iCalUID="u1",
                      updated="2026-11-20T00:00:00Z")
        out = cal._dedupe_events(
            [("primary", live), ("primary", exception)], "primary")
        self.assertEqual([(e["id"], e["status"]) for e in out],
                         [("e2", "confirmed")])

    def test_newer_cancelled_exception_still_wins(self):
        exception = _timed(
            "e1", "Standup", status="cancelled",
            iCalUID="u1", recurringEventId="m",
            originalStart={"dateTime": "2026-12-23T10:00:00-05:00"},
            updated="2026-11-20T00:00:00Z")
        live = _timed("e2", "Standup", iCalUID="u1",
                      updated="2026-11-01T00:00:00Z")
        out = cal._dedupe_events(
            [("primary", live), ("primary", exception)], "primary")
        self.assertEqual([(e["id"], e["status"]) for e in out],
                         [("e1", "cancelled")])


class CalendarListShapeTests(unittest.TestCase):
    def test_deselected_hidden_and_no_access_excluded(self):
        calendars = [
            {"id": "primary", "primary": True, "selected": True},
            {"id": "a@example.com", "selected": 0},
            {"id": "b@example.com", "selected": "no"},
            {"id": "c@example.com", "selected": True,
             "hidden": True},
            {"id": "d@example.com", "selected": True,
             "accessRole": "none"},
            {"id": "e@example.com", "selected": "off"},
            {"id": "f@example.com", "selected": True},
        ]
        svc = _Svc(_Events(), calendars=calendars)
        ids, primary, complete = cal._calendar_ids(svc)
        self.assertEqual(ids, ["primary", "f@example.com"])
        self.assertEqual(primary, "primary")
        self.assertTrue(complete)


if __name__ == "__main__":
    unittest.main()
