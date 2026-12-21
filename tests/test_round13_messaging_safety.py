import base64
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import abuse_guard
from core import google_services_calendar as cal
from core import google_services_gmail as gmail
from core import social_send as ss
from core.funnel.tools_gate import _confirmation_args
from core.privacy_copy import message_with_disclosure


class _Exec:
    def __init__(self, value):
        self._value = value

    def execute(self):
        return self._value


class _FakeGmail:
    def __init__(self):
        self.sent = []
        self.draft_calls = []

    def users(self):
        return self

    def messages(self):
        return self

    def drafts(self):
        return self

    def send(self, userId, body):
        self.sent.append(body)
        return _Exec({"id": "m%d" % len(self.sent)})

    def create(self, userId, body):
        self.draft_calls.append(body)
        return _Exec({"id": "d%d" % len(self.draft_calls)})


class _Isolated(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = Path(self._tmp.name)
        orig_counters = abuse_guard.counters_path
        abuse_guard.counters_path = lambda: root / "counters.json"
        self.addCleanup(
            setattr, abuse_guard, "counters_path", orig_counters)
        orig_state = ss.state_path
        ss.state_path = lambda: root / "social_state.json"
        self.addCleanup(setattr, ss, "state_path", orig_state)


class SocialGroupGuardTests(_Isolated):
    def _probe(self, header, pane="hello there"):
        return {"text": header + " " + pane,
                "header_text": header, "pane_text": pane}

    def test_group_named_for_recipient_refused(self):
        ok, reason = ss.guard_check(
            self._probe("Mum's birthday planning\nPriya, Dad, Mum"),
            "Mum", "919999999999", "hello there")
        self.assertFalse(ok)
        self.assertEqual(reason, "group_conversation")

    def test_participant_list_refused(self):
        ok, reason = ss.guard_check(
            self._probe("Family\nYou, Mum, Priya"),
            "Mum", "919999999999", "hello there")
        self.assertFalse(ok)
        self.assertEqual(reason, "group_conversation")

    def test_member_count_refused(self):
        ok, reason = ss.guard_check(
            self._probe("Mum\n5 members, 2 online"),
            "Mum", "919999999999", "hello there")
        self.assertFalse(ok)
        self.assertEqual(reason, "group_conversation")

    def test_direct_chat_still_passes(self):
        ok, reason = ss.guard_check(
            self._probe("Mum\nonline"),
            "Mum", "919999999999", "hello there")
        self.assertTrue(ok, reason)

    def test_header_showing_other_number_refused(self):
        ok, reason = ss.guard_check(
            self._probe("Mum\n+91 88888 88888"),
            "Mum", "919999999999", "hello there")
        self.assertFalse(ok)
        self.assertEqual(reason, "header_mismatch")

    def test_read_group_thread_refused(self):
        contacts = lambda: [("Mum", "phone: +91 99999 99999")]
        out = ss.social_send(
            "read", recipient="Mum",
            _contacts_loader=contacts,
            _opener=lambda url: True,
            _reader=lambda: self._probe(
                "Mum's birthday planning\nPriya, Dad, Mum",
                pane="secret group words"))
        self.assertFalse(out.get("ok"))
        self.assertIn("group", out.get("reason", ""))


class SocialReconfirmTests(_Isolated):
    def test_duplicate_needs_reprepare_before_open(self):
        contacts = lambda: [("Mum", "phone: +91 99999 99999")]
        abuse_guard.record_outbound(
            "message", "Mum", message_with_disclosure("hello mum"))
        draft = ss.social_send(
            "prepare", recipient="Mum", text="hello mum",
            _contacts_loader=contacts)
        self.assertTrue(draft.get("ok"), str(draft))
        self.assertTrue(draft.get("needs_reconfirm"))
        probe = {"text": "Mum online " + draft["text"],
                 "header_text": "Mum\nonline",
                 "pane_text": draft["text"]}
        opened = ss.social_send(
            "open", draft_id=draft["draft_id"], text=draft["text"],
            _reader=lambda: probe, _opener=lambda url: True)
        self.assertFalse(opened.get("ok"))
        self.assertIn("re-confirm", opened.get("reason", ""))
        draft2 = ss.social_send(
            "prepare", recipient="Mum", text="hello mum",
            _contacts_loader=contacts)
        self.assertTrue(draft2.get("ok"), str(draft2))
        self.assertFalse(draft2.get("needs_reconfirm"))
        opened2 = ss.social_send(
            "open", draft_id=draft2["draft_id"], text=draft2["text"],
            _reader=lambda: probe, _opener=lambda url: True)
        self.assertTrue(opened2.get("ok"), str(opened2))


class EmailSafetyTests(_Isolated):
    def setUp(self):
        super().setUp()
        self.api = _FakeGmail()
        patcher = mock.patch.object(
            gmail, "_write_service_or_failure",
            return_value=(self.api, ""))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _raw(self, index=0):
        return base64.urlsafe_b64decode(
            self.api.sent[index]["raw"]).decode("utf-8", "replace")

    def test_disclosure_first_in_sent_email(self):
        out = gmail.send_email(
            to="priya@example.com", subject="hi", body="hello")
        self.assertIn("Email sent", str(out))
        self.assertIn("AI assistant", self._raw())

    def test_harassment_refused_before_send(self):
        out = gmail.send_email(
            to="priya@example.com", subject="hi",
            body="I will kill you")
        self.assertIn("won't send", str(out))
        self.assertEqual(self.api.sent, [])

    def test_rate_limit_refuses_sixth_email(self):
        for i in range(5):
            out = gmail.send_email(
                to="priya@example.com", subject="hi %d" % i,
                body="message %d" % i)
            self.assertIn("Email sent", str(out), str(out))
        out = gmail.send_email(
            to="priya@example.com", subject="hi again",
            body="one more")
        self.assertIn("won't send another", str(out))
        self.assertEqual(len(self.api.sent), 5)

    def test_duplicate_email_reconfirm_flow(self):
        first = gmail.send_email(
            to="priya@example.com", subject="hi", body="same words")
        self.assertIn("Email sent", str(first))
        second = gmail.send_email(
            to="priya@example.com", subject="hi", body="same words")
        self.assertIn("re-confirm", str(second))
        self.assertEqual(len(self.api.sent), 1)
        third = gmail.send_email(
            to="priya@example.com", subject="hi", body="same words")
        self.assertIn("Email sent", str(third))
        self.assertEqual(len(self.api.sent), 2)

    def test_cc_recipient_counts_and_is_gated(self):
        for i in range(5):
            abuse_guard.record_outbound(
                "message", "team@example.com", "note %d" % i)
        out = gmail.send_email(
            to="priya@example.com", cc="team@example.com",
            subject="hi", body="hello all")
        self.assertIn("won't send another", str(out))
        self.assertEqual(self.api.sent, [])

    def test_protected_attachment_refused(self):
        path = Path(self._tmp.name) / "credentials.json"
        path.write_text('{"secret": 1}', encoding="utf-8")
        out = gmail.send_email(
            to="priya@example.com", subject="hi", body="attached",
            attachments=[str(path)])
        self.assertIn("protected", str(out))
        self.assertEqual(self.api.sent, [])

    def test_symlink_to_protected_attachment_refused(self):
        target = Path(self._tmp.name) / "credentials.json"
        target.write_text('{"secret": 1}', encoding="utf-8")
        link = Path(self._tmp.name) / "notes.txt"
        os.symlink(target, link)
        out = gmail.send_email(
            to="priya@example.com", subject="hi", body="attached",
            attachments=[str(link)])
        self.assertIn("protected", str(out))
        self.assertEqual(self.api.sent, [])

    def test_draft_carries_disclosure(self):
        out = gmail.save_email_draft(
            to="priya@example.com", subject="hi", body="draft words")
        self.assertNotIn("won't", str(out))
        raw = base64.urlsafe_b64decode(
            self.api.draft_calls[0]["message"]["raw"]).decode(
                "utf-8", "replace")
        self.assertIn("AI assistant", raw)
        self.assertIn("draft words", raw)

    def test_owner_typed_keeps_disclosure_skips_abuse_gate(self):
        out = gmail.send_email(
            to="priya@example.com", subject="hi",
            body="I will kill you at chess", owner_typed=True)
        self.assertIn("Email sent", str(out))
        self.assertIn("AI assistant", self._raw())

    def test_confirm_view_shows_cc_attachments_and_disclosure(self):
        view = _confirmation_args("send_email", {
            "to": "priya@example.com", "cc": "team@example.com",
            "subject": "hi", "body": "hello",
            "attachments": ["/home/user/report.pdf"]})
        self.assertEqual(view["cc"], "team@example.com")
        self.assertEqual(
            view["attachments"],
            ["/home/user/report.pdf (no such file - the call "
             "will refuse)"])
        self.assertIn("AI assistant", view["body"])


class CalendarInviteTests(_Isolated):
    def test_invite_disclosure_and_confirm_view(self):
        captured = {}

        class _Events:
            def insert(self, calendarId, body, **kwargs):
                captured["body"] = body
                captured["kwargs"] = kwargs
                return _Exec({"id": "e1", "summary": "Lunch",
                              "start": {"dateTime":
                                        "2026-12-20T13:00:00"},
                              "end": {"dateTime":
                                      "2026-12-20T14:00:00"},
                              "attendees": [{"email":
                                             "priya@example.com"}]})

        class _Svc:
            def events(self):
                return _Events()

        with mock.patch.object(
                cal, "_write_service_or_failure",
                return_value=(_Svc(), "")):
            out = cal.create_event(
                title="Lunch", start="2026-12-20T13:00:00",
                end="2026-12-20T14:00:00", description="see you",
                attendees=["priya@example.com"])
        self.assertIn("Lunch", str(out))
        self.assertIn(
            "AI assistant", captured["body"].get("description", ""))
        self.assertEqual(captured["kwargs"].get("sendUpdates"), "all")
        view = _confirmation_args("create_calendar_event", {
            "title": "Lunch", "start": "2026-12-20T13:00:00",
            "end": "2026-12-20T14:00:00",
            "attendees": ["priya@example.com"],
            "description": "see you"})
        self.assertEqual(view["attendees"], ["priya@example.com"])
        self.assertIn("AI assistant", view["description"])


if __name__ == "__main__":
    unittest.main()
