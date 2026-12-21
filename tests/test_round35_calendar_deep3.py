import datetime
import os
import time
import unittest
from unittest import mock

os.environ["TZ"] = "America/New_York"
if hasattr(time, "tzset"):
    time.tzset()

from core import google_services_calendar as cal


class _Req:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error

    def execute(self):
        if self.error is not None:
            raise self.error
        return self.response


class _Events:
    def __init__(self, items=None, existing=None, insert_resp=None):
        self.items = items or []
        self.existing = existing or {}
        self.inserted = []
        self.patched = []
        self.deleted = []
        self.insert_resp = insert_resp

    def insert(self, **kwargs):
        self.inserted.append(kwargs)
        if self.insert_resp is not None:
            return _Req(self.insert_resp)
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
    def __init__(self, events, primary="me@example.com"):
        self._events = events
        self.primary = primary

    def events(self):
        return self._events

    def calendarList(self):
        primary = self.primary

        class _CL:
            def list(self, **kwargs):
                return _Req({"items": [
                    {"id": primary, "primary": True},
                    {"id": "family@example.com"}]})
        return _CL()


def _ev(**kw):
    base = {"id": "1", "summary": "Meet",
            "start": {"dateTime": "2030-12-20T10:00:00-05:00"},
            "end": {"dateTime": "2030-12-20T11:00:00-05:00"}}
    base.update(kw)
    return base


def _invite(**kw):
    return _ev(
        organizer={"email": "boss@example.com", "self": False},
        attendees=[
            {"email": "me@example.com", "self": True,
             "responseStatus": "accepted"}], **kw)


class InvitePrimaryIdTests(unittest.TestCase):
    def test_cancel_invite_by_actual_primary_id_declines(self):
        events = _Events(existing=_invite())
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.cancel_event(
                event_id="1", calendar_id="me@example.com")
        self.assertIn("Declined", result)
        self.assertEqual(events.deleted, [])

    def test_reschedule_invite_by_actual_primary_id_refuses(self):
        events = _Events(existing=_invite())
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.reschedule_event(
                event_id="1", calendar_id="me@example.com",
                new_start="2026-12-20T12:00:00")
        self.assertIn("someone else's invite", str(result))
        self.assertEqual(events.patched, [])


class StructuredShapeTests(unittest.TestCase):
    def test_hostile_event_shapes_do_not_crash(self):
        for event in (
                {"summary": "x", "start": "2026-12-20"},
                {"summary": "x", "start": {"dateTime": 123}},
                {"summary": "x", "start": {"date": 20261220}},
                "not a dict"):
            self.assertIsNone(cal._event_start(event), event)

    def test_next_events_nontext_title_location(self):
        events = _Events(items=[_ev(summary=123, location=456)])
        with mock.patch.object(cal, "_calendar_service_or_none",
                               return_value=_Svc(events)):
            got = cal.next_events()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["title"], "123")
        self.assertEqual(got[0]["location"], "456")

    def test_range_span_bounded(self):
        big = {"id": "b", "summary": "Long",
               "start": {"date": "2026-01-01"},
               "end": {"date": "9999-12-31"}}
        events = _Events(items=[big])
        with mock.patch.object(cal, "_calendar_service_or_none",
                               return_value=_Svc(events)):
            got = cal.events_in_range(
                datetime.date(2026, 1, 1),
                datetime.date(9999, 12, 30), limit=5)
        self.assertEqual(got, [])


class FreeSlotTests(unittest.TestCase):
    def _free(self, items, complete=True, day="2030-12-20", **kw):
        events = _Events(items=items)
        with mock.patch.object(cal, "_service_or_failure",
                               return_value=(_Svc(events), "")), \
                mock.patch.object(cal, "_fetch_events",
                                  return_value=(items, complete)):
            return cal.find_free_slots(day, **kw)

    def test_reversed_end_blocks_an_hour_and_is_named(self):
        result = self._free(
            [_ev(end={"dateTime": "2030-12-20T09:00:00-05:00"})],
            duration_minutes=60, start_hour=8, end_hour=20)
        self.assertIn("08:00", result)
        self.assertIn("stored end is not after", result)
        self.assertIn("11:00", result)
        self.assertNotIn("08:00\u201320:00", result)

    def test_past_day_named(self):
        result = self._free([], day="2020-01-01")
        self.assertIn("in the past", result)

    def test_allday_title_flattened_and_partial_named(self):
        result = self._free(
            [{"id": "a", "summary": "Holiday\nFake free",
              "start": {"date": "2030-12-20"},
              "end": {"date": "2026-12-21"}}], complete=False)
        self.assertNotIn("\n", result)
        self.assertIn("couldn't be read", result)

    def test_shape_args_take_defaults(self):
        result = self._free([], duration_minutes=True,
                            start_hour=8.5, end_hour="x")
        self.assertIn("60 minutes", result)


class DedupeAndTimezoneTests(unittest.TestCase):
    def test_exception_beats_newer_master_copy(self):
        master = _ev(id="m", iCalUID="u",
                     recurrence=["RRULE:FREQ=WEEKLY"],
                     updated="2026-12-19T00:00:00Z")
        moved = _ev(
            id="m_1", iCalUID="u", recurringEventId="m",
            originalStart={
                "dateTime": "2030-12-20T10:00:00-05:00"},
            start={"dateTime": "2030-12-20T15:00:00-05:00"},
            end={"dateTime": "2030-12-20T16:00:00-05:00"},
            updated="2026-12-18T00:00:00Z")
        out = cal._dedupe_events(
            [("primary", moved), ("shared", master)], "primary")
        self.assertEqual([o["id"] for o in out], ["m_1"])

    def test_floating_gap_and_ambiguous_named(self):
        for value, note in (
                ("2026-03-08T02:30:00", "does not happen"),
                ("2026-11-01T01:30:00", "happens twice")):
            event = _ev(start={"dateTime": value,
                               "timeZone": "America/New_York"})
            line = cal._format_event(
                event, datetime.date(2026, 12, 20), False)
            self.assertIn(note, line, value)


class RecurrencePhraseTests(unittest.TestCase):
    def test_more_recurrence_phrasings_disclosed(self):
        for title in ("Gym every 2 weeks", "Standup each Monday",
                      "Book club on Mondays", "Quarterly review",
                      "Biweekly sync", "Dentist annual check",
                      "Each day journal"):
            self.assertTrue(
                cal._recurrence_phrase_note(title, ""), title)

    def test_plain_titles_still_quiet(self):
        for title in ("Monday meeting", "Dentist", "Annual leave"):
            self.assertEqual(
                cal._recurrence_phrase_note(title, ""), "", title)


class ResolveHonestyTests(unittest.TestCase):
    def test_no_match_names_search_window(self):
        events = _Events(items=[])
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.cancel_event(event="Future thing")
        self.assertIn("next 7 days", str(result))

    def test_incomplete_walk_refuses_single_match(self):
        events = _Events(items=[_ev()])
        report = {"complete": False, "scope_note": False,
                  "partial": " (stopped early)"}
        with mock.patch.object(cal, "_fetch_events_paged",
                               return_value=([_ev()], report)):
            matches, failure = cal._resolve_event(
                _Svc(events), "Meet", "", "primary")
        self.assertEqual(matches, [])
        self.assertIn("couldn't read all", failure)

    def test_series_ambiguity_named(self):
        items = [_ev(id=str(i), recurringEventId="series")
                 for i in range(2)]
        line = cal._ambiguous_line(items)
        self.assertIn("one repeating series", line)


class WriteShapeTests(unittest.TestCase):
    def test_nontext_write_args_refuse_plainly(self):
        for result in (
                cal.cancel_event(event=123),
                cal.reschedule_event(
                    event_id=123,
                    new_start="2026-12-20T10:00:00"),
                cal.update_calendar_event(event_id="1", title=123)):
            self.assertTrue(str(result))

    def test_update_caps_match_create(self):
        for kwargs in (dict(title="A\nFake"),
                       dict(description="x" * 8001),
                       dict(location="Room\nFake")):
            events = _Events(existing=_ev())
            with mock.patch.object(
                    cal, "_write_service_or_failure",
                    return_value=(_Svc(events), "")):
                result = cal.update_calendar_event(
                    event_id="1", **kwargs)
            self.assertTrue(str(result), kwargs)
            self.assertEqual(events.patched, [], kwargs)

    def test_create_nontext_calendar_and_odd_response(self):
        self.assertTrue(str(cal.create_event(
            "X", "2026-12-20T10:00:00", "2026-12-20T11:00:00",
            calendar_id=123)))
        events = _Events(insert_resp=["weird"])
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.create_event(
                "X", "2026-12-20T10:00:00",
                "2026-12-20T11:00:00")
        self.assertIn("cannot confirm it was created", str(result))

    def test_parse_day_garbage_refused(self):
        self.assertIsNone(cal._parse_day("2026-11-23garbage"))
        self.assertIsNone(cal._parse_day(123))
        self.assertEqual(cal._parse_day("2026-11-23"),
                         datetime.date(2026, 11, 23))


class UpcomingFilterTests(unittest.TestCase):
    def test_declined_do_not_consume_limit(self):
        now = datetime.datetime.now(cal._local_tz())
        items = []
        for i in range(3):
            begin = now + datetime.timedelta(hours=i + 1)
            items.append(_ev(
                id=f"d{i}", summary=f"Declined {i}",
                start={"dateTime": begin.isoformat()},
                end={"dateTime": (begin + datetime.timedelta(
                    minutes=30)).isoformat()},
                attendees=[{"self": True,
                            "responseStatus": "declined"}]))
        begin = now + datetime.timedelta(hours=5)
        items.append(_ev(
            id="real", summary="Real meeting",
            start={"dateTime": begin.isoformat()},
            end={"dateTime": (begin + datetime.timedelta(
                minutes=30)).isoformat()}))
        events = _Events(items=items)
        with mock.patch.object(cal, "_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.upcoming_events(days=2, limit=2)
        self.assertIn("Real meeting", result)


class AttendeeShapeTests(unittest.TestCase):
    def test_local_part_dot_rules(self):
        for value in ([".a@b.com"], ["a.@b.com"], ["a..b@b.com"],
                      ["a<b@b.com"]):
            emails, error = cal._parse_attendees(value)
            self.assertEqual(emails, [], value)
            self.assertTrue(error, value)
        emails, error = cal._parse_attendees(["a.b+c@b.com"])
        self.assertEqual(emails, ["a.b+c@b.com"])
        self.assertIsNone(error)


if __name__ == "__main__":
    unittest.main()
