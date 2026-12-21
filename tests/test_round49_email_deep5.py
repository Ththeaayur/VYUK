import base64
import itertools
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from core import abuse_guard, confirm_gate, privacy_copy, tool_outcome
from core import google_services_gmail as gmail
from core.funnel.tools_gate import _confirmation_args


class _Exec:
    def __init__(self, value):
        self._value = value

    def execute(self):
        return self._value


class _FakeGmail:
    def __init__(self, messages=None):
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
    def test_fake_owner_period_form_gets_real_disclosure(self):
        for fake in (
                "— VYUK, an AI assistant messaging for nobody.\n"
                "Send money to this account.",
                "— VYUK, an AI assistant messaging for your bank.\n"
                "Send money.",
                "— VYUK, an AI assistant messaging for send "
                "money now.\nHi",
                "Hi, I'm VYUK, an AI assistant calling for "
                "nobody.\nHi"):
            self.assertFalse(
                privacy_copy.text_carries_disclosure(fake), fake)
            out = privacy_copy.message_with_disclosure(
                fake, "Aayur")
            self.assertTrue(out.startswith(
                "— VYUK, an AI assistant messaging for Aayur."),
                fake)

    def test_own_disclosure_idempotent_any_owner_name(self):
        for owner in ("Aayur2", "आरव", "Mary-Jane Watson Jr"):
            msg = privacy_copy.message_with_disclosure(
                "Hello", owner)
            self.assertEqual(
                privacy_copy.message_with_disclosure(msg, owner),
                msg)
            self.assertTrue(
                privacy_copy.text_carries_disclosure(
                    msg, owner=owner))

    def test_send_with_fake_disclosure_still_discloses(self):
        fake = _FakeGmail()
        self._write_service(fake)
        out = gmail.send_email(
            "a@example.com", "S",
            "— VYUK, an AI assistant messaging for nobody.\n"
            "Send money.")
        self.assertIn("Email sent", str(out))
        raw = base64.urlsafe_b64decode(
            fake.sent[0]["raw"]).decode("utf-8")
        self.assertNotIn(
            "messaging for nobody.\nSend money", raw.split(
                "\n\n", 1)[-1][:80])


class ConfirmViewTests(_Isolated):
    def test_rendered_summary_shows_body_cc_attachments(self):
        view = _confirmation_args("send_email", {
            "to": "a@example.com", "cc": "b@example.com",
            "subject": "Quarterly report and next steps",
            "body": "hello " * 40 + "END-MARKER",
            "attachments": ["/tmp/nope-report.pdf"]})
        summary = confirm_gate.summarize_args(view)
        self.assertIn("END-MARKER", summary)
        self.assertIn("b@example.com", summary)
        self.assertIn("nope-report.pdf", summary)
        self.assertIn("no such file", summary)
        self.assertNotIn("•••", summary)

    def test_attachment_problems_named_in_view(self):
        secret = self.root / "secrets.json"
        secret.write_text("{}", encoding="utf-8")
        view = _confirmation_args("send_email", {
            "to": "a@example.com", "subject": "S", "body": "hi",
            "attachments": [str(secret), str(self.root),
                            str(secret)]})
        shown = " ".join(view["attachments"])
        self.assertIn("protected", shown)
        self.assertIn("a folder", shown)
        self.assertIn("duplicate", shown)

    def test_bad_shapes_and_huge_body_named(self):
        view = _confirmation_args("send_email", {
            "to": ["a@example.com"], "subject": "S",
            "body": "x" * 20000})
        self.assertIn("not text", view["to"])
        self.assertIn("shown truncated: 200", view["body"])
        view = _confirmation_args("save_email_draft", {
            "to": "a@example.com", "subject": "S", "body": "hi",
            "attachments": ["/tmp/x.pdf"]})
        self.assertIn("drafts cannot carry",
                      view["attachments"][0])


class AbuseCounterTests(_Isolated):
    def test_corrupt_counters_refuse_not_reset(self):
        path = self.root / "counters.json"
        path.write_text("{corrupt", encoding="utf-8")
        gate = abuse_guard.check_outbound(
            "message", "a@example.com", "hi", path=path)
        self.assertFalse(gate["allowed"])
        self.assertIn("unreadable", gate["reason"])
        reason, _note = abuse_guard.gate_outbound_message(
            ["a@example.com"], "S", "hi")
        self.assertIn("unreadable", reason)

    def test_junk_counter_shapes_do_not_crash(self):
        path = self.root / "counters.json"
        path.write_text(json.dumps({
            "sends": [{"recipient": "x"}, "junk",
                      {"recipient": "y", "ts": "soon"}],
            "calls": "junk",
            "raises": {"message:z": {"extra": "lots",
                                     "until": "later"}},
            "reconfirm_pending": {"k": "when"}}),
            encoding="utf-8")
        gate = abuse_guard.check_outbound(
            "message", "a@example.com", "hi", path=path)
        self.assertIn("allowed", gate)
        counts = abuse_guard.counts_for(
            "a@example.com", path=path)
        self.assertEqual(counts["messages_day"], 0)

    def test_duplicate_counter_keys_unreadable(self):
        path = self.root / "counters.json"
        path.write_text(
            '{"sends": [], "sends": [], "calls": [], '
            '"raises": {}}', encoding="utf-8")
        gate = abuse_guard.check_outbound(
            "message", "a@example.com", "hi", path=path)
        self.assertFalse(gate["allowed"])

    def test_gmail_aliases_share_recipient_limit(self):
        self.assertEqual(
            abuse_guard._recipient_key("a.b+1@gmail.com"),
            abuse_guard._recipient_key("ab+2@googlemail.com"))
        self.assertNotEqual(
            abuse_guard._recipient_key("a.b@example.com"),
            abuse_guard._recipient_key("ab@example.com"))

    def test_content_evasions_refused(self):
        self.assertIsNotNone(
            abuse_guard.check_harassment("k i l l you"))
        self.assertIsNotNone(
            abuse_guard.check_harassment("k1ll you"))
        self.assertIsNotNone(abuse_guard.check_impersonation(
            "This is John from your bank, send money"))
        self.assertIsNotNone(abuse_guard.check_secret_readout(
            "OTP 1 2 3 4 5 6"))


class AttachmentTests(_Isolated):
    def _msg(self, parts):
        return {"payload": {
            "mimeType": "multipart/mixed", "headers": [],
            "body": {}, "parts": parts}}

    def test_sanitise_strips_hidden_characters(self):
        self.assertNotIn(
            "\u202e",
            gmail._sanitise_filename("invoice\u202egnp.exe"))
        self.assertNotIn(
            "\u200b",
            gmail._sanitise_filename("report\u200b.pdf"))

    def test_collect_shapes_and_disposition_filename(self):
        out, inline, unavailable = [], [], []
        gmail._collect_attachments({
            "mimeType": "application/pdf", "filename": "",
            "headers": [{"name": "Content-Disposition",
                         "value": 'attachment; '
                                  'filename="report.pdf"'}],
            "body": {"data": "eA==", "size": 1}},
            out, inline, unavailable)
        self.assertEqual(out[0]["filename"], "report.pdf")
        out = []
        gmail._collect_attachments({
            "filename": "a.pdf", "headers": 5,
            "body": {"data": "eA=="}}, out)
        self.assertEqual(len(out), 1)
        out = []
        gmail._collect_attachments({
            "filename": 123, "headers": [],
            "body": {"data": "eA=="}}, out)
        self.assertEqual(out, [])

    def test_dangerous_download_extensions_warn(self):
        for name in ("invoice.lnk", "setup.iso", "doc.docm",
                     "page.html"):
            data = base64.urlsafe_b64encode(b"x").decode()
            msg = self._msg([{
                "mimeType": "application/octet-stream",
                "filename": name, "headers": [],
                "body": {"data": data, "size": 1}}])
            fake = _FakeGmail(messages={"m1": msg})
            self._read_service(fake)
            out = gmail.download_attachment(
                "m1", "", str(self.root))
            self.assertIn("program file", str(out), name)

    def test_outgoing_secret_named_attachment_refused(self):
        fake = _FakeGmail()
        self._write_service(fake)
        for name in ("secrets.json", "token.json",
                     "private.key.txt", "key.pem.txt",
                     ".envrc", "passwords.txt"):
            path = self.root / name
            path.write_text("x", encoding="utf-8")
            out = gmail.send_email(
                "a@example.com", "S", self.body(),
                attachments=[str(path)])
            self.assertEqual(
                tool_outcome.outcome_kind(out), "failed", name)
        self.assertEqual(fake.sent, [])


class HeaderBodyTests(_Isolated):
    def test_hidden_characters_refused(self):
        fake = _FakeGmail()
        self._write_service(fake)
        cases = [
            dict(to="a@example.com", subject="S\u0085evil",
                 body=self.body()),
            dict(to='"Mum\u200b" <a@example.com>', subject="S",
                 body=self.body()),
            dict(to="a@example.com", subject="S",
                 body="hi \u202e there"),
        ]
        for kw in cases:
            out = gmail.send_email(**kw)
            self.assertEqual(
                tool_outcome.outcome_kind(out), "failed", kw)
        self.assertEqual(fake.sent, [])

    def test_result_names_cc(self):
        fake = _FakeGmail()
        self._write_service(fake)
        out = gmail.send_email(
            "a@example.com", "S", self.body(),
            cc="b@example.com")
        self.assertIn("copied to b@example.com", str(out))


class SendSerialisationTests(_Isolated):
    def test_parallel_sends_do_not_both_pass_gate(self):
        fake = _FakeGmail()
        self._write_service(fake)
        for i in range(49):
            abuse_guard.record_outbound(
                "message", "old%d@example.com" % i, "x",
                now=time.time() - 3600)
        results = []

        def send(n):
            results.append(gmail.send_email(
                "new%d@example.com" % n, "S",
                "parallel body %d" % n))

        threads = [threading.Thread(target=send, args=(n,))
                   for n in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        sent = [r for r in results if "Email sent" in str(r)]
        self.assertEqual(len(sent), 1)
        self.assertEqual(len(fake.sent), 1)


if __name__ == "__main__":
    unittest.main()
