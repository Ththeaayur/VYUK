import base64
import email
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import abuse_guard
from core import email_draft_store as eds
from core import google_services_gmail as gmail
from core import profiles
from core import tool_outcome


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
        self.root = Path(self._tmp.name)
        orig = abuse_guard.counters_path
        abuse_guard.counters_path = (
            lambda: self.root / "counters.json")
        self.addCleanup(
            setattr, abuse_guard, "counters_path", orig)
        self.fake = _FakeGmail()
        patcher = mock.patch.object(
            gmail, "_write_service_or_failure",
            lambda *a, **k: (self.fake, None))
        patcher.start()
        self.addCleanup(patcher.stop)

    def _raw(self, payload):
        return email.message_from_bytes(
            base64.urlsafe_b64decode(payload["raw"]))


class AddressParsingTests(_Isolated):
    def test_quoted_display_name_with_comma(self):
        to = '"Doe, John" <john@example.com>, jane@example.com'
        self.assertIsNone(gmail._outgoing_header_error(to, "", "s", ""))
        self.assertEqual(
            gmail._email_recipients(to, ""),
            ["john@example.com", "jane@example.com"])
        out = gmail.send_email(to, "Hi", "body words")
        self.assertIn("Email sent", str(out))
        self.assertEqual(len(self.fake.sent), 1)

    def test_semicolon_and_space_separated(self):
        for to in ("a@example.com; b@example.com",
                   "a@example.com b@example.com"):
            self.assertIsNone(
                gmail._outgoing_header_error(to, "", "s", ""), to)
            self.assertEqual(
                gmail._email_recipients(to, ""),
                ["a@example.com", "b@example.com"], to)

    def test_invalid_shapes_refused(self):
        for to in ("a@.example.com", "a@example..com",
                   "a..b@example.com", ".a@example.com",
                   "a@example.com.", "a b@example.com",
                   "a@-example.com", "a@example-.com",
                   "a@example.c", "a@example.123",
                   "a@localhost", "Priya", "a@@example.com"):
            err = gmail._outgoing_header_error(to, "", "s", "")
            self.assertIsNotNone(err, to)
            self.assertEqual(gmail._email_recipients(to, []), [], to)

    def test_recipient_dedupe_case_insensitive(self):
        self.assertEqual(
            gmail._email_recipients(
                "A@x.example.com, a@x.example.com",
                "a@X.example.com"),
            ["A@x.example.com"])

    def test_thread_and_reply_ref_shapes(self):
        self.assertIsNotNone(gmail._outgoing_header_error(
            "a@example.com", "", "s", "", "thread id"))
        self.assertIsNotNone(gmail._outgoing_header_error(
            "a@example.com", "", "s", "not a message id"))
        self.assertIsNone(gmail._outgoing_header_error(
            "a@example.com", "", "s", "<abc@example.com>",
            "thread123"))
        self.assertIsNone(gmail._outgoing_header_error(
            "a@example.com", "", "s",
            "<a@example.com> <b@example.com>", "thread123"))


class RefusalOutcomeTests(_Isolated):
    def test_send_refusals_are_failed_outcomes(self):
        cases = [
            gmail.send_email("", "s", "body"),
            gmail.send_email("a@example.com", "s", "   "),
            gmail.send_email("a@example.com", "s", "body",
                             attachments=42),
            gmail.send_email("a@example.com", "s", "body",
                             attachments=["x"] * 6),
            gmail.send_email("a@example.com", "s", "body",
                             attachments=[42]),
            gmail.send_email(
                "a@example.com", "s", "body",
                attachments=[str(self.root / "missing.txt")]),
        ]
        for out in cases:
            self.assertEqual(
                tool_outcome.outcome_kind(out), "failed", str(out))
        self.assertEqual(self.fake.sent, [])

    def test_draft_refusals_are_failed_outcomes(self):
        out = gmail.save_email_draft("", "s", "body")
        self.assertEqual(tool_outcome.outcome_kind(out), "failed")
        with mock.patch.object(
                gmail, "_write_service_or_failure",
                lambda *a, **k: (None, "not connected sentence")):
            out = gmail.save_email_draft(
                "a@example.com", "s", "body")
        self.assertEqual(tool_outcome.outcome_kind(out), "failed")
        self.assertIn("not connected", str(out))

    def test_draft_scope_failure_is_failed_outcome(self):
        class Boom:
            def users(self):
                raise RuntimeError(
                    "insufficient authentication scopes")

        with mock.patch.object(
                gmail, "_write_service_or_failure",
                lambda *a, **k: (Boom(), None)):
            out = gmail.save_email_draft(
                "a@example.com", "s", "body")
        self.assertEqual(tool_outcome.outcome_kind(out), "failed")

    def test_non_string_fields_do_not_crash(self):
        out = gmail.send_email(42, None, "body words")
        self.assertEqual(tool_outcome.outcome_kind(out), "failed")
        out = gmail.save_email_draft(None, 7, "body words")
        self.assertEqual(tool_outcome.outcome_kind(out), "failed")


class AttachmentBoundTests(_Isolated):
    def _file(self, name, size):
        path = self.root / name
        with path.open("wb") as handle:
            handle.truncate(size)
        return path

    def test_total_cap_refused_before_send(self):
        big = gmail._ATTACHMENT_MAX_BYTES // 2 + 1
        a = self._file("a.bin", big)
        b = self._file("b.bin", big)
        out = gmail.send_email(
            "a@example.com", "s", "body words",
            attachments=[str(a), str(b)])
        self.assertEqual(tool_outcome.outcome_kind(out), "failed")
        self.assertIn("together are larger", str(out))
        self.assertEqual(self.fake.sent, [])

    def test_growth_between_stat_and_read_is_bounded(self):
        path = self._file("grow.bin", 10)
        real_stat = Path.stat

        def fake_stat(self_path, *args, **kwargs):
            result = real_stat(self_path, *args, **kwargs)
            if self_path == path:
                with path.open("wb") as handle:
                    handle.truncate(
                        gmail._ATTACHMENT_MAX_BYTES + 1)
            return result

        with mock.patch.object(Path, "stat", fake_stat):
            out = gmail.send_email(
                "a@example.com", "s", "body words",
                attachments=[str(path)])
        self.assertEqual(tool_outcome.outcome_kind(out), "failed")
        self.assertEqual(self.fake.sent, [])

    def test_attachment_round_trips(self):
        path = self.root / "note.txt"
        path.write_text("hello attachment", encoding="utf-8")
        out = gmail.send_email(
            "a@example.com", "s", "body words",
            attachments=[str(path)])
        self.assertIn("Email sent", str(out))
        message = self._raw(self.fake.sent[0])
        names = [part.get_filename()
                 for part in message.walk()
                 if part.get_filename()]
        self.assertEqual(names, ["note.txt"])


class DraftStoreTests(_Isolated):
    def test_shape_validation(self):
        path = self.root / "d.json"
        self.assertFalse(eds.save_compose_draft(["x"], path))
        self.assertFalse(eds.save_compose_draft(
            {"body": "b", "attachments": [{"a": 1}]}, path))
        self.assertFalse(eds.save_compose_draft(
            {"body": "x" * 1000001}, path))
        self.assertFalse(path.exists())
        path.write_text(json.dumps(
            {"body": "b", "attachments": "abc"}),
            encoding="utf-8")
        self.assertIsNone(eds.load_compose_draft(path))
        path.write_text(json.dumps(
            {"to": {"x": 1}, "body": ["a"]}), encoding="utf-8")
        self.assertIsNone(eds.load_compose_draft(path))

    def test_slots_do_not_clobber_each_other(self):
        compose = self.root / "compose.json"
        reply = self.root / "reply.json"
        self.assertTrue(eds.save_compose_draft(
            {"body": "compose words", "mode": "compose"}, compose))
        self.assertTrue(eds.save_compose_draft(
            {"body": "reply words", "mode": "reply",
             "reply_key": "m-1"}, reply))
        self.assertEqual(
            eds.load_compose_draft(compose)["body"],
            "compose words")
        loaded = eds.load_compose_draft(reply, mode="reply")
        self.assertEqual(loaded["body"], "reply words")
        self.assertEqual(loaded["reply_key"], "m-1")
        self.assertTrue(eds.clear_compose_draft(reply, mode="reply"))
        self.assertEqual(
            eds.load_compose_draft(compose)["body"],
            "compose words")

    def test_empty_save_clears_only_its_slot(self):
        compose = self.root / "compose.json"
        reply = self.root / "reply.json"
        eds.save_compose_draft({"body": "keep"}, compose)
        eds.save_compose_draft(
            {"body": "reply", "mode": "reply"}, reply)
        self.assertTrue(eds.save_compose_draft(
            {"body": "", "mode": "reply"}, reply))
        self.assertIsNone(eds.load_compose_draft(reply, mode="reply"))
        self.assertIsNotNone(eds.load_compose_draft(compose))

    def test_default_path_is_profile_private(self):
        self.assertIn(
            "email_compose_draft.json", profiles.PRIVATE_STORE_FILES)
        self.assertIn(
            "email_reply_draft.json", profiles.PRIVATE_STORE_FILES)
        spy = mock.MagicMock(
            side_effect=lambda name, legacy=None: self.root / name)
        with mock.patch.object(
                profiles, "profile_store_path", spy):
            path = eds._draft_path()
            reply_path = eds._draft_path(mode="reply")
        self.assertEqual(path.name, "email_compose_draft.json")
        self.assertEqual(reply_path.name, "email_reply_draft.json")
        self.assertEqual(spy.call_count, 2)

    def test_crash_recovery_round_trip(self):
        path = self.root / "d.json"
        values = {"to": "a@example.com", "subject": "Hi",
                  "body": "words\nmore", "attachments": [],
                  "mode": "compose"}
        self.assertTrue(eds.save_compose_draft(values, path))
        loaded = eds.load_compose_draft(path)
        self.assertEqual(loaded["to"], "a@example.com")
        self.assertEqual(loaded["body"], "words\nmore")
        if os.name == "posix":
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)


class ReplyThreadingTests(_Isolated):
    def test_reply_headers_and_thread_id(self):
        out = gmail.send_email(
            "a@example.com", "Re: Hi", "body words",
            thread_id="thread123",
            in_reply_to="<abc@example.com>")
        self.assertIn("Email sent", str(out))
        payload = self.fake.sent[0]
        self.assertEqual(payload["threadId"], "thread123")
        message = self._raw(payload)
        self.assertEqual(
            message["In-Reply-To"], "<abc@example.com>")
        self.assertEqual(
            message["References"], "<abc@example.com>")

    def test_draft_reply_headers(self):
        out = gmail.save_email_draft(
            "a@example.com", "Re: Hi", "body words",
            thread_id="thread123",
            in_reply_to="<abc@example.com>")
        self.assertIn("Draft saved", str(out))
        payload = self.fake.draft_calls[0]["message"]
        self.assertEqual(payload["threadId"], "thread123")


if __name__ == "__main__":
    unittest.main()
