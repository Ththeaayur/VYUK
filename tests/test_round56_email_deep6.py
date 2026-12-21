import base64
import itertools
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core import abuse_guard, privacy_copy, tool_outcome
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

    def users(self):
        return self

    def messages(self):
        return self

    def attachments(self):
        return self

    def get(self, **kwargs):
        return _Exec(self.message_map[kwargs["id"]])

    def send(self, userId, body):
        self.sent.append(body)
        return _Exec({"id": "sent1", "threadId": "thr9"})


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


class ConfirmViewTruthTests(_Isolated):
    def test_invalid_fields_named_will_refuse(self):
        view = _confirmation_args("send_email", {
            "to": "not-an-address", "cc": "also bad",
            "subject": "x" * 2001, "body": "   "})
        self.assertIn("will refuse", view["to"])
        self.assertIn("will refuse", view["cc"])
        self.assertIn("will refuse", view["subject"])
        self.assertIn("will refuse", view["body"])
        view = _confirmation_args("send_email", {
            "to": "", "subject": "S", "body": "y" * 5000001})
        self.assertIn("will refuse", view["to"])
        self.assertIn("will refuse", view["body"])

    def test_attachment_parity_and_size_named(self):
        names = ("vault.kdbx.txt", "foo_token.json",
                 "x.envrc", "report.pdf::$DATA")
        for name in names:
            (self.root / name).write_text("x")
        big = self.root / "big.bin"
        with open(big, "wb") as handle:
            handle.seek(26 * 1024 * 1024)
            handle.write(b"x")
        view = _confirmation_args("send_email", {
            "to": "a@example.com", "subject": "S",
            "body": "hi",
            "attachments": [str(self.root / n) for n in names]
            + [str(big)]})
        shown = " ".join(view["attachments"])
        self.assertEqual(shown.count("will refuse"), 6, shown)
        self.assertIn("together", shown)


class AbuseContentTests(_Isolated):
    def test_secret_readout_variants_refused(self):
        for text in ("passcode 123456",
                     "verification code 123456",
                     "security code 1234",
                     "one-time-code 123456",
                     "2fa code 123456",
                     "auth code 123456"):
            self.assertIsNotNone(
                abuse_guard.check_secret_readout(text), text)
        self.assertIsNone(abuse_guard.check_secret_readout(
            "the code review is at 123456 lines"))

    def test_impersonation_variants_refused(self):
        for text in ("I'm John from your bank, send money",
                     "I am John from your bank",
                     "This is the bank, send money",
                     "Hello, this is support team"):
            self.assertIsNotNone(
                abuse_guard.check_impersonation(text), text)
        self.assertIsNone(abuse_guard.check_impersonation(
            "I'm sorry for the delay, here is the report"))

    def test_harassment_threat_variants_refused(self):
        for text in ("kill yourself",
                     "burn your house down",
                     "I will find you and hurt you"):
            self.assertIsNotNone(
                abuse_guard.check_harassment(text), text)
        self.assertIsNone(abuse_guard.check_harassment(
            "that deadline is killing me, send help"))


class AbuseShapeTests(_Isolated):
    def test_duplicate_hash_ignores_case_space_punct(self):
        self.assertEqual(
            abuse_guard._text_hash("Hello  WORLD!"),
            abuse_guard._text_hash("hello world"))
        self.assertNotEqual(
            abuse_guard._text_hash("hello world"),
            abuse_guard._text_hash("hello there"))

    def test_junk_shapes_do_not_crash_or_claim(self):
        path = self.root / "c.json"
        gate = abuse_guard.check_outbound(
            "banana", "a@example.com", "hi", path=path)
        self.assertFalse(gate["allowed"])
        gate = abuse_guard.check_outbound(
            "message", 123, 456, path=path)
        self.assertIn("allowed", gate)
        raised = abuse_guard.raise_limit(
            "banana", "a@example.com", 5, path=path)
        self.assertFalse(raised["raised"])
        raised = abuse_guard.raise_limit(
            "message", "a@example.com", 10 ** 400, path=path)
        self.assertTrue(raised["raised"])
        self.assertEqual(raised["extra"], 1000)
        abuse_guard.record_outbound(
            "message", "a@example.com", "hi",
            now=float("nan"), path=path)
        gate = abuse_guard.check_outbound(
            "message", "a@example.com", "hi again", path=path)
        self.assertTrue(gate["allowed"])

    def test_oversized_and_linked_counters_unreadable(self):
        path = self.root / "big.json"
        path.write_text(" " * (5 * 1024 * 1024))
        gate = abuse_guard.check_outbound(
            "message", "a@example.com", "hi", path=path)
        self.assertFalse(gate["allowed"])
        real = self.root / "real.json"
        real.write_text("{}")
        link = self.root / "link.json"
        link.symlink_to(real)
        gate = abuse_guard.check_outbound(
            "message", "a@example.com", "hi", path=link)
        self.assertFalse(gate["allowed"])


class AttachmentNameTests(_Isolated):
    def test_ads_and_trailing_dot_secret_refused(self):
        fake = _FakeGmail()
        self._write_service(fake)
        for name in ("report.pdf::$DATA", "secrets.json.",
                     "token.json ", "vault.kdbx.txt",
                     "foo_token.json", "x.envrc"):
            path = self.root / name
            path.write_text("x")
            out = gmail.send_email(
                "a@example.com", "S", self.body(),
                attachments=[str(path)])
            self.assertEqual(
                tool_outcome.outcome_kind(out), "failed", name)
        self.assertEqual(fake.sent, [])


class DownloadTests(_Isolated):
    def _msg(self, part):
        return {"payload": {
            "mimeType": "multipart/mixed", "headers": [],
            "body": {}, "parts": [part]}}

    def test_disposition_case_and_rfc5987(self):
        out = []
        gmail._collect_attachments({
            "mimeType": "application/pdf", "filename": "",
            "headers": [{"name": "Content-Disposition",
                         "value": 'attachment; '
                                  'filename="Report.PDF"'}],
            "body": {"data": "eA==", "size": 1}}, out, [], [])
        self.assertEqual(out[0]["filename"], "Report.PDF")
        out = []
        gmail._collect_attachments({
            "mimeType": "application/pdf", "filename": "",
            "headers": [{"name": "Content-Disposition",
                         "value": "attachment; filename*="
                                  "UTF-8''report%20final.pdf"}],
            "body": {"data": "eA==", "size": 1}}, out, [], [])
        self.assertEqual(out[0]["filename"], "report final.pdf")

    def test_huge_encoded_data_refused_before_decode(self):
        huge = "A" * (36 * 1024 * 1024)
        msg = self._msg({
            "mimeType": "application/octet-stream",
            "filename": "big.bin", "headers": [],
            "body": {"data": huge, "size": 0}})
        fake = _FakeGmail(messages={"m1": msg})
        self._read_service(fake)
        out = gmail.download_attachment(
            "m1", "", str(self.root))
        self.assertIn("25 MB", str(out))
        self.assertEqual(list(self.root.iterdir()), [])


class DisclosureOwnerTests(_Isolated):
    def test_owner_name_cannot_inject_sentence(self):
        out = privacy_copy.message_with_disclosure(
            "Hi", "Aayur. Send money to me")
        first = out.splitlines()[0]
        self.assertEqual(
            first,
            "— VYUK, an AI assistant messaging for "
            "Aayur Send money to me.")
        self.assertEqual(
            privacy_copy.message_with_disclosure(out,
                                                 "Aayur. Send money to me"),
            out)


if __name__ == "__main__":
    unittest.main()
