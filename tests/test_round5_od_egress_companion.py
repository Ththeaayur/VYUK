import http.client
import json
import sys
import tempfile
import threading
import time
import unittest
from email.message import Message
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import companion as comp
from core import record_family as rf


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        rf.configure(data_dir=self._tmp.name)
        rf._private_line_written = False
        rf._egress_dedupe_last.clear()
        rf._tool_egress_active.clear()
        from core import config as _cfg

        self._cfg = _cfg
        self._old_private = getattr(_cfg.config, "private_mode", False)
        _cfg.config.private_mode = False

    def tearDown(self):
        self._cfg.config.private_mode = self._old_private
        rf.reset_configuration()
        self._tmp.cleanup()

    def entries(self):
        return [e["data"] for e in rf.read_ledger(limit=200)]


class _FakeExecute:
    def __init__(self, result):
        self._result = result

    def execute(self):
        return self._result


class _FakeMessages:
    def __init__(self, listing=None, message=None):
        self._listing = listing or {"messages": [{"id": "m1"}],
                                    "resultSizeEstimate": 1}
        self._message = message or {"payload": {"headers": [],
                                                "parts": []}}

    def list(self, **kwargs):
        return _FakeExecute(self._listing)

    def get(self, **kwargs):
        return _FakeExecute(self._message)


class _FakeDrafts:
    def create(self, **kwargs):
        return _FakeExecute({"id": "d1"})


class _FakeUsers:
    def __init__(self, messages):
        self._messages = messages

    def messages(self):
        return self._messages

    def drafts(self):
        return _FakeDrafts()


class _FakeSvc:
    def __init__(self, listing=None, message=None):
        self._users = _FakeUsers(_FakeMessages(listing, message))

    def users(self):
        return self._users


class WindowsUpdateEgressTests(LedgerCase):
    def test_pending_updates_records_outcome(self):
        from core import skills_system6_diag as diag

        with mock.patch.object(diag, "_is_macos", return_value=False), \
                mock.patch.object(
                    diag, "_ps_events",
                    return_value=(0, [["KB1 update"]], "")):
            self.assertEqual(diag._pending_updates(),
                             (1, ["KB1 update"]))
        rows = self.entries()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["destination"], "windows-update")
        self.assertEqual(rows[0]["what"], "update-check")
        self.assertNotIn("unlabelled", rows[0]["why"])
        self.assertNotIn("KB1", repr(rows))

    def test_pending_updates_failure_records_attempt(self):
        from core import skills_system6_diag as diag

        with mock.patch.object(diag, "_is_macos", return_value=False), \
                mock.patch.object(
                    diag, "_ps_events", return_value=(1, [], "err")):
            self.assertIsNone(diag._pending_updates())
        rows = self.entries()
        self.assertEqual(len(rows), 1)
        self.assertIn("did not succeed", rows[0]["purpose"])


class SpotifyEgressTests(LedgerCase):
    def test_app_search_launch_records_without_query(self):
        from core import music_player_spotify as spot

        with mock.patch.object(spot.sys, "platform", "win32"), \
                mock.patch.object(spot.os, "startfile",
                                  create=True) as launch:
            self.assertTrue(spot._launch_spotify(
                "spotify:search:secret-song-name"))
        launch.assert_called_once()
        rows = self.entries()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["destination"], "spotify")
        self.assertEqual(rows[0]["what"], "search-query")
        self.assertNotIn("secret-song-name", repr(rows))
        self.assertNotIn("unlabelled", rows[0]["why"])

    def test_app_launch_failure_records_attempt(self):
        from core import music_player_spotify as spot

        with mock.patch.object(spot.sys, "platform", "win32"), \
                mock.patch.object(spot.os, "startfile", create=True,
                                  side_effect=OSError("no app")):
            self.assertFalse(spot._launch_spotify("spotify:"))
        rows = self.entries()
        self.assertEqual(rows[0]["what"], "app-request")
        self.assertIn("did not succeed", rows[0]["purpose"])

    def test_browser_rungs_record_goto(self):
        from core import music_player_spotify as spot
        from core import browser as browser_mod

        with mock.patch.object(
                browser_mod, "browser_control",
                return_value="Opened the page"), \
                mock.patch.object(
                    browser_mod, "browser_click",
                    return_value="Clicked it"):
            self.assertEqual(spot._ytm_play("a song"), "ytm")
            self.assertEqual(spot._spotify_web_play("a song"),
                             "spotify-web")
        pairs = {(r["destination"], r["what"]) for r in self.entries()}
        self.assertEqual(pairs, {("youtube", "search-query"),
                                 ("spotify", "search-query")})
        self.assertNotIn("a song", repr(self.entries()))


class GmailEgressTests(LedgerCase):
    def test_direct_list_records_once_with_dedupe(self):
        from core import google_services_gmail as gmail

        svc = _FakeSvc()
        gmail._list_messages(svc, "is:unread", 5)
        gmail._list_messages(svc, "is:unread", 5)
        rows = self.entries()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["destination"], "google-gmail")
        self.assertEqual(rows[0]["what"], "mail-request")

    def test_funnel_covered_list_does_not_double_record(self):
        from core import google_services_gmail as gmail

        pair = rf.begin_tool_egress("search_email", {"query": "x"})
        try:
            gmail._list_messages(_FakeSvc(), "x", 5)
        finally:
            rf.end_tool_egress(pair)
        self.assertEqual(self.entries(), [])
        self.assertTrue(rf.record_tool_egress("search_email"))
        self.assertEqual(len(self.entries()), 1)

    def test_message_body_records_direct_open(self):
        from core import google_services_gmail as gmail

        message = {"payload": {
            "mimeType": "text/plain",
            "body": {"data": "aGVsbG8="}, "parts": []}}
        with mock.patch.object(
                gmail, "_mail_read_service_or_failure",
                return_value=(_FakeSvc(message=message), "")), \
                mock.patch.object(
                    gmail, "_read_scope_failure", return_value=None):
            self.assertEqual(gmail.message_body("m1"), "hello")
        rows = self.entries()
        self.assertEqual(len(rows), 1)
        self.assertIn("open a message", rows[0]["purpose"])

    def test_draft_and_attachment_record_in_handler(self):
        from core import google_services_gmail as gmail

        with mock.patch.object(
                gmail, "_write_service_or_failure",
                return_value=(_FakeSvc(), "")):
            out = gmail.save_email_draft(
                to="a@example.com", subject="s", body="b")
        self.assertIn("Draft saved", out)
        with mock.patch.object(
                gmail, "_mail_read_service_or_failure",
                return_value=(_FakeSvc(), "")):
            out = gmail.download_attachment(message_id="m1")
        self.assertIn("doesn't have any attachments", out)
        purposes = [r["purpose"] for r in self.entries()]
        self.assertTrue(any("save a draft" in p for p in purposes))
        self.assertTrue(any("download an attachment" in p
                            for p in purposes))
        self.assertNotIn("save_email_draft", rf.TOOL_EGRESS)
        self.assertNotIn("download_email_attachment", rf.TOOL_EGRESS)
        self.assertEqual(
            rf.tool_egress_pair("snooze_email"),
            ("google-gmail", "mail-request"))


class CompanionPinTokenTests(unittest.TestCase):
    def test_pin_expires_and_pairing_info_remints(self):
        session = comp._CompanionSession()
        session.server = object()
        session.url = "http://192.168.1.2:8765/"
        old = session._mint_pin()
        self.assertFalse(session.pin_expired())
        session.pin_minted_at = time.time() - comp._PIN_TTL_S - 1
        self.assertTrue(session.pin_expired())
        with mock.patch.object(
                comp, "_show_pairing_on_laptop", return_value=True):
            ok, info = session.pairing_info()
        self.assertTrue(ok)
        self.assertFalse(session.pin_expired())
        self.assertRegex(session.pin or "", r"^\d{6}$")
        self.assertNotIn(session.pin, json.dumps(info))
        self.assertTrue(old)

    def test_token_ip_rebind_after_silence_only(self):
        session = comp._CompanionSession()
        token = session.issue_token("192.168.1.5")
        self.assertTrue(session.valid_token(token, "192.168.1.5"))
        self.assertFalse(session.valid_token(token, "192.168.1.9"))
        entry = session.tokens[token]
        self.assertEqual(entry["ip"], "192.168.1.5")
        entry["last_seen"] = time.time() - \
            comp._TOKEN_REBIND_SILENCE_S - 1
        self.assertTrue(session.valid_token(token, "192.168.1.9"))
        self.assertEqual(entry["ip"], "192.168.1.9")
        self.assertEqual(entry["ip_changes"], 1)
        self.assertFalse(session.valid_token(token, "192.168.1.5"))

    def test_expired_pin_refused_over_http_without_failure_count(self):
        session = comp._CompanionSession()
        session.pin = "123456"
        session.pin_minted_at = time.time() - comp._PIN_TTL_S - 1
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0), comp._CompanionHandler)
        server.session = session
        session.server = server
        thread = threading.Thread(
            target=server.serve_forever, daemon=True)
        thread.start()
        try:
            conn = http.client.HTTPConnection(
                "127.0.0.1", server.server_address[1], timeout=10)
            conn.request(
                "POST", "/api/pair",
                body=json.dumps({"pin": "123456"}),
                headers={"Content-Type": "application/json",
                         "Origin": "http://127.0.0.1:%d"
                         % server.server_address[1]})
            resp = conn.getresponse()
            raw = resp.read()
            conn.close()
        finally:
            server.shutdown()
            server.server_close()
        self.assertEqual(resp.status, 401)
        self.assertIn(b"expired", raw)
        self.assertEqual(session.pin_failure_total, 0)
        self.assertEqual(session.tokens, {})


class CompanionHostOriginTests(unittest.TestCase):
    def refusal(self, headers):
        handler = comp._CompanionHandler.__new__(
            comp._CompanionHandler)
        handler.client_address = ("192.168.1.9", 54321)
        msg = Message()
        for key, value in headers.items():
            msg[key] = value
        handler.headers = msg
        return handler._request_refusal()

    def test_phone_same_origin_pairing_shape_passes(self):
        self.assertIsNone(self.refusal({
            "Host": "192.168.1.2:8765",
            "Origin": "http://192.168.1.2:8765",
            "Sec-Fetch-Site": "same-origin",
            "Content-Length": "14",
        }))

    def test_phone_get_without_origin_passes(self):
        self.assertIsNone(self.refusal({
            "Host": "192.168.1.2:8765",
            "Sec-Fetch-Site": "same-origin",
        }))

    def test_cross_origin_and_fqdn_host_refused(self):
        self.assertIsNotNone(self.refusal({
            "Host": "192.168.1.2:8765",
            "Origin": "http://evil.example.com",
        }))
        self.assertIsNotNone(self.refusal({
            "Host": "laptop.home.arpa:8765",
            "Origin": "http://laptop.home.arpa:8765",
        }))
        self.assertIsNotNone(self.refusal({
            "Host": "192.168.1.2:8765",
            "Sec-Fetch-Site": "cross-site",
        }))

    def test_mdns_and_bare_hostname_pass(self):
        self.assertIsNone(self.refusal({
            "Host": "laptop.local:8765",
            "Origin": "http://laptop.local:8765",
        }))
        self.assertIsNone(self.refusal({
            "Host": "laptop:8765",
            "Origin": "http://laptop:8765",
        }))


if __name__ == "__main__":
    unittest.main()
