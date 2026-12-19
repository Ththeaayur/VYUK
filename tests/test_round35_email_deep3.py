import base64
import datetime
import email
import itertools
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import abuse_guard
from core import email_draft_store as eds
from core import google_services_gmail as gmail
from core import tool_outcome


class _Exec:
    def __init__(self, value):
        self._value = value

    def execute(self):
        return self._value


class _FakeGmail:
    def __init__(self, listing=None, messages=None, blobs=None,
                 send_response=None, draft_response=None):
        self.listing = listing or {}
        self.message_map = messages or {}
        self.blobs = blobs or {}
        self.send_response = (
            {"id": "sent1", "threadId": "thr9"}
            if send_response is None else send_response)
        self.draft_response = (
            {"id": "draft1",
             "message": {"id": "m9", "threadId": "thr9"}}
            if draft_response is None else draft_response)
        self.sent = []
        self.drafts_saved = []
        self.list_kwargs = []
        self.get_calls = 0

    def users(self):
        return self

    def messages(self):
        return self

    def drafts(self):
        return self

    def attachments(self):
        return self

    def list(self, **kwargs):
        self.list_kwargs.append(kwargs)
        return _Exec(self.listing)

    def get(self, **kwargs):
        self.get_calls += 1
        if "messageId" in kwargs:
            return _Exec(self.blobs[kwargs["id"]])
        if kwargs["id"] in self.message_map:
            return _Exec(self.message_map[kwargs["id"]])
        return _Exec(next(iter(self.message_map.values())))

    def send(self, userId, body):
        self.sent.append(body)
        return _Exec(self.send_response)

    def create(self, userId, body):
        self.drafts_saved.append(body)
        return _Exec(self.draft_response)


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
        self._counter = itertools.count()

    def body(self):
        return "hello body %d" % next(self._counter)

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


class SendVerificationTests(_Isolated):
    def test_owner_typed_string_does_not_skip_abuse_gate(self):
        fake = _FakeGmail()
        self._write_service(fake)
        out = gmail.send_email(
            "a@example.com", "S", "I will kill you at chess",
            owner_typed="false")
        self.assertEqual(tool_outcome.outcome_kind(out), "failed")
        self.assertEqual(fake.sent, [])

    def test_empty_send_response_is_unverified_not_sent(self):
        for response in ({}, {"id": ""}, {"id": 123},
                         {"id": "x\n- forged"}, []):
            fake = _FakeGmail(send_response=response)
            self._write_service(fake)
            out = gmail.send_email(
                "a@example.com", "S", self.body())
            self.assertEqual(
                tool_outcome.outcome_kind(out), "unverified",
                response)
            self.assertIn("cannot confirm", str(out))
            self.assertNotIn("\n- forged", str(out))

    def test_thread_mismatch_not_claimed_threaded(self):
        fake = _FakeGmail(send_response={
            "id": "sent1", "threadId": "other9"})
        self._write_service(fake)
        out = gmail.send_email(
            "a@example.com", "Re: Plan", self.body(),
            thread_id="thr9", in_reply_to="<abc@example.com>")
        self.assertIn("different thread", str(out))
        self.assertNotIn("as a threaded reply", str(out))

    def test_field_shapes_and_long_subject_refused(self):
        fake = _FakeGmail()
        self._write_service(fake)
        for kwargs in ({"to": 123}, {"subject": 123},
                       {"body": 123}, {"thread_id": 123},
                       {"subject": "S" * 2001}):
            args = {"to": "a@example.com", "subject": "S",
                    "body": self.body()}
            args.update(kwargs)
            out = gmail.send_email(**args)
            self.assertEqual(
                tool_outcome.outcome_kind(out), "failed", kwargs)
        self.assertEqual(fake.sent, [])


class ThreadingTests(_Isolated):
    def test_references_chain_in_reply_to_is_last_only(self):
        fake = _FakeGmail()
        self._write_service(fake)
        out = gmail.send_email(
            "a@example.com", "Re: Plan", self.body(),
            thread_id="thr9",
            in_reply_to="<a@example.com> <b@example.com> "
                        "<a@example.com>")
        self.assertIn("threaded reply", str(out))
        raw = email.message_from_bytes(
            base64.urlsafe_b64decode(fake.sent[0]["raw"]))
        self.assertEqual(raw["In-Reply-To"], "<b@example.com>")
        self.assertEqual(
            raw["References"],
            "<a@example.com> <b@example.com>")

    def test_thread_id_shape_refused(self):
        fake = _FakeGmail()
        self._write_service(fake)
        for thread_id in ("thr/evil", "<thr9>", "x" * 201,
                          "thr 9"):
            out = gmail.send_email(
                "a@example.com", "Re: Plan", self.body(),
                thread_id=thread_id,
                in_reply_to="<abc@example.com>")
            self.assertIn("not a Gmail thread id", str(out),
                          thread_id)
        self.assertEqual(fake.sent, [])


class SearchCompletenessTests(_Isolated):
    def test_location_operator_variants_refused(self):
        fake = _FakeGmail(listing={"messages": []})
        self._read_service(fake)
        for query in ("in:sent, invoice", "label:sent invoice",
                      "in:all invoice", "-label:inbox invoice",
                      "label:trash invoice"):
            out = gmail.search_email(query)
            self.assertIn("inbox only", out, query)
        self.assertEqual(fake.list_kwargs, [])

    def test_include_body_and_limit_shapes(self):
        fake = _FakeGmail(
            listing={"messages": [{"id": "m1",
                                   "threadId": "thr9"}],
                     "resultSizeEstimate": True},
            messages={"m1": _message([
                ("From", "Priya <p@example.com>"),
                ("Subject", "Invoice")], snippet="due")})
        self._read_service(fake)
        out = gmail.search_email(
            "invoice", limit=True, include_body="false")
        self.assertEqual(fake.list_kwargs[-1]["maxResults"], 6)
        self.assertEqual(fake.get_calls, 1)
        self.assertNotIn("of about", out)
        for limit in (1.9, float("inf"), "6"):
            gmail.search_email("invoice", limit=limit)
            self.assertEqual(
                fake.list_kwargs[-1]["maxResults"], 6, limit)

    def test_render_shapes_and_id_forgery(self):
        today = datetime.date(2026, 12, 19)
        fake = _FakeGmail(messages={"m1": _message(
            [("From", "A <a@example.com>"), ("Subject", "Hi")],
            snippet="snip\x1b[31mred")})
        lines = gmail._render_message(
            fake, {"id": "m1\n- forged", "threadId": "thr9"},
            today, stub_id=True)
        self.assertNotIn("\n", lines[0])
        self.assertNotIn("\x1b", "\n".join(lines))
        for bad in ([], {"payload": {"headers": ["junk"]}},
                    {"payload": {"headers": [
                        {"name": 123, "value": 456}]}}):
            fake = _FakeGmail(messages={"m1": bad})
            lines = gmail._render_message(
                fake, {"id": "m1"}, today)
            self.assertIsInstance(lines, list)


class AttachmentDownloadTests(_Isolated):
    def _part(self, name, data=None, aid=None, size=None,
              inline=False):
        part = {"filename": name, "mimeType": "text/plain",
                "body": {}}
        if data is not None:
            part["body"]["data"] = data
        if aid:
            part["body"]["attachmentId"] = aid
        if size is not None:
            part["body"]["size"] = size
        if inline:
            part["headers"] = [{
                "name": "Content-Disposition", "value": "inline"}]
        return part

    def _fake(self, parts, blobs=None):
        fake = _FakeGmail(
            messages={"m1": _message(
                [("From", "A <a@example.com>"),
                 ("Subject", "Hi")],
                extra={"parts": parts})},
            blobs=blobs)
        self._read_service(fake)
        return fake

    def test_duplicate_names_ordinal_selection(self):
        encode = lambda raw: base64.urlsafe_b64encode(raw).decode()
        self._fake([
            self._part("a.txt", encode(b"one"), size=3),
            self._part("a.txt", encode(b"two!!"), size=5)])
        out = gmail.download_attachment(
            "m1", filename="a.txt", save_dir=str(self.root))
        self.assertIn("cannot tell them apart", out)
        self.assertIn("a.txt #2", out)
        out = gmail.download_attachment(
            "m1", filename="a.txt #2", save_dir=str(self.root))
        self.assertIn("Saved 'a.txt'", str(out))
        self.assertEqual(
            (self.root / "a.txt").read_bytes(), b"two!!")

    def test_inline_name_disclosed(self):
        encode = lambda raw: base64.urlsafe_b64encode(raw).decode()
        self._fake([
            self._part("real.txt", encode(b"x"), size=1),
            self._part("photo.png", encode(b"y"), size=1,
                       inline=True)])
        out = gmail.download_attachment(
            "m1", filename="photo.png", save_dir=str(self.root))
        self.assertIn("inline image", out)
        self.assertIn("real.txt", out)

    def test_damaged_or_mismatched_data_not_saved(self):
        self._fake([self._part("bad.bin", "aGVsbG8=!!!", size=5)])
        out = gmail.download_attachment(
            "m1", save_dir=str(self.root))
        self.assertIn("damaged", out)
        self.assertFalse((self.root / "bad.bin").exists())
        encode = base64.urlsafe_b64encode(b"hi").decode()
        self._fake([self._part("short.txt", encode, size=100)])
        out = gmail.download_attachment(
            "m1", save_dir=str(self.root))
        self.assertIn("incomplete", out)
        self.assertFalse((self.root / "short.txt").exists())
        self._fake([self._part("shape.txt", 123, size=3)])
        out = gmail.download_attachment(
            "m1", save_dir=str(self.root))
        self.assertIn("shape I cannot read", out)

    def test_broken_symlink_name_not_followed(self):
        encode = base64.urlsafe_b64encode(b"hello").decode()
        self._fake([self._part("a.txt", encode, size=5)])
        outside = self.root / "outside.txt"
        link = self.root / "a.txt"
        try:
            link.symlink_to(outside)
        except OSError:
            self.skipTest("symlinks unavailable")
        out = gmail.download_attachment(
            "m1", save_dir=str(self.root))
        self.assertIn("Saved 'a.txt'", str(out))
        self.assertFalse(outside.exists())
        self.assertEqual(
            (self.root / "a (2).txt").read_bytes(), b"hello")


class SendAttachmentTests(_Isolated):
    def test_duplicate_and_control_name_refused(self):
        fake = _FakeGmail()
        self._write_service(fake)
        path = self.root / "report.pdf"
        path.write_bytes(b"x" * 100)
        out = gmail.send_email(
            "a@example.com", "S", self.body(),
            attachments=[str(path), str(path)])
        self.assertIn("already attached", str(out))
        weird = self.root / "evil\nname.txt"
        weird.write_bytes(b"hi")
        out = gmail.send_email(
            "a@example.com", "S", self.body(),
            attachments=[str(weird)])
        self.assertIn("control character", str(out))
        self.assertEqual(fake.sent, [])

    def test_encoded_message_ceiling_refused_before_send(self):
        fake = _FakeGmail()
        self._write_service(fake)
        big = self.root / "big.bin"
        big.write_bytes(b"x" * (20 * 1024 * 1024))
        out = gmail.send_email(
            "a@example.com", "S", self.body(),
            attachments=[str(big)])
        self.assertIn("once the message and attachments are "
                      "encoded", str(out))
        self.assertEqual(fake.sent, [])


class DraftLifecycleTests(_Isolated):
    def test_gmail_draft_verification_and_half_threading(self):
        fake = _FakeGmail(draft_response={})
        self._write_service(fake)
        out = gmail.save_email_draft(
            "a@example.com", "S", self.body(), thread_id="thr9")
        self.assertEqual(
            tool_outcome.outcome_kind(out), "unverified")
        self.assertIn("cannot confirm", str(out))
        fake = _FakeGmail()
        self._write_service(fake)
        out = gmail.save_email_draft(
            "a@example.com", "S", self.body(), thread_id="thr9")
        self.assertIn("only half the threading", str(out))
        fake = _FakeGmail(draft_response={
            "id": "draft1",
            "message": {"id": "m9", "threadId": "other9"}})
        self._write_service(fake)
        out = gmail.save_email_draft(
            "a@example.com", "Re: S", self.body(),
            thread_id="thr9", in_reply_to="<abc@example.com>")
        self.assertIn("different thread", str(out))

    def test_local_draft_mode_and_reply_key_rules(self):
        path = self.root / "draft.json"
        self.assertFalse(eds.save_compose_draft(
            {"to": "a@example.com", "body": "hi",
             "mode": "banana"}, path))
        self.assertFalse(eds.save_compose_draft(
            {"to": "a@example.com", "body": "hi",
             "mode": "reply"}, path))
        self.assertTrue(eds.save_compose_draft(
            {"to": "a@example.com", "body": "hi",
             "mode": "compose", "reply_key": "stale",
             "attachments": ["/tmp/a.txt", "/tmp/a.txt"]}, path))
        loaded = eds.load_compose_draft(path)
        self.assertEqual(loaded["reply_key"], "")
        self.assertEqual(loaded["attachments"], ["/tmp/a.txt"])
        self.assertFalse(eds.save_compose_draft(
            {"to": "a@example.com\n- forged", "body": "hi"}, path))


if __name__ == "__main__":
    unittest.main()
