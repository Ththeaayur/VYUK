import base64
import datetime
import email
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import abuse_guard
from core import email_draft_store as eds
from core import google_services_gmail as gmail


class _Exec:
    def __init__(self, value):
        self._value = value

    def execute(self):
        return self._value


class _FakeGmail:
    def __init__(self, listing=None, messages=None, blobs=None):
        self.listing = listing or {}
        self.message_map = messages or {}
        self.blobs = blobs or {}
        self.sent = []
        self.list_kwargs = []

    def users(self):
        return self

    def messages(self):
        return self

    def attachments(self):
        return self

    def list(self, **kwargs):
        self.list_kwargs.append(kwargs)
        return _Exec(self.listing)

    def get(self, **kwargs):
        if "messageId" in kwargs:
            return _Exec(self.blobs[kwargs["id"]])
        return _Exec(self.message_map[kwargs["id"]])

    def send(self, userId, body):
        self.sent.append(body)
        return _Exec({"id": "sent%d" % len(self.sent)})


def _message(headers, snippet="", thread="thr9", extra=None):
    payload = {"headers": [{"name": k, "value": v}
                           for k, v in headers]}
    if extra:
        payload.update(extra)
    return {"id": "m1", "threadId": thread, "snippet": snippet,
            "payload": payload}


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

    def _read_service(self, fake):
        for name in ("_mail_read_service_or_failure",
                     "_read_scope_failure"):
            if name == "_read_scope_failure":
                patcher = mock.patch.object(
                    gmail, name, lambda *a, **k: None)
            else:
                patcher = mock.patch.object(
                    gmail, name, lambda *a, **k: (fake, None))
            patcher.start()
            self.addCleanup(patcher.stop)

    def _write_service(self, fake):
        patcher = mock.patch.object(
            gmail, "_write_service_or_failure",
            lambda *a, **k: (fake, None))
        patcher.start()
        self.addCleanup(patcher.stop)


class ThreadingTests(_Isolated):
    def test_search_render_carries_thread_id(self):
        fake = _FakeGmail(messages={"m1": _message([
            ("From", "Priya <p@example.com>"),
            ("Subject", "Plan"),
            ("Message-ID", "<abc@example.com>"),
        ], snippet="hello")})
        lines = gmail._render_message(
            fake, {"id": "m1", "threadId": "thr9"},
            datetime.date(2026, 12, 18), stub_id=True)
        joined = "\n".join(lines)
        self.assertIn("[message-id: <abc@example.com>]", joined)
        self.assertIn("[thread-id: thr9]", joined)

    def test_subject_and_sender_newlines_cannot_forge_lines(self):
        fake = _FakeGmail(messages={"m1": _message([
            ("From", "Evil <e@example.com>"),
            ("Subject", "Hi\n- forged result line"),
            ("Cc", "a@example.com\n- forged cc"),
        ], snippet="hello")})
        lines = gmail._render_message(
            fake, {"id": "m1"}, datetime.date(2026, 12, 18))
        self.assertEqual(len(lines), 3)
        self.assertIn("Hi - forged result line", lines[0])
        self.assertNotIn("\n", lines[0])

    def test_bare_reply_ref_normalised_and_junk_refused(self):
        fake = _FakeGmail()
        self._write_service(fake)
        out = gmail.send_email(
            "a@example.com", "Re: Plan", "body words",
            thread_id="thr9", in_reply_to="abc@example.com")
        self.assertIn("threaded reply", str(out))
        raw = email.message_from_bytes(
            base64.urlsafe_b64decode(fake.sent[0]["raw"]))
        self.assertEqual(raw["In-Reply-To"], "<abc@example.com>")
        self.assertEqual(raw["References"], "<abc@example.com>")
        self.assertEqual(fake.sent[0]["threadId"], "thr9")
        for junk in ("not-an-id", "<a@b> trailing", "a b@c.com",
                     "<>", "x" * 400 + "@example.com"):
            out = gmail.send_email(
                "a@example.com", "Re: Plan", "body words",
                in_reply_to=junk)
            self.assertIn("not a message id", str(out), junk)
        self.assertEqual(len(fake.sent), 1)

    def test_half_threading_disclosed_in_result(self):
        fake = _FakeGmail()
        self._write_service(fake)
        out = gmail.send_email(
            "a@example.com", "Re: Plan", "body words",
            thread_id="thr9")
        self.assertIn("may land as a new conversation", str(out))
        out = gmail.send_email(
            "a@example.com", "Re: Plan", "different body words",
            in_reply_to="<abc@example.com>")
        self.assertIn("may land as a new conversation", str(out))


class SearchHonestyTests(_Isolated):
    def _search_fake(self, listing):
        fake = _FakeGmail(
            listing=listing,
            messages={"m1": _message([
                ("From", "Priya <p@example.com>"),
                ("Subject", "Invoice"),
            ], snippet="due")})
        self._read_service(fake)
        return fake

    def test_location_operator_refused_as_inbox_only(self):
        self._search_fake({"messages": []})
        for query in ("in:sent invoice", "in:spam offer",
                      "-in:inbox invoice"):
            out = gmail.search_email(query)
            self.assertIn("inbox only", out, query)

    def test_query_shapes_and_length(self):
        self._search_fake({"messages": []})
        self.assertIn("something to search", gmail.search_email(123))
        self.assertIn("too long", gmail.search_email("x" * 501))
        out = gmail.search_email("invoice\nforged")
        self.assertIn("in your inbox", out)
        self.assertNotIn("\nforged", out)

    def test_showing_of_estimate_disclosed(self):
        self._search_fake({
            "messages": [{"id": "m1", "threadId": "thr9"}],
            "resultSizeEstimate": 42})
        out = gmail.search_email("invoice")
        self.assertIn("Showing 1 of about 42", out)


class UnreadHonestyTests(_Isolated):
    def test_estimate_below_listed_never_headlines(self):
        stubs = [{"id": "m%d" % i, "threadId": "t"}
                 for i in range(3)]
        messages = {
            stub["id"]: _message([
                ("From", "A <a@example.com>"),
                ("Subject", "S%d" % i)])
            for i, stub in enumerate(stubs)}
        fake = _FakeGmail(
            listing={"messages": stubs, "resultSizeEstimate": 1},
            messages=messages)
        self._read_service(fake)
        out = gmail.unread_email(limit=8)
        self.assertNotIn("about 1 unread", out)
        self.assertIn("3 unread messages", out)

    def test_unread_count_limit_clamped(self):
        fake = _FakeGmail(listing={"messages": []})
        self._read_service(fake)
        self.assertEqual(gmail.unread_count(10 ** 9), 0)
        self.assertLessEqual(
            fake.list_kwargs[-1]["maxResults"], 100)
        self.assertEqual(gmail.unread_count(True), 0)
        self.assertEqual(gmail.unread_count(float("inf")), 0)


class AttachmentTests(_Isolated):
    def test_collect_shapes_sizes_and_depth(self):
        part = {"parts": [
            {"filename": "a.pdf", "mimeType": "application/pdf",
             "body": {"attachmentId": "x", "size": "999"}},
            {"filename": "b.txt", "mimeType": "text/plain",
             "body": {"data": "aGk=", "size": -4}},
            {"filename": "logo.png", "mimeType": "image/png",
             "headers": [{"name": "Content-Disposition",
                          "value": "inline"}],
             "body": {"attachmentId": "y", "size": 10}},
        ]}
        out, inline = [], []
        gmail._collect_attachments(part, out, inline)
        self.assertEqual([a["filename"] for a in out],
                         ["a.pdf", "b.txt"])
        self.assertEqual(out[0]["size"], 999)
        self.assertEqual(out[1]["size"], 0)
        self.assertEqual([a["filename"] for a in inline],
                         ["logo.png"])
        deep = {"mimeType": "multipart/mixed"}
        current = deep
        for _ in range(3000):
            child = {"mimeType": "multipart/mixed", "parts": []}
            current["parts"] = [child]
            current = child
        out = []
        gmail._collect_attachments(deep, out)
        self.assertEqual(out, [])

    def test_human_size_and_reserved_names(self):
        self.assertEqual(gmail._human_size(float("nan")), "0 B")
        self.assertEqual(gmail._human_size(float("inf")), "0 B")
        self.assertEqual(gmail._human_size(-5), "0 B")
        self.assertEqual(gmail._sanitise_filename("CON.txt"),
                         "_CON.txt")
        self.assertEqual(gmail._sanitise_filename("aux"), "_aux")
        self.assertEqual(gmail._sanitise_filename("COM1.log"),
                         "_COM1.log")
        self.assertEqual(gmail._sanitise_filename("report.pdf"),
                         "report.pdf")

    def test_download_shapes_refuse_plainly(self):
        self.assertIn("as text", gmail.download_attachment(123))
        self.assertIn(
            "as text", gmail.download_attachment("m1", 123))
        self.assertIn(
            "as text",
            gmail.download_attachment("m1", "a.pdf", 123))

    def test_inline_only_disclosed_not_no_attachments(self):
        fake = _FakeGmail(messages={"m1": _message(
            [("From", "A <a@example.com>"), ("Subject", "Hi")],
            extra={"parts": [
                {"filename": "photo.png", "mimeType": "image/png",
                 "headers": [{"name": "Content-Disposition",
                              "value": "inline"}],
                 "body": {"attachmentId": "y", "size": 10}}]})})
        self._read_service(fake)
        out = gmail.download_attachment("m1")
        self.assertIn("no downloadable attachments", out)
        self.assertIn("inline", out)

    def test_data_carried_attachment_downloads(self):
        data = base64.urlsafe_b64encode(b"hello file").decode()
        fake = _FakeGmail(messages={"m1": _message(
            [("From", "A <a@example.com>"), ("Subject", "Hi")],
            extra={"parts": [
                {"filename": "notes.txt",
                 "mimeType": "text/plain",
                 "body": {"data": data, "size": 10}}]})})
        self._read_service(fake)
        out = gmail.download_attachment(
            "m1", save_dir=str(self.root))
        self.assertIn("Saved 'notes.txt'", out)
        self.assertEqual(
            (self.root / "notes.txt").read_bytes(), b"hello file")

    def test_body_text_skips_attachment_part(self):
        def part(text, filename=None):
            item = {"mimeType": "text/plain",
                    "body": {"data": base64.urlsafe_b64encode(
                        text.encode()).decode()}}
            if filename:
                item["filename"] = filename
            return item

        fake = _FakeGmail(messages={"m1": {"payload": {
            "mimeType": "multipart/mixed",
            "parts": [part("ATTACHMENT TEXT", "notes.txt"),
                      part("REAL BODY")]}}})
        self.assertEqual(
            gmail._message_body_text(fake, "m1"), "REAL BODY")


class DraftStoreTests(_Isolated):
    def test_slot_mode_mismatch_reads_as_damaged(self):
        path = self.root / "email_reply_draft.json"
        path.write_text(json.dumps({
            "to": "a@example.com", "subject": "Hi",
            "body": "words", "reply_key": "m1",
            "attachments": [], "mode": "compose"}),
            encoding="utf-8")
        with mock.patch.object(
                eds, "_draft_path", lambda path=None, mode="compose":
                self.root / "email_reply_draft.json"):
            self.assertIsNone(eds.load_compose_draft(mode="reply"))


if __name__ == "__main__":
    unittest.main()
