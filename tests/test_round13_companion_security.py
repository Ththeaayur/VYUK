import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from core import companion as comp
from core.companion_client import CompanionClient


def _session(pin="123456"):
    session = comp._CompanionSession()
    session.server = object()
    session.pin = pin
    session.pin_minted_at = time.time()
    session.url = "http://192.168.1.5:8765/"
    return session


class ClientAllowedTests(unittest.TestCase):
    def test_lan_and_loopback_allowed(self):
        for ip in ("192.168.1.9", "10.0.0.9", "172.16.5.9",
                   "172.31.255.9", "169.254.1.9", "198.18.0.9",
                   "127.0.0.1", "::ffff:192.168.1.9"):
            self.assertTrue(comp._client_allowed(ip), ip)

    def test_non_lan_refused(self):
        for ip in ("8.8.8.8", "100.64.1.1", "172.32.0.9",
                   "192.0.2.9", "0.0.0.0", "::1", "fd00::1",
                   "", "garbage", "192.168.1.999"):
            self.assertFalse(comp._client_allowed(ip), ip)

    def test_handler_refuses_non_lan_client(self):
        from email.message import Message
        handler = comp._CompanionHandler.__new__(
            comp._CompanionHandler)
        handler.client_address = ("8.8.8.8", 54321)
        handler.headers = Message()
        handler.headers["Host"] = "192.168.1.2:8765"
        self.assertIsNotNone(handler._request_refusal())
        handler.client_address = ("192.168.1.9", 54321)
        self.assertIsNone(handler._request_refusal())


class PinLifecycleTests(unittest.TestCase):
    def test_non_ascii_and_malformed_pin_refused_without_crash(self):
        session = _session()
        for pin in ("éééééé", "12345", "1234567", "12345a",
                    "", None, 123456, ["123456"], "１２３４５６"):
            outcome, token, _snap = session.attempt_pair(
                "192.168.1.9", pin)
            self.assertIn(outcome, ("wrong", "locked"), repr(pin))
            self.assertIsNone(token)

    def test_lockout_refuses_even_correct_pin_then_expires(self):
        session = _session()
        for _ in range(5):
            session.attempt_pair("192.168.1.9", "000000")
        outcome, token, _snap = session.attempt_pair(
            "192.168.1.9", "123456")
        self.assertEqual(outcome, "locked")
        self.assertIsNone(token)
        outcome, token, _snap = session.attempt_pair(
            "192.168.1.10", "123456")
        self.assertEqual(outcome, "paired")
        session.locked_until["192.168.1.9"] = time.time() - 1
        outcome, token, _snap = session.attempt_pair(
            "192.168.1.9", session.pin)
        self.assertEqual(outcome, "paired")

    def test_pin_is_single_use_and_rotates(self):
        session = _session()
        outcome, token, snap = session.attempt_pair(
            "192.168.1.9", "123456")
        self.assertEqual(outcome, "paired")
        self.assertTrue(session.valid_token(token, "192.168.1.9"))
        self.assertNotEqual(session.pin, "123456")
        self.assertEqual(snap[1], session.pin)
        outcome, token2, _snap = session.attempt_pair(
            "192.168.1.10", "123456")
        self.assertEqual(outcome, "wrong")
        self.assertIsNone(token2)
        outcome, token3, _snap = session.attempt_pair(
            "192.168.1.10", session.pin)
        self.assertEqual(outcome, "paired")
        self.assertTrue(session.valid_token(token3, "192.168.1.10"))

    def test_expired_pin_refused(self):
        session = _session()
        session.pin_minted_at = time.time() - comp._PIN_TTL_S - 1
        outcome, token, _snap = session.attempt_pair(
            "192.168.1.9", "123456")
        self.assertEqual(outcome, "expired")
        self.assertIsNone(token)


class TokenLifecycleTests(unittest.TestCase):
    def test_expired_token_refused_and_removed(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        session.tokens[token]["created"] = (
            time.time() - comp._SESSION_TTL_S - 1)
        self.assertFalse(session.valid_token(token, "192.168.1.9"))
        self.assertNotIn(token, session.tokens)

    def test_revoked_token_replay_refused(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        session.revoke_token(token)
        self.assertFalse(session.valid_token(token, "192.168.1.9"))

    def test_max_devices_evicts_oldest(self):
        session = _session()
        tokens = [session.issue_token("192.168.1.%d" % (10 + i))
                  for i in range(comp._MAX_DEVICES + 1)]
        self.assertEqual(len(session.tokens), comp._MAX_DEVICES)
        self.assertFalse(session.valid_token(tokens[0]))
        self.assertTrue(session.valid_token(tokens[-1]))

    def test_rebind_cap_revokes_token(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        entry = session.tokens[token]
        entry["ip_changes"] = comp._MAX_TOKEN_IP_CHANGES
        entry["last_seen"] = time.time() - 3600
        self.assertFalse(session.valid_token(token, "192.168.1.99"))
        self.assertNotIn(token, session.tokens)

    def test_rebind_within_cap_after_silence(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        session.tokens[token]["last_seen"] = time.time() - 3600
        self.assertTrue(session.valid_token(token, "192.168.1.99"))
        self.assertEqual(session.tokens[token]["ip"], "192.168.1.99")
        self.assertFalse(session.valid_token(token, "192.168.1.100"))


class MultipartTests(unittest.TestCase):
    def test_trailing_dashes_preserved(self):
        body = (b"--B\r\n"
                b'Content-Disposition: form-data; name="file"; '
                b'filename="a.txt"\r\n\r\n'
                b"hello--\r\n--B--\r\n")
        filename, data = comp._parse_multipart_file(body, "B")
        self.assertEqual(filename, "a.txt")
        self.assertEqual(data, b"hello--")

    def test_trailing_crlf_preserved(self):
        body = (b"--B\r\n"
                b'Content-Disposition: form-data; name="file"; '
                b'filename="a.txt"\r\n\r\n'
                b"hello\r\n\r\n--B--\r\n")
        _filename, data = comp._parse_multipart_file(body, "B")
        self.assertEqual(data, b"hello\r\n")


class ScreenPrivacyTests(unittest.TestCase):
    def test_cached_frame_not_served_when_denylisted(self):
        session = _session()
        session.screen_on = True
        session.last_frame = b"jpeg"
        session.last_frame_at = time.time()
        with mock.patch(
                "core.capture_guard.foreground_capture_block",
                return_value="blocked"):
            frame, error = session.capture_frame()
        self.assertIsNone(frame)
        self.assertEqual(error, "blocked")
        self.assertIsNone(session.last_frame)

    def test_lock_screen_processes_denylisted(self):
        from core import capture_guard
        for proc in ("LogonUI.exe", "LockApp.exe",
                     "CredentialUIBroker.exe"):
            self.assertIsNotNone(
                capture_guard.window_capture_block(proc), proc)


class PhonePageTests(unittest.TestCase):
    def test_file_list_rendering_has_no_html_injection(self):
        self.assertNotIn("innerHTML", comp._PHONE_HTML)
        self.assertIn("textContent", comp._PHONE_HTML)


class CompanionHttpSecurityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "shared"
        self.root.mkdir()
        (self.root / "note.txt").write_text("hello", encoding="utf-8")
        (self.root / ".env").write_text("SECRET=1", encoding="utf-8")
        (self.root / "credentials.json").write_text(
            "{}", encoding="utf-8")
        ssh = self.root / ".ssh"
        ssh.mkdir()
        (ssh / "id_rsa").write_text(
            "PRIVATEKEYDATA", encoding="utf-8")
        hostile = self.root / '<img src=x onerror=alert(1)>.txt'
        hostile.write_text("x", encoding="utf-8")
        self.session = _session()
        self.session.files_root = self.root
        self.session.screen_on = False
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), comp._CompanionHandler)
        self.server.session = self.session
        self.session.server = self.server
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.server_close)

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        data = resp.read()
        result = (resp.status, dict(resp.getheaders()), data)
        conn.close()
        return result

    def pair(self, pin="123456", headers=None):
        return self.request(
            "POST", "/api/pair",
            body=json.dumps({"pin": pin}),
            headers={"Content-Type": "application/json",
                     **(headers or {})})

    def paired_headers(self):
        status, headers, _data = self.pair()
        self.assertEqual(status, 200)
        cookie = headers["Set-Cookie"].split(";")[0]
        return {"Cookie": cookie}

    def test_session_fixation_cookie_not_adopted(self):
        status, headers, _data = self.pair(
            headers={"Cookie": "vyuk-companion=attacker-fixed"})
        self.assertEqual(status, 200)
        self.assertNotIn("attacker-fixed", headers["Set-Cookie"])
        status, _h, _d = self.request(
            "GET", "/api/status",
            headers={"Cookie": "vyuk-companion=attacker-fixed"})
        self.assertEqual(status, 401)

    def test_numeric_pin_refused(self):
        status, _h, _d = self.request(
            "POST", "/api/pair", body=json.dumps({"pin": 123456}),
            headers={"Content-Type": "application/json"})
        self.assertEqual(status, 401)

    def test_unpair_replay_refused(self):
        headers = self.paired_headers()
        status, _h, _d = self.request(
            "POST", "/api/unpair", body="{}",
            headers={"Content-Type": "application/json", **headers})
        self.assertEqual(status, 200)
        status, _h, _d = self.request(
            "GET", "/api/status", headers=headers)
        self.assertEqual(status, 401)

    def test_protected_files_not_listed_or_downloadable(self):
        headers = self.paired_headers()
        status, _h, data = self.request(
            "GET", "/api/files", headers=headers)
        self.assertEqual(status, 200)
        names = [e["name"] for e in json.loads(data)["entries"]]
        self.assertIn("note.txt", names)
        self.assertNotIn(".env", names)
        self.assertNotIn("credentials.json", names)
        self.assertNotIn(".ssh", names)
        for path in (".env", "credentials.json", ".ssh/id_rsa",
                     "%2eenv", ".ssh%2fid_rsa"):
            status, _h, data = self.request(
                "GET", "/api/files/download?path=" + path,
                headers=headers)
            self.assertIn(status, (400, 403), path)
            self.assertNotIn(b"SECRET", data)
            self.assertNotIn(b"PRIVATEKEYDATA", data)

    def test_traversal_refused(self):
        headers = self.paired_headers()
        for path in ("../outside.txt", "..%2f..%2fetc%2fpasswd",
                     "%2e%2e%5csecret", "/etc/passwd"):
            status, _h, _d = self.request(
                "GET", "/api/files/download?path=" + path,
                headers=headers)
            self.assertIn(status, (400, 403), path)

    def test_upload_protected_name_refused(self):
        headers = self.paired_headers()
        body = (b"--B\r\n"
                b'Content-Disposition: form-data; name="file"; '
                b'filename=".env"\r\n\r\n'
                b"SECRET=2\r\n--B--\r\n")
        status, _h, _d = self.request(
            "POST", "/api/files/upload", body=body,
            headers={"Content-Type":
                     "multipart/form-data; boundary=B", **headers})
        self.assertIn(status, (400, 403))
        self.assertEqual(
            (self.root / ".env").read_text(encoding="utf-8"),
            "SECRET=1")

    def test_upload_traversal_reduced_to_basename(self):
        headers = self.paired_headers()
        body = (b"--B\r\n"
                b'Content-Disposition: form-data; name="file"; '
                b'filename="../../evil.txt"\r\n\r\n'
                b"data--\r\n--B--\r\n")
        status, _h, _d = self.request(
            "POST", "/api/files/upload", body=body,
            headers={"Content-Type":
                     "multipart/form-data; boundary=B", **headers})
        self.assertEqual(status, 200)
        self.assertEqual(
            (self.root / "evil.txt").read_bytes(), b"data--")
        self.assertFalse((Path(self.tmp.name) / "evil.txt").exists())

    def test_list_truncation_disclosed(self):
        for index in range(3):
            (self.root / ("f%d.txt" % index)).write_text(
                "x", encoding="utf-8")
        headers = self.paired_headers()
        with mock.patch.object(comp, "_LIST_ENTRIES_MAX", 2):
            status, _h, data = self.request(
                "GET", "/api/files", headers=headers)
        self.assertEqual(status, 200)
        payload = json.loads(data)
        self.assertEqual(len(payload["entries"]), 2)
        self.assertTrue(payload["truncated"])

    def test_download_cap_enforced(self):
        headers = self.paired_headers()
        with mock.patch.object(comp, "_FILE_DOWNLOAD_MAX_BYTES", 4):
            status, _h, _d = self.request(
                "GET", "/api/files/download?path=note.txt",
                headers=headers)
        self.assertEqual(status, 403)

    def test_non_finite_numbers_refused_without_funnel(self):
        headers = self.paired_headers()
        calls = []
        with mock.patch.object(
                comp, "_funnel_call",
                side_effect=lambda n, a: calls.append((n, a))
                or ({"result": "ok"}, 200)):
            for path, raw in (
                    ("/api/touch", '{"action":"click","fx":NaN,"fy":0.5}'),
                    ("/api/touch", '{"action":"move","dx":Infinity,"dy":0}'),
                    ("/api/media", '{"percent":true}'),
                    ("/api/media", '{"percent":Infinity}')):
                status, _h, _d = self.request(
                    "POST", path, body=raw,
                    headers={"Content-Type": "application/json",
                             **headers})
                self.assertEqual(status, 400, raw)
        self.assertEqual(calls, [])

    def test_unread_body_closes_connection(self):
        sock = socket.create_connection(("127.0.0.1", self.port),
                                        timeout=10)
        self.addCleanup(sock.close)
        body = b'{"action":"click"}'
        sock.sendall(
            b"POST /api/unknown HTTP/1.1\r\nHost: 127.0.0.1\r\n"
            b"Content-Type: application/json\r\n"
            b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n"
            + body
            + b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        received = b""
        sock.settimeout(5)
        try:
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                received += chunk
        except socket.timeout:
            self.fail("connection stayed open after unread body")
        self.assertIn(b"404", received.split(b"\r\n")[0])
        self.assertNotIn(b"VYUK Companion</title>", received)

    def test_power_gates_route_through_funnel(self):
        headers = self.paired_headers()
        calls = []
        with mock.patch.object(
                comp, "_funnel_call",
                side_effect=lambda n, a: calls.append((n, a))
                or ({"result": "ok"}, 200)):
            status, _h, _d = self.request(
                "POST", "/api/power",
                body=json.dumps({"action": "shutdown"}),
                headers={"Content-Type": "application/json",
                         **headers})
            self.assertEqual(status, 400)
            self.assertEqual(calls, [])
            for action in ("lock", "sleep"):
                status, _h, _d = self.request(
                    "POST", "/api/power",
                    body=json.dumps({"action": action}),
                    headers={"Content-Type": "application/json",
                             **headers})
                self.assertEqual(status, 200, action)
        self.assertEqual(
            calls, [("lock_screen", {}),
                    ("power_control", {"action": "sleep"})])


class ConnectionCapTests(unittest.TestCase):
    def test_excess_connections_closed(self):
        session = _session()
        with mock.patch.object(comp, "_MAX_CONNECTIONS", 2):
            server = comp._CompanionHTTPServer(
                ("127.0.0.1", 0), comp._CompanionHandler)
        server.session = session
        port = server.server_address[1]
        thread = threading.Thread(
            target=server.serve_forever, daemon=True)
        thread.start()
        held = []
        try:
            for _ in range(2):
                sock = socket.create_connection(
                    ("127.0.0.1", port), timeout=10)
                sock.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n")
                held.append(sock)
            deadline = time.time() + 5
            while server._slots._value > 0 and time.time() < deadline:
                time.sleep(0.02)
            self.assertEqual(server._slots._value, 0)
            third = socket.create_connection(
                ("127.0.0.1", port), timeout=10)
            third.settimeout(5)
            third.sendall(
                b"GET / HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            self.assertEqual(third.recv(65536), b"")
            third.close()
        finally:
            for sock in held:
                sock.close()
            server.shutdown()
            server.server_close()


class PinSecrecyTests(unittest.TestCase):
    def test_pairing_info_and_status_never_carry_pin(self):
        session = _session(pin="918273")
        ok, info = session.pairing_info()
        self.assertTrue(ok)
        self.assertNotIn("918273", json.dumps(info))
        self.assertNotIn("918273", json.dumps(session.status()))

    def test_qr_payload_is_url_only_and_start_message_pin_free(self):
        session = comp._CompanionSession()
        rendered = {}

        class FakeServer:
            def serve_forever(self, poll_interval=0.2):
                return None

            def shutdown(self):
                return None

            def server_close(self):
                return None

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.object(
                    comp._CompanionSession, "_lan_address",
                    return_value="192.168.1.5"), \
                    mock.patch.object(
                        comp, "_CompanionHTTPServer",
                        return_value=FakeServer()), \
                    mock.patch.object(comp, "_DATA_DIR", tmp), \
                    mock.patch(
                        "core.capture_guard.ensure_capture_allowed",
                        return_value=(True, "")), \
                    mock.patch(
                        "core.capture_guard.note_capture_started"), \
                    mock.patch(
                        "core.qr_encode.render_png",
                        side_effect=lambda payload, path:
                        rendered.update(payload=payload)), \
                    mock.patch.object(
                        comp, "_show_pairing_on_laptop",
                        return_value=True):
                ok, message = session.start()
        self.assertTrue(ok, message)
        self.assertEqual(rendered["payload"], session.url)
        self.assertNotIn(session.pin, rendered["payload"])
        self.assertNotIn(session.pin, message)


class ClientTests(unittest.TestCase):
    def test_bad_port_never_raises(self):
        for port in ("abc", -1, 70000):
            client = CompanionClient("192.168.1.5", port=port)
            ok, reason = client.status()
            self.assertFalse(ok, port)
            self.assertIn("port", reason)
        self.assertEqual(
            CompanionClient("192.168.1.5").port, comp._DEFAULT_PORT)
        self.assertEqual(
            CompanionClient("192.168.1.5", port=0).port,
            comp._DEFAULT_PORT)

    def test_link_local_target_allowed_public_refused(self):
        infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                  ("169.254.1.5", 8765))]
        client = CompanionClient("phone.local")
        with mock.patch(
                "core.companion_client.socket.getaddrinfo",
                return_value=infos):
            ok, _reason, pinned = client._check_lan()
        self.assertTrue(ok)
        self.assertEqual(pinned, "169.254.1.5")
        infos = [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                  ("8.8.8.8", 8765))]
        with mock.patch(
                "core.companion_client.socket.getaddrinfo",
                return_value=infos):
            ok, reason, _pinned = client._check_lan()
        self.assertFalse(ok)
        self.assertIn("LAN-only", reason)


if __name__ == "__main__":
    unittest.main()
