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
    def __init__(self, response=None):
        self.response = response

    def execute(self):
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
    def __init__(self, events, calendars=None):
        self._events = events
        self.calendars = calendars or [
            {"id": "me@example.com", "primary": True},
            {"id": "family@example.com"}]

    def events(self):
        return self._events

    def calendarList(self):
        calendars = self.calendars

        class _CL:
            def list(self, **kwargs):
                return _Req({"items": calendars})
        return _CL()


def _ev(day="2027-01-05", **kw):
    base = {"id": "1", "summary": "Meet",
            "start": {"dateTime": f"{day}T10:00:00-05:00"},
            "end": {"dateTime": f"{day}T11:00:00-05:00"}}
    base.update(kw)
    return base


def _invite(**kw):
    return _ev(
        organizer={"email": "boss@example.com", "self": False},
        attendees=[{"email": "me@example.com", "self": True,
                    "responseStatus": "accepted"}], **kw)


class ShowsFreeTests(unittest.TestCase):
    def _free(self, items, day="2027-01-05", **kw):
        events = _Events(items=items)
        with mock.patch.object(cal, "_service_or_failure",
                               return_value=(_Svc(events), "")), \
                mock.patch.object(cal, "_fetch_events",
                                  return_value=(items, True)):
            return cal.find_free_slots(day, **kw)

    def test_transparent_and_working_location_do_not_block(self):
        whole = {"start": {"dateTime": "2027-01-05T08:00:00-05:00"},
                 "end": {"dateTime": "2027-01-05T20:00:00-05:00"}}
        result = self._free([
            _ev(transparency="transparent", **whole),
            _ev(id="2", eventType="workingLocation", **whole)])
        self.assertIn("08:00", result)
        self.assertNotIn("day is full", result)

    def test_birthday_allday_does_not_block_but_ooo_does(self):
        result = self._free([{
            "id": "b", "summary": "Mom birthday",
            "eventType": "birthday",
            "start": {"date": "2027-01-05"},
            "end": {"date": "2027-01-06"}}])
        self.assertIn("Free on", result)
        whole = {"start": {"dateTime": "2027-01-05T08:00:00-05:00"},
                 "end": {"dateTime": "2027-01-05T20:00:00-05:00"}}
        result = self._free([_ev(eventType="outOfOffice", **whole)])
        self.assertIn("day is full", result)

    def test_format_names_shown_as_free(self):
        line = cal._format_event(
            _ev(transparency="transparent"),
            datetime.date(2027, 1, 5), False)
        self.assertIn("shown as free", line)

    def test_todays_timed_excludes_shown_free(self):
        now = datetime.datetime.now(cal._local_tz())
        items = []
        for title, extra in (
                ("Free block", {"transparency": "transparent"}),
                ("Home", {"eventType": "workingLocation"}),
                ("Real", {})):
            items.append({
                "id": title, "summary": title,
                "start": {"dateTime": now.isoformat()},
                "end": {"dateTime": (
                    now + datetime.timedelta(hours=1)).isoformat()},
                **extra})
        with mock.patch.object(cal, "_calendar_service_or_none",
                               return_value=_Svc(_Events(items))):
            got = cal.todays_timed_events()
        self.assertEqual([e["title"] for e in got], ["Real"])


class FreeSlotTruthTests(unittest.TestCase):
    def _free(self, items, day="2027-01-05", **kw):
        events = _Events(items=items)
        with mock.patch.object(cal, "_service_or_failure",
                               return_value=(_Svc(events), "")), \
                mock.patch.object(cal, "_fetch_events",
                                  return_value=(items, True)):
            return cal.find_free_slots(day, **kw)

    def test_spring_forward_window_is_real_hours(self):
        result = self._free([], day="2027-03-14",
                            duration_minutes=240,
                            start_hour=0, end_hour=4)
        self.assertIn("only 180 minutes", result)
        result = self._free([], day="2027-03-14",
                            duration_minutes=180,
                            start_hour=0, end_hour=4)
        self.assertIn("00:00", result)
        self.assertIn("04:00", result)

    def test_duration_wider_than_window_named_honestly(self):
        result = self._free([], duration_minutes=480,
                            start_hour=8, end_hour=12)
        self.assertIn("only 240 minutes", result)
        self.assertNotIn("day is full", result)

    def test_end_hour_24_labels_2400(self):
        result = self._free([], start_hour=20, end_hour=24)
        self.assertIn("20:00", result)
        self.assertIn("24:00", result)

    def test_unreadable_end_named_and_treated_as_hour(self):
        result = self._free([_ev(end={"dateTime": "garbage"})])
        self.assertIn("could not be read", result)
        self.assertIn("11:00", result)
        line = cal._format_event(
            _ev(end={"dateTime": "garbage"}),
            datetime.date(2027, 1, 5), False)
        self.assertIn("stored end could not be read", line)


class ShapeTests(unittest.TestCase):
    def test_datetime_date_only_reads_allday(self):
        parsed = cal._event_start({
            "summary": "X",
            "start": {"dateTime": "2027-01-05"},
            "end": {"dateTime": "2027-01-06"}})
        self.assertEqual(parsed[0], "allday")
        self.assertEqual(parsed[1], datetime.date(2027, 1, 5))

    def test_parse_day_offset_converts_to_local_date(self):
        self.assertEqual(cal._parse_day("2026-11-23T01:00+14:00"),
                         datetime.date(2026, 11, 22))
        self.assertEqual(cal._parse_day("2026-11-23T01:00"),
                         datetime.date(2026, 11, 23))

    def test_hidden_and_freebusy_calendars_not_read(self):
        svc = _Svc(_Events(), calendars=[
            {"id": "me@example.com", "primary": True},
            {"id": "hidden@example.com", "selected": False},
            {"id": "fb@example.com", "accessRole": "freeBusyReader"},
            {"id": "family@example.com", "selected": True}])
        ids, primary, complete = cal._calendar_ids(svc)
        self.assertEqual(ids, ["me@example.com", "family@example.com"])
        self.assertEqual(primary, "me@example.com")
        self.assertTrue(complete)

    def test_next_events_begun_allday_does_not_consume_limit(self):
        now = datetime.datetime.now(cal._local_tz())
        begin = now + datetime.timedelta(hours=1)
        items = [{
            "id": "a", "summary": "Holiday",
            "start": {"date": now.date().isoformat()},
            "end": {"date": (now.date()
                             + datetime.timedelta(days=1)).isoformat()}},
            {"id": "m", "summary": "Soon",
             "start": {"dateTime": begin.isoformat()},
             "end": {"dateTime": (
                 begin + datetime.timedelta(hours=1)).isoformat()}}]
        with mock.patch.object(cal, "_calendar_service_or_none",
                               return_value=_Svc(_Events(items))):
            got = cal.next_events(limit=1)
        self.assertEqual([e["title"] for e in got], ["Soon"])


class InviteHonestyTests(unittest.TestCase):
    def test_own_shared_event_still_cancellable(self):
        own = _ev(organizer={"email": "me@example.com", "self": True})
        events = _Events(existing=own)
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")), \
                mock.patch.object(cal, "_get_event",
                                  side_effect=[own, None]):
            result = cal.cancel_event(
                event_id="1", calendar_id="family@example.com")
        self.assertIn("Cancelled", str(result))

    def test_guest_kwargs_only_real_guests(self):
        self.assertEqual(cal._guest_kwargs(
            {"attendees": [{"email": "me@example.com",
                            "self": True}]}), {})
        self.assertEqual(cal._guest_kwargs(
            {"attendees": ["junk"]}), {})
        self.assertEqual(cal._guest_kwargs(
            {"attendees": [{"email": "a@b.com"}]}),
            {"sendUpdates": "all"})

    def test_attendee_semicolons_and_display_name(self):
        emails, error = cal._parse_attendees(
            "a@b.com; Priya <priya@b.com>")
        self.assertEqual(emails, ["a@b.com", "priya@b.com"])
        self.assertIsNone(error)
        emails, error = cal._parse_attendees(["Evil <not-an-email>"])
        self.assertEqual(emails, [])
        self.assertTrue(error)


class CreateTruthTests(unittest.TestCase):
    def _create(self, events, *args):
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")), \
                mock.patch.object(cal, "_fetch_events",
                                  return_value=([], True)):
            return cal.create_event(*args)

    def test_response_mismatch_not_claimed_created(self):
        events = _Events(insert_resp={
            "id": "x", "summary": "Different",
            "start": {"dateTime": "2027-01-01T09:00:00-05:00"},
            "end": {"dateTime": "2027-01-01T10:00:00-05:00"}})
        result = self._create(
            events, "Mine", "2027-02-01T10:00:00",
            "2027-02-01T11:00:00")
        self.assertIn("different event", str(result))
        self.assertNotIn("Event created", str(result))

    def test_partial_response_still_created(self):
        events = _Events(insert_resp={"id": "x"})
        result = self._create(
            events, "Mine", "2027-02-01T10:00:00",
            "2027-02-01T11:00:00")
        self.assertIn("cannot confirm it was created", str(result))

    def test_past_create_and_move_named(self):
        result = self._create(
            _Events(), "Old", "2020-01-01T10:00:00",
            "2020-01-01T11:00:00")
        self.assertIn("already past", str(result))
        events = _Events(existing=_ev())
        with mock.patch.object(cal, "_write_service_or_failure",
                               return_value=(_Svc(events), "")):
            result = cal.reschedule_event(
                event_id="1", new_start="2020-01-01T10:00:00")
        self.assertIn("already past", str(result))

    def test_more_recurrence_phrasings_disclosed(self):
        for title in ("Gym every other Monday", "Twice a week sync",
                      "First Monday of the month club",
                      "Weekdays standup", "Each fortnight review",
                      "Rent every 1st of the month",
                      "Last Friday of each month drinks"):
            self.assertTrue(
                cal._recurrence_phrase_note(title, ""), title)
        for title in ("Monday meeting", "Weekday trip",
                      "First Monday club"):
            self.assertEqual(
                cal._recurrence_phrase_note(title, ""), "", title)


if __name__ == "__main__":
    unittest.main()
