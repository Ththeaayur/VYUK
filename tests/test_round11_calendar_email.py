import base64
import calendar as _calendar
import datetime
import pathlib
import tempfile
import unittest
from email import message_from_bytes
from unittest import mock
from zoneinfo import ZoneInfo

from core import email_draft_store
from core import google_services_calendar as cal
from core import google_services_gmail as gmail
from core.scheduler import ProactiveScheduler, _next_future_occurrence

UTC = datetime.timezone.utc
NY = ZoneInfo("America/New_York")
KOLKATA = ZoneInfo("Asia/Kolkata")


def _resolve(wall, tz):
    first = wall.replace(tzinfo=tz, fold=0)
    utc = first.astimezone(UTC)
    if utc.astimezone(tz).replace(tzinfo=None) == wall:
        return utc
    second = wall.replace(tzinfo=tz, fold=1).astimezone(UTC)
    if second.astimezone(tz).replace(tzinfo=None) == wall:
        return utc
    return _resolve(wall + (utc - second), tz)


def reference_expand(start_wall, tz, freq, count, interval=1,
                     byday=None, bysetpos=None, exdates=()):
    out = []
    wall = start_wall
    guard = 0
    while len(out) < count and guard < 500:
        guard += 1
        candidates = []
        if freq == "DAILY":
            candidates = [wall]
            wall = wall + datetime.timedelta(days=interval)
        elif freq == "WEEKLY":
            monday = wall.date() - datetime.timedelta(
                days=wall.weekday())
            days = byday if byday is not None else [wall.weekday()]
            for weekday in sorted(days):
                day = monday + datetime.timedelta(days=weekday)
                cand = datetime.datetime.combine(day, wall.time())
                if cand >= start_wall:
                    candidates.append(cand)
            wall = wall + datetime.timedelta(weeks=interval)
        elif freq == "MONTHLY":
            if byday is not None and bysetpos is not None:
                hits = []
                last = _calendar.monthrange(wall.year, wall.month)[1]
                for day_number in range(1, last + 1):
                    day = datetime.date(wall.year, wall.month,
                                        day_number)
                    if day.weekday() in byday:
                        hits.append(datetime.datetime.combine(
                            day, wall.time()))
                for pos in bysetpos:
                    index = pos - 1 if pos > 0 else len(hits) + pos
                    if 0 <= index < len(hits):
                        candidates.append(hits[index])
            else:
                last = _calendar.monthrange(wall.year, wall.month)[1]
                candidates = [wall.replace(
                    day=min(start_wall.day, last))]
            total = wall.year * 12 + wall.month - 1 + interval
            year, month0 = divmod(total, 12)
            last = _calendar.monthrange(year, month0 + 1)[1]
            wall = wall.replace(year=year, month=month0 + 1,
                                day=min(start_wall.day, last))
        elif freq == "YEARLY":
            try:
                candidates = [datetime.datetime(
                    wall.year, start_wall.month, start_wall.day,
                    wall.hour, wall.minute, wall.second)]
            except ValueError:
                candidates = []
            wall = wall.replace(year=wall.year + interval, day=1)
        for cand in candidates:
            if cand < start_wall:
                continue
            resolved = _resolve(cand, tz)
            if resolved in exdates:
                continue
            out.append(resolved)
            if len(out) >= count:
                break
    return out


class _Req:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error

    def execute(self):
        if self.error is not None:
            raise self.error
        return self.response


class RecurrenceReferenceTests(unittest.TestCase):
    def test_reference_bysetpos_last_friday(self):
        got = reference_expand(
            datetime.datetime(2026, 1, 30, 9, 0), UTC, "MONTHLY",
            3, byday=[4], bysetpos=[-1])
        self.assertEqual(
            [item.date().isoformat() for item in got],
            ["2026-01-30", "2026-02-27", "2026-03-27"])

    def test_reference_weekly_byday_exdate_dst(self):
        start = datetime.datetime(2026, 3, 2, 2, 30)
        exdate = _resolve(datetime.datetime(2026, 3, 9, 2, 30), NY)
        got = reference_expand(
            start, NY, "WEEKLY", 4, byday=[0, 2],
            exdates={exdate})
        walls = [item.astimezone(NY).strftime("%m-%d %H:%M")
                 for item in got]
        self.assertEqual(walls, ["03-02 02:30", "03-04 02:30",
                                 "03-11 02:30", "03-16 02:30"])

    def test_reference_yearly_leap_day_skips(self):
        got = reference_expand(
            datetime.datetime(2024, 2, 29, 9, 0), UTC, "YEARLY", 2)
        self.assertEqual(
            [item.date().isoformat() for item in got],
            ["2024-02-29", "2028-02-29"])

    def test_scheduler_monthly_matches_reference_sequential_and_jump(self):
        start = datetime.datetime(2026, 1, 31, 9, 0)
        expected = reference_expand(start, KOLKATA, "MONTHLY", 6)
        last = _resolve(start, KOLKATA)
        sequential = [last]
        for _ in range(5):
            last = _next_future_occurrence(
                last, last + datetime.timedelta(seconds=1),
                "monthly", KOLKATA, start)
            sequential.append(last)
        self.assertEqual(sequential, expected)
        jumped = _next_future_occurrence(
            expected[0], expected[4] + datetime.timedelta(seconds=1),
            "monthly", KOLKATA, start)
        self.assertEqual(jumped, expected[5])

    def test_scheduler_daily_dst_anchor_restored(self):
        start = datetime.datetime(2026, 3, 7, 2, 30)
        expected = reference_expand(start, NY, "DAILY", 4)
        last = _resolve(start, NY)
        sequential = [last]
        for _ in range(3):
            last = _next_future_occurrence(
                last, last + datetime.timedelta(seconds=1),
                "daily", NY, start)
            sequential.append(last)
        self.assertEqual(sequential, expected)
        self.assertEqual(
            sequential[1].astimezone(NY).strftime("%H:%M"), "03:30")
        self.assertEqual(
            sequential[2].astimezone(NY).strftime("%H:%M"), "02:30")

    def test_scheduler_anchor_persists_across_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = str(pathlib.Path(tmp) / "store.json")
            now = [datetime.datetime(2026, 1, 1, tzinfo=UTC)]
            first = ProactiveScheduler(
                store_path=path, tz=KOLKATA,
                now_fn=lambda: now[0])
            first.add_reminder(
                "rent", datetime.datetime(2026, 1, 31, 9, 0),
                "rent", repeat=True, repeat_kind="monthly")
            second = ProactiveScheduler(
                store_path=path, tz=KOLKATA,
                now_fn=lambda: datetime.datetime(
                    2026, 2, 28, 4, 0, tzinfo=UTC))
            second._load_and_apply_policy(
                datetime.datetime(2026, 2, 28, 4, 0, tzinfo=UTC))
            second._tick(datetime.datetime(
                2026, 2, 28, 4, 0, tzinfo=UTC))
            self.assertEqual(
                second._reminders[0].fire_at.astimezone(
                    KOLKATA).date().isoformat(),
                "2026-03-31")


def _event(eid, summary, start, end, **extra):
    event = {"id": eid, "summary": summary,
             "start": start, "end": end}
    event.update(extra)
    return event


class CalendarInstanceTests(unittest.TestCase):
    def test_floating_time_uses_event_timezone(self):
        event = _event(
            "1", "Call",
            {"dateTime": "2026-12-16T09:00:00",
             "timeZone": "America/New_York"},
            {"dateTime": "2026-12-16T10:00:00",
             "timeZone": "America/New_York"})
        kind, begin, finish = cal._event_start(event)
        self.assertEqual(kind, "timed")
        self.assertEqual(begin.astimezone(UTC).hour, 14)
        self.assertEqual(finish.astimezone(UTC).hour, 15)

    def test_declined_and_cancelled_not_visible(self):
        declined = _event(
            "1", "No", {"dateTime": "2026-12-16T09:00:00Z"},
            {"dateTime": "2026-12-16T10:00:00Z"},
            attendees=[{"self": True,
                        "responseStatus": "declined"}])
        cancelled = _event(
            "2", "Gone", {"dateTime": "2026-12-16T09:00:00Z"},
            {"dateTime": "2026-12-16T10:00:00Z"},
            status="cancelled")
        live = _event(
            "3", "Yes", {"dateTime": "2026-12-16T09:00:00Z"},
            {"dateTime": "2026-12-16T10:00:00Z"})
        self.assertEqual(cal._visible_events(
            [declined, cancelled, live]), [live])

    def test_dedupe_same_invite_two_calendars_primary_wins(self):
        shared = _event(
            "a", "Meet", {"dateTime": "2026-12-16T09:00:00Z"},
            {"dateTime": "2026-12-16T10:00:00Z"},
            iCalUID="uid-1")
        primary = dict(shared, id="b")
        got = cal._dedupe_events(
            [("shared", shared), ("primary", primary)], "primary")
        self.assertEqual([item["id"] for item in got], ["b"])

    def test_dedupe_recurring_instances_stay_distinct(self):
        first = _event(
            "a_1", "Standup", {"dateTime": "2026-12-16T09:00:00Z"},
            {"dateTime": "2026-12-16T09:15:00Z"}, iCalUID="uid-2",
            recurringEventId="a",
            originalStart={"dateTime": "2026-12-16T09:00:00Z"})
        second = _event(
            "a_2", "Standup", {"dateTime": "2026-12-17T09:00:00Z"},
            {"dateTime": "2026-12-17T09:15:00Z"}, iCalUID="uid-2",
            recurringEventId="a",
            originalStart={"dateTime": "2026-12-17T09:00:00Z"})
        got = cal._dedupe_events(
            [("primary", first), ("primary", second)], "primary")
        self.assertEqual(len(got), 2)

    def test_multiday_allday_format_and_range_expansion(self):
        event = _event("1", "Trip", {"date": "2026-12-16"},
                       {"date": "2026-12-20"})
        line = cal._format_event(
            event, datetime.date(2026, 12, 16), True)
        self.assertIn("until 19 Dec", line)
        svc = mock.Mock()
        with mock.patch.object(
                cal, "_calendar_service_or_none", return_value=svc), \
                mock.patch.object(
                    cal, "_fetch_events",
                    return_value=([event], True)):
            got = cal.events_in_range(
                datetime.date(2026, 12, 17),
                datetime.date(2026, 12, 19))
        self.assertEqual(
            [item["start"].date().isoformat() for item in got],
            ["2026-12-17", "2026-12-18", "2026-12-19"])

    def test_reference_instances_filter_exceptions(self):
        start = datetime.datetime(2026, 12, 14, 9, 0)
        occurrences = reference_expand(
            start, UTC, "DAILY", 5,
            exdates={_resolve(
                datetime.datetime(2026, 12, 16, 9, 0), UTC)})
        events = []
        for index, when in enumerate(occurrences):
            events.append(_event(
                f"i{index}", "Daily",
                {"dateTime": when.isoformat()},
                {"dateTime": (when + datetime.timedelta(
                    hours=1)).isoformat()},
                iCalUID="uid-daily", recurringEventId="series",
                originalStart={"dateTime": when.isoformat()}))
        cancelled = _event(
            "ix", "Daily",
            {"dateTime": "2026-12-16T09:00:00+00:00"},
            {"dateTime": "2026-12-16T10:00:00+00:00"},
            iCalUID="uid-daily", recurringEventId="series",
            originalStart={
                "dateTime": "2026-12-16T09:00:00+00:00"},
            status="cancelled")
        visible = cal._visible_events(events + [cancelled])
        self.assertEqual(len(visible), 5)
        self.assertNotIn(
            "2026-12-16",
            [item["start"]["dateTime"][:10] for item in visible])


class _FakeEvents:
    def __init__(self, existing):
        self.existing = existing
        self.inserted = []
        self.deleted = []
        self.patched = []

    def insert(self, **kwargs):
        self.inserted.append(kwargs)
        body = dict(kwargs["body"], id="new-1")
        return _Req(body)

    def get(self, **kwargs):
        if self.deleted:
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


class _FakeCalendarService:
    def __init__(self, existing=None):
        self._events = _FakeEvents(existing or {})

    def events(self):
        return self._events


class InviteTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from core import abuse_guard
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        orig = abuse_guard.counters_path
        abuse_guard.counters_path = (
            lambda: Path(self._tmp.name) / "counters.json")
        self.addCleanup(
            setattr, abuse_guard, "counters_path", orig)

    def test_create_with_guests_sends_invites_and_dedupes(self):
        svc = _FakeCalendarService()
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.create_event(
                "Meet", "2026-12-16T09:00:00",
                "2026-12-16T10:00:00",
                attendees=["Priya@example.com",
                           "priya@example.com"])
        self.assertIn("Event created", result)
        call = svc._events.inserted[0]
        self.assertEqual(call["sendUpdates"], "all")
        self.assertEqual(len(call["body"]["attendees"]), 1)

    def test_cancel_recurring_instance_discloses_and_notifies(self):
        existing = _event(
            "i1", "Standup", {"dateTime": "2026-12-16T09:00:00Z"},
            {"dateTime": "2026-12-16T09:15:00Z"},
            recurringEventId="series",
            attendees=[{"email": "a@example.com"}])
        svc = _FakeCalendarService(existing)
        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(svc, "")):
            result = cal.cancel_event(event_id="i1")
        self.assertIn("one occurrence", result)
        self.assertEqual(
            svc._events.deleted[0]["sendUpdates"], "all")


class _FakeMessages:
    def __init__(self, pages=None, messages=None, send_error=None):
        self.pages = pages or []
        self.messages = messages or {}
        self.send_error = send_error
        self.sent = []

    def list(self, **kwargs):
        token = kwargs.get("pageToken")
        index = int(token) if token else 0
        items, next_token = self.pages[index]
        return _Req({"messages": items,
                     "nextPageToken": next_token,
                     "resultSizeEstimate": 3})

    def get(self, **kwargs):
        return _Req(self.messages[kwargs["id"]])

    def send(self, **kwargs):
        self.sent.append(kwargs)
        if self.send_error is not None:
            return _Req(error=self.send_error)
        return _Req({"id": "sent-1"})


class _FakeDrafts:
    def __init__(self):
        self.created = []

    def create(self, **kwargs):
        self.created.append(kwargs)
        return _Req({"id": "draft-1"})


class _FakeGmail:
    def __init__(self, messages_api):
        self._messages = messages_api
        self._drafts = _FakeDrafts()

    def users(self):
        outer = self

        class Users:
            def messages(self):
                return outer._messages

            def drafts(self):
                return outer._drafts
        return Users()


def _b64(raw):
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii")


class EmailTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        from pathlib import Path
        from core import abuse_guard
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        orig = abuse_guard.counters_path
        abuse_guard.counters_path = (
            lambda: Path(self._tmp.name) / "counters.json")
        self.addCleanup(
            setattr, abuse_guard, "counters_path", orig)

    def _serve(self, api):
        svc = _FakeGmail(api)
        patcher = mock.patch.object(
            gmail, "_write_service_or_failure",
            return_value=(svc, ""))
        patcher.start()
        self.addCleanup(patcher.stop)
        return svc

    def test_list_dedupes_shifted_pages(self):
        api = _FakeMessages(pages=[
            ([{"id": "1"}, {"id": "2"}], "1"),
            ([{"id": "2"}, {"id": "3"}], None),
        ])
        listing = gmail._list_messages(_FakeGmail(api), "", 10)
        self.assertEqual(
            [item["id"] for item in listing["messages"]],
            ["1", "2", "3"])

    def test_render_surfaces_cc_and_rfc_message_id(self):
        message = {
            "id": "m1", "snippet": "hi",
            "payload": {"headers": [
                {"name": "From", "value": "Priya <p@example.com>"},
                {"name": "Cc", "value": "team@example.com"},
                {"name": "Subject", "value": "Plan"},
                {"name": "Message-ID",
                 "value": "<abc@example.com>"},
                {"name": "Date",
                 "value": "Wed, 16 Dec 2026 09:00:00 +0530"},
            ]},
        }
        api = _FakeMessages(messages={"m1": message})
        lines = gmail._render_message(
            _FakeGmail(api), {"id": "m1"},
            datetime.date(2026, 12, 16), stub_id=True)
        joined = "\n".join(lines)
        self.assertIn("Cc: team@example.com", joined)
        self.assertIn("[message-id: <abc@example.com>]", joined)

    def test_send_cc_and_header_injection_refused(self):
        api = _FakeMessages()
        svc = self._serve(api)
        result = gmail.send_email(
            "a@example.com", "Hi", "body",
            cc="team@example.com")
        self.assertIn("Email sent", result)
        raw = base64.urlsafe_b64decode(api.sent[0]["body"]["raw"])
        parsed = message_from_bytes(raw)
        self.assertEqual(parsed["Cc"], "team@example.com")
        bad = gmail.send_email(
            "a@example.com", "Hi\r\nBcc: evil@example.com", "body")
        self.assertIn("did not send", str(bad))
        self.assertEqual(len(api.sent), 1)
        bad_addr = gmail.send_email("Priya", "Hi", "body")
        self.assertIn("not an email address", str(bad_addr))
        self.assertEqual(len(api.sent), 1)
        self.assertIsNotNone(svc)

    def test_send_timeout_is_unverified_may_have_been_sent(self):
        api = _FakeMessages(send_error=TimeoutError("timed out"))
        self._serve(api)
        result = gmail.send_email("a@example.com", "Hi", "body")
        self.assertIn("may have been sent", str(result))
        from core.tool_outcome import outcome_kind
        self.assertEqual(outcome_kind(result), "unverified")

    def test_draft_cc_and_injection_refused(self):
        api = _FakeMessages()
        svc = self._serve(api)
        result = gmail.save_email_draft(
            "a@example.com", "Hi", "body", cc="t@example.com")
        self.assertIn("Draft saved", result)
        raw = base64.urlsafe_b64decode(
            svc._drafts.created[0]["body"]["message"]["raw"])
        self.assertEqual(
            message_from_bytes(raw)["Cc"], "t@example.com")
        bad = gmail.save_email_draft(
            "a@example.com\r\nBcc: e@example.com", "Hi", "body")
        self.assertIn("did not send", str(bad))
        self.assertEqual(len(svc._drafts.created), 1)

    def test_attachment_total_cap_and_inline_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for index in range(2):
                path = pathlib.Path(tmp) / f"f{index}.bin"
                with open(path, "wb") as handle:
                    handle.truncate(14 * 1024 * 1024)
                paths.append(str(path))
            api = _FakeMessages()
            self._serve(api)
            result = gmail.send_email(
                "a@example.com", "Hi", "body", attachments=paths)
            self.assertIn("together are larger", result)
            self.assertEqual(api.sent, [])
        part = {"parts": [
            {"filename": "logo.png", "mimeType": "image/png",
             "headers": [{"name": "Content-Disposition",
                          "value": "inline; filename=logo.png"}],
             "body": {"attachmentId": "x", "size": 10}},
            {"filename": "report.pdf",
             "mimeType": "application/pdf",
             "headers": [{"name": "Content-Disposition",
                          "value": "attachment"}],
             "body": {"attachmentId": "y", "size": 20}},
        ]}
        found = []
        gmail._collect_attachments(part, found)
        self.assertEqual(
            [item["filename"] for item in found], ["report.pdf"])

    def test_body_charset_decoded(self):
        raw = "caf\u00e9 ferm\u00e9".encode("iso-8859-1")
        message = {"payload": {
            "mimeType": "text/plain",
            "headers": [{"name": "Content-Type",
                         "value": "text/plain; charset=iso-8859-1"}],
            "body": {"data": _b64(raw)},
        }}
        api = _FakeMessages(messages={"m1": message})
        text = gmail._message_body_text(_FakeGmail(api), "m1")
        self.assertEqual(text, "caf\u00e9 ferm\u00e9")

    def test_compose_draft_store_roundtrip_and_clear(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "draft.json"
            self.assertTrue(email_draft_store.save_compose_draft(
                {"to": "a@example.com", "subject": "Hi",
                 "body": "words", "attachments": [],
                 "mode": "compose"}, path))
            loaded = email_draft_store.load_compose_draft(path)
            self.assertEqual(loaded["body"], "words")
            self.assertTrue(
                email_draft_store.clear_compose_draft(path))
            self.assertIsNone(
                email_draft_store.load_compose_draft(path))
            path.write_text("{broken", encoding="utf-8")
            self.assertIsNone(
                email_draft_store.load_compose_draft(path))


if __name__ == "__main__":
    unittest.main()
