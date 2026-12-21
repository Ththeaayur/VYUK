import datetime
import os
import time
import types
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

        class _CL:
            def list(self, **kwargs):
                if calendars is None:
                    raise RuntimeError("list failed")
                return _Req({"items": calendars})

        return _CL()


def _ev(day="2027-01-05", **kw):
    base = {"id": "1", "summary": "Meet",
            "start": {"dateTime": f"{day}T10:00:00-05:00"},
            "end": {"dateTime": f"{day}T11:00:00-05:00"}}
    base.update(kw)
    return base


class EmptyReadPartialTests(unittest.TestCase):
    def test_today_empty_partial_disclosed(self):
        report = {"complete": False, "scope_note": False,
                  "partial": " (page 2 failed)"}
        with mock.patch.object(
                cal, "_service_or_failure",
                return_value=(object(), None)), \
                mock.patch.object(cal, "_fetch_events_paged",
                                  return_value=([], report)):
            got = cal.todays_schedule()
        self.assertIn("Nothing on your calendar today.", got)
        self.assertIn("Couldn't load all events", got)

    def test_upcoming_empty_partial_disclosed(self):
        report = {"complete": False, "scope_note": False,
                  "partial": " (page 2 failed)"}
        with mock.patch.object(
                cal, "_service_or_failure",
                return_value=(object(), None)), \
                mock.patch.object(cal, "_fetch_events_paged",
                                  return_value=([], report)):
            got = cal.upcoming_events()
        self.assertIn("Couldn't load all events", got)


class FreeSlotHonestyTests(unittest.TestCase):
    def test_unreadable_event_named(self):
        ev = {"id": "1", "summary": "Mystery",
              "start": {"dateTime": "garbage"},
              "end": {"dateTime": "also bad"}}
        with mock.patch.object(
                cal, "_service_or_failure",
                return_value=(object(), None)), \
                mock.patch.object(cal, "_fetch_events",
                                  return_value=([ev], True)):
            got = cal.find_free_slots("2027-01-05", 60, 8, 20)
        self.assertIn("stored time could not be read", got)
        self.assertIn("may miss busy time", got)

    def test_window_already_passed_today(self):
        real = datetime.datetime
        fixed = real(2027, 1, 5, 15, 30,
                     tzinfo=datetime.timezone.utc)

        class FakeDateTime(real):
            @classmethod
            def now(cls, tz=None):
                return fixed.astimezone(tz) if tz else fixed

        fake_module = types.SimpleNamespace(
            datetime=FakeDateTime, date=datetime.date,
            time=datetime.time, timedelta=datetime.timedelta,
            timezone=datetime.timezone)
        with mock.patch.object(
                cal, "_service_or_failure",
                return_value=(object(), None)), \
                mock.patch.object(cal, "_fetch_events",
                                  return_value=([], True)), \
                mock.patch.object(cal, "datetime", fake_module):
            got = cal.find_free_slots("2027-01-05", 60, 8, 9)
        self.assertIn("already passed", got)


class AttendeeParseTests(unittest.TestCase):
    def test_quoted_comma_display_name(self):
        emails, err = cal._parse_attendees(
            '"Smith, John" <john@example.com>, jane@example.com')
        self.assertIsNone(err)
        self.assertEqual(emails,
                         ["john@example.com", "jane@example.com"])

    def test_unquoted_comma_display_name(self):
        emails, err = cal._parse_attendees(
            "Smith, John <john@example.com>")
        self.assertEqual(emails, [])
        self.assertIn("isn't an email address", err)

    def test_list_element_comma_separated(self):
        emails, err = cal._parse_attendees(
            ["a@example.com, b@example.com"])
        self.assertIsNone(err)
        self.assertEqual(emails, ["a@example.com", "b@example.com"])

    def test_apostrophe_name(self):
        emails, err = cal._parse_attendees(
            "O'Brien <ob@example.com>, jane@example.com")
        self.assertIsNone(err)
        self.assertEqual(emails, ["ob@example.com", "jane@example.com"])

    def test_bare_name_still_refused(self):
        emails, err = cal._parse_attendees("Priya, john@example.com")
        self.assertEqual(emails, [])
        self.assertIn("isn't an email address", err)


class HiddenTextTests(unittest.TestCase):
    def test_clean_line_strips_bidi(self):
        self.assertEqual(cal._clean_line("Meet\u202e txt"), "Meet txt")
        self.assertEqual(
            cal._clean_line("A\u200bB\u2066C\x85D"), "ABCD")

    def test_create_refuses_bidi_title(self):
        got = cal.create_event(
            "Meet\u202e", "2027-01-05T10:00:00",
            "2027-01-05T11:00:00")
        self.assertIn("too long or spans lines", str(got))

    def test_format_event_strips_bidi_title(self):
        line = cal._format_event(
            _ev(summary="Meet\u202e (you replied maybe)"),
            datetime.date(2027, 1, 5), False)
        self.assertNotIn("\u202e", line)


class RecurrencePhraseTests(unittest.TestCase):
    def test_missed_phrases(self):
        for phrase in ("every second Monday", "twice a day",
                       "every afternoon", "hourly", "alternate days",
                       "each weekday", "semiannually",
                       "every Mon and Wed"):
            self.assertTrue(
                cal._recurrence_phrase_note(phrase, ""), phrase)

    def test_negated_phrase_no_note(self):
        self.assertEqual(
            cal._recurrence_phrase_note("not weekly, one-off", ""), "")

    def test_real_phrase_beside_negation(self):
        self.assertTrue(
            cal._recurrence_phrase_note("weekly, not daily", ""))


class OverflowTests(unittest.TestCase):
    def test_parse_dt_overflow_returns_none(self):
        self.assertIsNone(
            cal._parse_event_dt("9999-12-31T23:00:00-05:00"))

    def test_day_bounds_max(self):
        start, end = cal._day_bounds(datetime.date.max)
        self.assertEqual(start.date(), datetime.date.max)
        self.assertEqual(end.date(), datetime.date.max)

    def test_allday_max_no_crash(self):
        parsed = cal._event_start(
            {"start": {"date": "9999-12-31"},
             "end": {"date": "9999-12-31"}})
        self.assertEqual(parsed[0], "allday")
        self.assertIsNone(parsed[2])

    def test_reschedule_allday_too_far(self):
        target = {"id": "1", "summary": "Trip",
                  "start": {"date": "2027-01-05"},
                  "end": {"date": "2027-01-07"}}
        events = _Events(existing=target)
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(_Svc(events), None)):
            got = cal.reschedule_event(
                event_id="1", new_start="9999-12-31")
        self.assertIn("too far ahead", str(got))
        self.assertEqual(events.patched, [])


class CalendarListShapeTests(unittest.TestCase):
    def test_selected_false_string_and_freebusy_case(self):
        svc = _Svc(_Events(), calendars=[
            {"id": "me@example.com", "primary": "true"},
            {"id": "hidden@example.com", "selected": "false"},
            {"id": "fb@example.com", "accessRole": "FreeBusyReader"},
            {"id": "family@example.com"}])
        ids, primary, complete = cal._calendar_ids(svc)
        self.assertEqual(ids, ["me@example.com", "family@example.com"])
        self.assertEqual(primary, "me@example.com")
        self.assertTrue(complete)


class ResolveExactTests(unittest.TestCase):
    def test_exact_title_wins_over_fragment(self):
        items = [_ev(id="1", summary="Dentist"),
                 _ev(id="2", summary="Dentist follow-up call")]
        with mock.patch.object(
                cal, "_fetch_events_paged",
                return_value=(items, {"complete": True})):
            matches, failure = cal._resolve_event(
                object(), "Dentist", "2027-01-05", "primary")
        self.assertEqual(failure, "")
        self.assertEqual([m["id"] for m in matches], ["1"])


class TimezoneAndGuestShapeTests(unittest.TestCase):
    def test_padded_timezone_name_honoured(self):
        got = cal._parse_event_dt(
            "2027-06-05T09:00:00", " Europe/London ")
        self.assertEqual(got.hour, 4)

    def test_guest_kwargs_self_true_string(self):
        self.assertEqual(cal._guest_kwargs(
            {"attendees": [{"email": "me@example.com",
                            "self": "true"}]}), {})
        self.assertEqual(cal._guest_kwargs(
            {"attendees": [{"email": "guest@example.com",
                            "self": False}]}),
            {"sendUpdates": "all"})

    def test_attendee_copy_organizer_without_self(self):
        target = {"organizer": {"email": "boss@example.com"}}
        self.assertTrue(cal._is_attendee_copy(target, "primary"))

    def test_attendee_copy_list_failure_fails_closed(self):
        target = {"organizer": {"email": "boss@example.com",
                                "self": False}}
        svc = _Svc(_Events(), calendars=None)
        self.assertTrue(cal._is_attendee_copy(
            target, "me@example.com", svc))

    def test_invalid_date_falls_back_to_datetime(self):
        parsed = cal._event_start(
            {"start": {"date": "2027-13-40",
                       "dateTime": "2027-01-05T10:00:00-05:00"},
             "end": {"dateTime": "2027-01-05T11:00:00-05:00"}})
        self.assertEqual(parsed[0], "timed")

    def test_calendar_id_stripped_on_create(self):
        events = _Events()
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(_Svc(events), None)):
            got = cal.create_event(
                "Meet", "2027-01-05T10:00:00",
                "2027-01-05T11:00:00", calendar_id=" primary ")
        self.assertIn("Event created", str(got))
        self.assertEqual(events.inserted[0]["calendarId"], "primary")


if __name__ == "__main__":
    unittest.main()
