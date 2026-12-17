import datetime
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from core import google_services_calendar as cal

UTC = datetime.timezone.utc
NY = ZoneInfo("America/New_York")


class _Req:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error

    def execute(self):
        if self.error is not None:
            raise self.error
        return self.response


class _Events:
    def __init__(self, existing=None, items=None,
                 cancelled_after_delete=False):
        self.existing = existing or {}
        self.items = items or []
        self.cancelled_after_delete = cancelled_after_delete
        self.inserted = []
        self.deleted = []
        self.patched = []

    def insert(self, **kwargs):
        self.inserted.append(kwargs)
        return _Req(dict(kwargs["body"], id="new-1"))

    def get(self, **kwargs):
        if self.deleted:
            if self.cancelled_after_delete:
                return _Req(dict(self.existing, status="cancelled"))
            return _Req(error=Exception("404 not found"))
        return _Req(self.existing)

    def delete(self, **kwargs):
        self.deleted.append(kwargs)
        return _Req({})

    def patch(self, **kwargs):
        self.patched.append(kwargs)
        merged = dict(self.existing)
        merged.update(kwargs["body"])
        self.existing = merged
        return _Req(merged)

    def list(self, **kwargs):
        return _Req({"items": self.items})


class _Svc:
    def __init__(self, events):
        self._events = events

    def events(self):
        return self._events

    def calendarList(self):
        class _List:
            def list(self, **kwargs):
                return _Req({"items": [
                    {"id": "primary", "primary": True}]})
        return _List()


def _ev(eid, summary, start, end, **extra):
    event = {"id": eid, "summary": summary,
             "start": start, "end": end}
    event.update(extra)
    return event


def _master():
    return _ev(
        "series1", "Standup",
        {"dateTime": "2026-12-14T09:00:00-05:00",
         "timeZone": "America/New_York"},
        {"dateTime": "2026-12-14T09:15:00-05:00",
         "timeZone": "America/New_York"},
        recurrence=["RRULE:FREQ=WEEKLY;BYDAY=MO,WE,FR"])


def _instance(**extra):
    base = {"recurringEventId": "series1",
            "originalStart": {"dateTime": "2026-12-21T09:00:00-05:00"}}
    base.update(extra)
    return _ev(
        "i1", "Standup",
        {"dateTime": "2026-12-21T09:00:00-05:00"},
        {"dateTime": "2026-12-21T09:15:00-05:00"}, **base)


class SeriesScopeTests(unittest.TestCase):
    def test_master_cancel_refused_nothing_deleted(self):
        svc = _Svc(_Events(_master()))
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.cancel_event(event_id="series1")
        self.assertIn("whole repeating series", str(result))
        self.assertEqual(svc._events.deleted, [])

    def test_master_update_and_reschedule_refused(self):
        for call in (
                lambda: cal.update_calendar_event(
                    event_id="series1", title="Sync"),
                lambda: cal.reschedule_event(
                    event_id="series1",
                    new_start="2026-12-21T10:00:00")):
            svc = _Svc(_Events(_master()))
            with mock.patch.object(
                    cal, "_write_service_or_failure",
                    return_value=(svc, "")):
                result = call()
            self.assertIn("whole repeating series", str(result))
            self.assertEqual(svc._events.patched, [])

    def test_instance_writes_still_work_and_disclose(self):
        svc = _Svc(_Events(_instance()))
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.update_calendar_event(
                event_id="i1", title="Long standup")
        self.assertIn("one occurrence", result)
        self.assertEqual(len(svc._events.patched), 1)

    def test_already_cancelled_target_refused(self):
        svc = _Svc(_Events(_instance(status="cancelled")))
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.cancel_event(event_id="i1")
        self.assertIn("already cancelled", str(result))
        self.assertEqual(svc._events.deleted, [])

    def test_declined_target_update_refused_cancel_allowed(self):
        declined = _instance(attendees=[
            {"self": True, "responseStatus": "declined"}])
        svc = _Svc(_Events(declined))
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.update_calendar_event(
                event_id="i1", title="Sync")
        self.assertIn("declined", str(result))
        self.assertEqual(svc._events.patched, [])
        svc = _Svc(_Events(declined))
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.cancel_event(event_id="i1")
        self.assertIn("Cancelled", result)
        self.assertEqual(len(svc._events.deleted), 1)

    def test_cancel_instance_cancelled_exception_is_proof(self):
        svc = _Svc(_Events(_instance(),
                           cancelled_after_delete=True))
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.cancel_event(event_id="i1")
        self.assertIn("Cancelled", result)
        self.assertIn("one occurrence", result)


class ResolveExceptionTests(unittest.TestCase):
    def test_cancelled_exception_not_ambiguous_phantom(self):
        items = [_instance(status="cancelled"), _instance(id="i2")]
        svc = _Svc(_Events({}, items))
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.cancel_event(
                event="Standup", date="2026-12-21")
        self.assertIn("Cancelled", result)
        self.assertEqual(
            svc._events.deleted[0]["eventId"], "i2")

    def test_only_cancelled_match_says_already_cancelled(self):
        svc = _Svc(_Events({}, [_instance(status="cancelled")]))
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.reschedule_event(
                event="Standup", date="2026-12-21",
                new_start="2026-12-21T10:00:00")
        self.assertIn("already cancelled", str(result))
        self.assertEqual(svc._events.patched, [])

    def test_only_declined_match_update_says_declined(self):
        declined = _instance(attendees=[
            {"self": True, "responseStatus": "declined"}])
        svc = _Svc(_Events({}, [declined]))
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.update_calendar_event(
                event="Standup", date="2026-12-21", title="Sync")
        self.assertIn("declined", str(result))
        self.assertEqual(svc._events.patched, [])


class CreateShapeTests(unittest.TestCase):
    def test_all_day_date_pair_creates_all_day(self):
        svc = _Svc(_Events())
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.create_event(
                "Holiday", "2026-12-25", "2026-12-25")
        body = svc._events.inserted[0]["body"]
        self.assertEqual(body["start"], {"date": "2026-12-25"})
        self.assertEqual(body["end"], {"date": "2026-12-26"})
        self.assertIn("All day", result)

    def test_all_day_multiday_span_kept(self):
        svc = _Svc(_Events())
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            cal.create_event("Trip", "2026-12-25", "2026-12-28")
        body = svc._events.inserted[0]["body"]
        self.assertEqual(body["end"], {"date": "2026-12-28"})

    def test_mixed_date_and_time_refused(self):
        svc = _Svc(_Events())
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.create_event(
                "Holiday", "2026-12-25", "2026-12-26T10:00:00")
        self.assertIn("both dates", result)
        self.assertEqual(svc._events.inserted, [])

    def test_recurrence_phrasing_discloses_single_event(self):
        svc = _Svc(_Events())
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.create_event(
                "Standup every Monday",
                "2026-12-21T09:00:00", "2026-12-21T09:15:00")
        self.assertIn("single event", result)
        self.assertIn("repeating events cannot be created", result)

    def test_plain_title_no_recurrence_note(self):
        svc = _Svc(_Events())
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.create_event(
                "Dentist",
                "2026-12-21T09:00:00", "2026-12-21T09:30:00")
        self.assertNotIn("single event", result)

    def test_reschedule_timed_to_date_only_refused(self):
        svc = _Svc(_Events(_instance()))
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.reschedule_event(
                event_id="i1", new_start="2026-12-22")
        self.assertIn("timed event", str(result))
        self.assertEqual(svc._events.patched, [])


class MultiDayTests(unittest.TestCase):
    def test_multiday_timed_format_names_both_days(self):
        tz = cal._local_tz()
        begin = datetime.datetime(2026, 12, 16, 23, 0, tzinfo=tz)
        finish = datetime.datetime(2026, 12, 18, 1, 0, tzinfo=tz)
        event = _ev("t", "Conference",
                    {"dateTime": begin.isoformat()},
                    {"dateTime": finish.isoformat()})
        line = cal._format_event(
            event, datetime.date(2026, 12, 17), False)
        self.assertIn("23:00 Wed 16 Dec", line)
        self.assertIn("01:00 Fri 18 Dec", line)

    def test_range_expands_multiday_timed_per_day(self):
        tz = cal._local_tz()
        begin = datetime.datetime(2026, 12, 16, 23, 0, tzinfo=tz)
        finish = datetime.datetime(2026, 12, 18, 1, 0, tzinfo=tz)
        event = _ev("t", "Conference",
                    {"dateTime": begin.isoformat()},
                    {"dateTime": finish.isoformat()},
                    recurringEventId="series")
        svc = _Svc(_Events({}, [event]))
        with mock.patch.object(
                cal, "_calendar_service_or_none", return_value=svc):
            got = cal.events_in_range(
                datetime.date(2026, 12, 16),
                datetime.date(2026, 12, 18))
        self.assertEqual(
            [item["start"].date().isoformat() for item in got],
            ["2026-12-16", "2026-12-17", "2026-12-18"])
        self.assertTrue(all(item["recurring"] for item in got))
        self.assertEqual(got[1]["event_start"], begin)
        self.assertEqual(got[1]["event_end"], finish)
        self.assertEqual(got[1]["start"].hour, 0)

    def test_range_event_ending_at_midnight_not_next_day(self):
        tz = cal._local_tz()
        begin = datetime.datetime(2026, 12, 16, 22, 0, tzinfo=tz)
        finish = datetime.datetime(2026, 12, 17, 0, 0, tzinfo=tz)
        event = _ev("t", "Late",
                    {"dateTime": begin.isoformat()},
                    {"dateTime": finish.isoformat()})
        svc = _Svc(_Events({}, [event]))
        with mock.patch.object(
                cal, "_calendar_service_or_none", return_value=svc):
            got = cal.events_in_range(
                datetime.date(2026, 12, 16),
                datetime.date(2026, 12, 18))
        self.assertEqual(len(got), 1)

    def test_zero_length_allday_normalised(self):
        event = _ev("h", "Holiday", {"date": "2026-12-21"},
                    {"date": "2026-12-21"})
        kind, begin, finish = cal._event_start(event)
        self.assertEqual(kind, "allday")
        self.assertEqual(finish, begin + datetime.timedelta(days=1))
        svc = _Svc(_Events({}, [event]))
        with mock.patch.object(
                cal, "_service_or_failure", return_value=(svc, "")):
            result = cal.find_free_slots("2026-12-21")
        self.assertIn("all-day event", result)


class DstTests(unittest.TestCase):
    def test_local_day_window_dst_lengths(self):
        with mock.patch(
                "core.daily_helpers.local_zoneinfo",
                return_value=NY):
            start, end = cal._local_day_window(
                datetime.datetime(2026, 3, 8, 12, tzinfo=NY))
            self.assertEqual(
                (end.astimezone(UTC)
                 - start.astimezone(UTC)).total_seconds(),
                23 * 3600)
            start, end = cal._local_day_window(
                datetime.datetime(2026, 11, 1, 12, tzinfo=NY))
            self.assertEqual(
                (end.astimezone(UTC)
                 - start.astimezone(UTC)).total_seconds(),
                25 * 3600)

    def test_todays_timed_events_uses_day_window(self):
        window = (
            datetime.datetime(2026, 3, 8, tzinfo=NY),
            datetime.datetime(2026, 3, 9, tzinfo=NY))
        svc = _Svc(_Events({}, []))
        with mock.patch.object(
                cal, "_calendar_service_or_none", return_value=svc), \
                mock.patch.object(
                    cal, "_local_day_window", return_value=window), \
                mock.patch.object(
                    cal, "_fetch_events",
                    return_value=([], True)) as fetch:
            cal.todays_timed_events()
        fetch.assert_called_once_with(svc, window[0], window[1])

    def test_free_slots_spring_gap_hour_not_offered(self):
        busy = _ev(
            "b", "Busy",
            {"dateTime": "2026-03-08T03:00:00-04:00"},
            {"dateTime": "2026-03-08T04:00:00-04:00"})
        svc = _Svc(_Events({}, [busy]))
        with mock.patch.object(cal, "_local_tz", return_value=NY), \
                mock.patch.object(
                    cal, "_service_or_failure",
                    return_value=(svc, "")), \
                mock.patch.object(
                    cal, "_fetch_events",
                    return_value=([busy], True)):
            result = cal.find_free_slots(
                "2026-03-08", duration_minutes=60,
                start_hour=2, end_hour=6)
        self.assertIn("04:00", result)
        self.assertNotIn("02:00", result)

    def test_day_bounds_fall_back_covers_last_hour(self):
        with mock.patch.object(cal, "_local_tz", return_value=NY):
            start, end = cal._day_bounds(datetime.date(2026, 11, 1))
        self.assertEqual(end.hour, 23)
        self.assertEqual(
            end.utcoffset(), datetime.timedelta(hours=-5))
        self.assertEqual(
            (end.astimezone(UTC)
             - start.astimezone(UTC)).total_seconds(),
            25 * 3600 - 1)


class ReadHonestyTests(unittest.TestCase):
    def test_upcoming_truncation_disclosed(self):
        tz = cal._local_tz()
        items = []
        for n in range(3):
            begin = datetime.datetime.now(tz) + datetime.timedelta(
                days=n + 1)
            items.append(_ev(
                f"i{n}", "Daily",
                {"dateTime": begin.isoformat()},
                {"dateTime": (begin + datetime.timedelta(
                    minutes=15)).isoformat()},
                recurringEventId="series"))
        svc = _Svc(_Events({}, items))
        report = {"complete": True, "scope_note": False,
                  "partial": ""}
        with mock.patch.object(
                cal, "_service_or_failure", return_value=(svc, "")), \
                mock.patch.object(
                    cal, "_fetch_events_paged",
                    return_value=(items, report)):
            result = cal.upcoming_events(days=14, limit=2)
        self.assertIn("Showing the first 2 of 3", result)

    def test_next_events_carry_end_and_recurring(self):
        tz = cal._local_tz()
        begin = datetime.datetime.now(tz) + datetime.timedelta(
            hours=1)
        event = _ev(
            "i1", "Standup",
            {"dateTime": begin.isoformat()},
            {"dateTime": (begin + datetime.timedelta(
                minutes=15)).isoformat()},
            recurringEventId="series")
        svc = _Svc(_Events({}, [event]))
        with mock.patch.object(
                cal, "_calendar_service_or_none", return_value=svc):
            got = cal.next_events(within_hours=24, limit=5)
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0]["recurring"])
        self.assertEqual(
            got[0]["end"] - got[0]["start"],
            datetime.timedelta(minutes=15))


if __name__ == "__main__":
    unittest.main()
