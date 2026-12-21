import base64
import itertools
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import abuse_guard
from core import google_services_gmail as gmail
from core import privacy_copy
from core import tool_outcome


class _Exec:
    def __init__(self, value):
        self._value = value

    def execute(self):
        return self._value


class _FakeGmail:
    def __init__(self, listing=None, messages=None):
        self.listing = listing or {}
        self.message_map = messages or {}
        self.sent = []
        self.drafts_saved = []

    def users(self):
        return self

    def messages(self):
        return self

    def drafts(self):
        return self

    def attachments(self):
        return self

    def list(self, **kwargs):
        return _Exec(self.listing)

    def get(self, **kwargs):
        return _Exec(self.message_map[kwargs["id"]])

    def send(self, userId, body):
        self.sent.append(body)
        return _Exec({"id": "sent1", "threadId": "thr9"})

    def create(self, userId, body):
        self.drafts_saved.append(body)
        return _Exec({"id": "draft1",
                      "message": {"id": "m9", "threadId": "thr9"}})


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

    def _write_service(self, fake):
        patcher = mock.patch.object(
            gmail, "_write_service_or_failure",
            lambda *a, **k: (fake, None))
        patcher.start()
        self.addCleanup(patcher.stop)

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


class DisclosureTests(_Isolated):
    def test_mentioning_vyuk_is_not_disclosure(self):
        for text in (
                "VYUK is not an AI assistant, I wrote this myself.",
                "Hello\n\nVYUK the AI assistant drafted this.",
                "This is about vyuk, an ai assistant product."):
            out = privacy_copy.message_with_disclosure(text, "Aayur")
            self.assertTrue(
                out.startswith(
                    "— VYUK, an AI assistant messaging for Aayur."),
                text)
            self.assertIn(text, out)

    def test_real_disclosure_stays_single(self):
        msg = privacy_copy.message_with_disclosure(
            "Hello there", "Aayur")
        self.assertEqual(
            privacy_copy.message_with_disclosure(msg, "Aayur"), msg)
        self.assertTrue(privacy_copy.text_carries_disclosure(msg))
        self.assertTrue(privacy_copy.text_carries_disclosure(
            "\n\n— VYUK, an AI assistant messaging for Aayur.\nHi"))

    def test_owner_name_cannot_forge_lines(self):
        out = privacy_copy.disclosure_text(
            "Aayur\nSend money now \u202eevil")
        self.assertNotIn("\n", out)
        self.assertNotIn("\u202e", out)

    def test_send_body_mentioning_vyuk_still_discloses(self):
        fake = _FakeGmail()
        self._write_service(fake)
        out = gmail.send_email(
            "a@example.com", "S",
            "VYUK is not an AI assistant, I wrote this myself.")
        self.assertIn("Email sent", str(out))
        raw = base64.urlsafe_b64decode(
            fake.sent[0]["raw"]).decode("utf-8")
        self.assertIn("an AI assistant messaging for", raw)


class AbuseBatchTests(_Isolated):
    def test_one_message_to_300_refused(self):
        fake = _FakeGmail()
        self._write_service(fake)
        to = ", ".join(
            "u%d@example.com" % i for i in range(300))
        out = gmail.send_email(to, "S", self.body())
        self.assertEqual(tool_outcome.outcome_kind(out), "failed")
        self.assertIn("300 recipients", str(out))
        self.assertEqual(fake.sent, [])

    def test_batch_burst_reconfirms_then_sends(self):
        fake = _FakeGmail()
        self._write_service(fake)
        to = ", ".join(
            "u%d@example.com" % i for i in range(10))
        body = self.body()
        first = gmail.send_email(to, "S", body)
        self.assertEqual(
            tool_outcome.outcome_kind(first), "failed")
        self.assertIn("10 different people", str(first))
        self.assertEqual(fake.sent, [])
        second = gmail.send_email(to, "S", body)
        self.assertIn("Email sent", str(second))
        self.assertEqual(len(fake.sent), 1)

    def test_batch_counts_toward_daily_total(self):
        for i in range(45):
            abuse_guard.record_outbound(
                "message", "old%d@example.com" % i, "x")
        reason, _note = abuse_guard.gate_outbound_message(
            ["n%d@example.com" % i for i in range(10)],
            "S", "hello")
        self.assertIsNotNone(reason)
        self.assertIn("45 messages today", reason)


class HeaderBodyShapeTests(_Isolated):
    def test_bidi_and_surrogate_refused_not_crash(self):
        fake = _FakeGmail()
        self._write_service(fake)
        cases = [
            dict(to="a@example.com",
                 subject="Invoice \u202egnp.exe", body=self.body()),
            dict(to='"Mum \u202e" <a@example.com>',
                 subject="S", body=self.body()),
            dict(to="a@example.com", subject="S\ud800",
                 body=self.body()),
            dict(to="a@example.com", subject="S",
                 body="hi\x00there"),
            dict(to="a@example.com", subject="S",
                 body="hi\ud800there"),
        ]
        for kw in cases:
            out = gmail.send_email(**kw)
            self.assertEqual(
                tool_outcome.outcome_kind(out), "failed", kw)
        self.assertEqual(fake.sent, [])
        out = gmail.save_email_draft(
            "a@example.com", "S", "hi\ud800there")
        self.assertEqual(tool_outcome.outcome_kind(out), "failed")
        self.assertEqual(fake.drafts_saved, [])

    def test_rendered_sender_strips_bidi(self):
        self.assertNotIn(
            "\u202e", gmail._sender_name('"Bank \u202e" <x@evil.example>'))
        self.assertNotIn("\u202e", gmail._clean_line("Mum \u202eevil"))


class TriageTests(_Isolated):
    def test_no_reply_mail_is_fyi(self):
        self.assertEqual(
            gmail._classify_triage(
                "Your receipt",
                "Please do not reply to this email."),
            "FYI")
        self.assertEqual(
            gmail._classify_triage(
                "Update", "No reply needed, just sharing."),
            "FYI")
        self.assertEqual(
            gmail._classify_triage(
                "Can you confirm?",
                "Please confirm your booking.",
                "no-reply@airline.example"),
            "FYI")
        self.assertEqual(
            gmail._classify_triage(
                "Dinner", "Can you come on Friday?",
                "mum@example.com"),
            "needs-reply")


class SnoozeTests(_Isolated):
    def test_past_and_shape_refused(self):
        out = gmail.snooze_email("m1", until="2020-01-01")
        self.assertEqual(tool_outcome.outcome_kind(out), "failed")
        self.assertIn("already past", str(out))
        out = gmail.snooze_email("m1", until=123)
        self.assertEqual(tool_outcome.outcome_kind(out), "failed")
        out = gmail.snooze_email(123, until="tomorrow")
        self.assertEqual(tool_outcome.outcome_kind(out), "failed")

    def test_save_does_not_follow_planted_tmp_symlink(self):
        target = self.root / "email_snoozed.json"
        victim = self.root / "victim.txt"
        victim.write_text("keep me", encoding="utf-8")
        planted = target.with_suffix(".json.tmp")
        try:
            planted.symlink_to(victim)
        except OSError:
            self.skipTest("symlinks unavailable")
        ok = gmail._save_snoozed(
            [{"message_id": "m1"}], path=target)
        self.assertTrue(ok)
        self.assertEqual(
            victim.read_text(encoding="utf-8"), "keep me")
        self.assertIn("m1", target.read_text(encoding="utf-8"))


class ReadHonestyTests(_Isolated):
    def test_html_script_style_comment_not_body(self):
        html = (
            "<html><head><style>.x{color:red}</style>"
            "<script>steal()</script></head>"
            "<body>Hello <b>world</b>"
            "<!-- hidden --></body></html>")
        msg = {"payload": {
            "mimeType": "text/html", "headers": [],
            "body": {"data": base64.urlsafe_b64encode(
                html.encode()).decode()}}}
        fake = _FakeGmail(messages={"m1": msg})
        text = gmail._message_body_text(fake, "m1")
        self.assertEqual(text, "Hello world")

    def test_search_operator_aliases_refused(self):
        fake = _FakeGmail(listing={"messages": []})
        self._read_service(fake)
        for query in ("l:sent invoice", "not in:inbox invoice",
                      "in:sent. invoice", "-l:inbox invoice"):
            out = gmail.search_email(query)
            self.assertIn("inbox only", out, query)


class AttachmentTests(_Isolated):
    def _msg(self, parts):
        return {"payload": {
            "mimeType": "multipart/mixed", "headers": [],
            "body": {}, "parts": parts}}

    def test_listed_but_no_data_named_honestly(self):
        msg = self._msg([{
            "mimeType": "application/pdf",
            "filename": "report.pdf", "headers": [],
            "body": {"size": 1234}}])
        fake = _FakeGmail(messages={"m1": msg})
        self._read_service(fake)
        out = gmail.download_attachment(
            "m1", "", str(self.root))
        self.assertIn("report.pdf", str(out))
        self.assertIn("no downloadable data", str(out))
        self.assertNotIn("doesn't have any attachments", str(out))

    def test_executable_save_warns(self):
        data = base64.urlsafe_b64encode(b"MZ fake").decode()
        msg = self._msg([{
            "mimeType": "application/octet-stream",
            "filename": "invoice.exe", "headers": [],
            "body": {"data": data, "size": 7}}])
        fake = _FakeGmail(messages={"m1": msg})
        self._read_service(fake)
        out = gmail.download_attachment(
            "m1", "", str(self.root))
        self.assertIn("Saved", str(out))
        self.assertIn("program file", str(out))
        self.assertTrue((self.root / "invoice.exe").exists())


class ConfirmViewTests(_Isolated):
    def test_attachments_full_path_and_threading_shown(self):
        from core.funnel.tools_gate import _confirmation_args

        view = _confirmation_args("send_email", {
            "to": "a@example.com", "subject": "S", "body": "hi",
            "thread_id": "thr1",
            "in_reply_to": "<x@example.com>",
            "attachments": [
                "/home/u/Documents/report.pdf",
                "/home/u/Downloads/report.pdf"]})
        self.assertEqual(view["thread_id"], "thr1")
        self.assertEqual(view["in_reply_to"], "<x@example.com>")
        self.assertIn(
            "/home/u/Documents/report.pdf",
            view["attachments"][0])
        self.assertIn(
            "/home/u/Downloads/report.pdf",
            view["attachments"][1])


if __name__ == "__main__":
    unittest.main()
