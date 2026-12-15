import http.client
import json
import socket
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from core import companion as comp
from core.companion_client import CompanionClient
from core.reach import metadata_url_refusal, url_target_refusal
from core.skills_web_research import _fetch, _GuardedRedirect, _normalise_url, _PinnedHTTPConnection


class UrlGuardTests(unittest.TestCase):
    def test_exotic_loopback_forms_refused(self):
        for url in (
            "http://127.0.0.1/admin",
            "http://2130706433/admin",
            "http://0x7f.1/admin",
            "http://0177.0.0.1/admin",
            "http://127.1/admin",
            "http://[::ffff:127.0.0.1]/admin",
            "http://example.com@127.0.0.1/admin",
            "http://192.168.1.1/admin",
            "http://10.0.0.5/admin",
            "http://[fd00::1]/admin",
        ):
            refusal, addresses = url_target_refusal(url)
            self.assertIsNotNone(refusal, url)
            self.assertEqual(addresses, [], url)

    def test_metadata_and_schemes_refused(self):
        for url in (
            "http://169.254.169.254/latest/meta-data/",
            "http://[fe80::1]/",
            "http://100.100.100.200/",
            "http://metadata.google.internal/",
            "http://0.0.0.0/",
            "file://localhost/tmp/secret.txt",
            "ftp://example.com/file",
            "gopher://example.com/",
        ):
            self.assertIsNotNone(url_target_refusal(url)[0], url)
            self.assertIsNotNone(metadata_url_refusal(url), url)

    def test_public_literal_allowed_and_private_diag_allowed(self):
        refusal, addresses = url_target_refusal("https://8.8.8.8/page")
        self.assertIsNone(refusal)
        self.assertEqual(addresses, ["8.8.8.8"])
        self.assertIsNone(metadata_url_refusal("http://192.168.1.1/"))
        self.assertIsNone(metadata_url_refusal("http://127.0.0.1:8000/"))

    def test_dns_mixed_answers_refused(self):
        infos = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.1", 80)),
        ]
        with mock.patch("core.reach.socket.getaddrinfo", return_value=infos):
            refusal, addresses = url_target_refusal("http://rebind.example/")
        self.assertIsNotNone(refusal)
        self.assertEqual(addresses, [])

    def test_fetch_refuses_before_network(self):
        for url in ("http://127.0.0.1:9/x", "file://localhost/tmp/x",
                    "http://169.254.169.254/"):
            body, resp, err = _fetch(url, 100)
            self.assertIsNone(body, url)
            self.assertIn("refused", err, url)
        self.assertEqual(_normalise_url("file://localhost/tmp/x"), ("", ""))

    def test_redirect_to_internal_refused(self):
        handler = _GuardedRedirect()
        req = mock.Mock()
        with self.assertRaises(urllib.error.URLError):
            handler.redirect_request(
                req, None, 302, "Found", {},
                "http://169.254.169.254/latest/meta-data/")

    def test_pinned_connection_dials_validated_address(self):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                body = b"pinned-ok"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            conn = _PinnedHTTPConnection("rebind.example", timeout=5)
            conn.pinned_addresses = ("127.0.0.1",)
            conn.pinned_port = server.server_address[1]
            conn.request("GET", "/")
            resp = conn.getresponse()
            self.assertEqual(resp.read(), b"pinned-ok")
            conn.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_sniff_opener_refuses_file_and_data(self):
        from core.senses_wifi import _build_sniff_opener
        opener = _build_sniff_opener()
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp) / "marker.txt"
            marker.write_text("do-not-read", encoding="utf-8")
            for url in (marker.as_uri(), "data:text/plain,hi"):
                with self.assertRaises(urllib.error.URLError):
                    opener.open(url, timeout=2)


class DiagAndDownloadGuardTests(unittest.TestCase):
    def test_sniff_and_status_refuse_metadata(self):
        from core.senses_link import sniff_link
        from core.skills_network_web_diag import website_status
        result = sniff_link("http://169.254.169.254/latest/meta-data/")
        self.assertFalse(result["ok"])
        self.assertIn("metadata", result["verdict"])
        self.assertIn("metadata", website_status("http://169.254.169.254/"))

    def test_download_refuses_metadata(self):
        from core.desktop.control_plus_files import download_file
        with tempfile.TemporaryDirectory() as tmp:
            dest = str(Path(tmp) / "out.bin")
            result = download_file(
                "http://169.254.169.254/latest/meta-data/",
                destination=dest)
            self.assertIn("Refused", result)
            self.assertFalse(Path(dest).exists())


class HomeAssistantGuardTests(unittest.TestCase):
    def test_bare_host_userinfo_refused(self):
        from core.homeassistant import HomeAssistantConfig, HomeAssistantError
        with self.assertRaises(HomeAssistantError):
            HomeAssistantConfig(
                host="192.168.1.5@evil.example", token="x", scheme="https")

    def test_pinned_socket_dials_resolved_address(self):
        from core import homeassistant as ha
        config = ha.HomeAssistantConfig(
            host="hub.example", token="x", scheme="https", port=8443)
        fake = mock.Mock()
        with mock.patch.object(
                ha.socket, "create_connection", return_value=fake) as connect:
            result = ha._pinned_socket(["203.0.113.9"], config, 5)
        self.assertIs(result, fake)
        connect.assert_called_once_with(("203.0.113.9", 8443), timeout=5)


class CompanionSessionTests(unittest.TestCase):
    def test_bind_refuses_non_rfc1918(self):
        for address in ("0.0.0.0", "192.0.2.5",
                        "240.0.0.5", "100.64.1.1", "127.0.0.1", "8.8.8.8"):
            session = comp._CompanionSession()
            with mock.patch.object(
                    comp._CompanionSession, "_lan_address",
                    return_value=address):
                ok, message = session.start()
            self.assertFalse(ok, address)
            self.assertIn("not a private", message, address)
            self.assertFalse(session.is_running(), address)

    def test_pin_rotates_after_global_failures(self):
        session = comp._CompanionSession()
        session.pin = "123456"
        rotated = False
        for index in range(25):
            rotated = session._record_pin_failure(
                "192.168.1.%d" % (index + 1))
        self.assertTrue(rotated)
        self.assertRegex(session.pin or "", r"^\d{6}$")
        self.assertEqual(session.pin_failure_total, 0)
        self.assertEqual(session.locked_until, {})

    def test_repair_replaces_same_ip_token(self):
        session = comp._CompanionSession()
        first = session.issue_token("192.168.1.9")
        second = session.issue_token("192.168.1.9")
        self.assertFalse(session.valid_token(first))
        self.assertTrue(session.valid_token(second))
        self.assertEqual(len(session.tokens), 1)

    def test_handler_limits_and_version(self):
        self.assertEqual(comp._CompanionHandler.timeout, 30)
        self.assertEqual(comp._CompanionHandler.server_version, "VYUK")
        self.assertEqual(comp._CompanionHandler.sys_version, "")

    def test_screen_guard_failure_is_closed(self):
        session = comp._CompanionSession()
        session.screen_on = True
        with mock.patch(
                "core.capture_guard.foreground_capture_block",
                side_effect=RuntimeError("boom")):
            frame, error = session.capture_frame()
        self.assertIsNone(frame)
        self.assertIn("paused", error or "")


class CompanionHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "shared"
        self.root.mkdir()
        (self.root / "note.txt").write_text("hello", encoding="utf-8")
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("outside-secret", encoding="utf-8")
        try:
            (self.root / "link.txt").symlink_to(outside)
        except OSError:
            pass
        self.session = comp._CompanionSession()
        self.session.pin = "123456"
        self.session.pin_minted_at = comp.time.time()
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
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        conn.request(method, path, body=body, headers=headers or {})
        resp = conn.getresponse()
        raw = resp.read()
        result = (resp.status, dict(resp.getheaders()), raw)
        conn.close()
        return result

    def pair(self):
        status, headers, _raw = self.request(
            "POST", "/api/pair", body=json.dumps({"pin": "123456"}),
            headers={"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        cookie = headers.get("Set-Cookie", "").split(";", 1)[0]
        self.assertIn("vyuk-companion=", cookie)
        return {"Cookie": cookie, "Content-Type": "application/json"}

    def test_auth_host_origin_and_method(self):
        status, _headers, _raw = self.request("GET", "/api/status")
        self.assertEqual(status, 401)
        headers = self.pair()
        status, _h, raw = self.request("GET", "/api/status", headers=headers)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["running"])
        bad_host = dict(headers)
        bad_host["Host"] = "evil.example"
        status, _h, _raw = self.request(
            "GET", "/api/status", headers=bad_host)
        self.assertEqual(status, 403)
        bad_origin = dict(headers)
        bad_origin["Origin"] = "http://evil.example"
        status, _h, _raw = self.request(
            "POST", "/api/notify", body=json.dumps({"text": "hi"}),
            headers=bad_origin)
        self.assertEqual(status, 403)
        status, _h, _raw = self.request("PUT", "/api/status", headers=headers)
        self.assertEqual(status, 405)

    def test_files_symlink_traversal_and_upload_rules(self):
        headers = self.pair()
        status, _h, raw = self.request("GET", "/api/files", headers=headers)
        self.assertEqual(status, 200)
        names = [entry["name"] for entry in json.loads(raw)["entries"]]
        self.assertIn("note.txt", names)
        self.assertNotIn("link.txt", names)
        status, _h, _raw = self.request(
            "GET", "/api/files/download?path=..%2Foutside.txt",
            headers=headers)
        self.assertEqual(status, 403)
        boundary = "l4boundary"

        def upload(filename, data):
            body = (
                "--%s\r\nContent-Disposition: form-data; name=\"file\"; "
                "filename=\"%s\"\r\nContent-Type: text/plain\r\n\r\n"
                % (boundary, filename)).encode() + data + (
                "\r\n--%s--\r\n" % boundary).encode()
            return self.request(
                "POST", "/api/files/upload", body=body,
                headers=dict(
                    headers,
                    **{"Content-Type":
                       "multipart/form-data; boundary=" + boundary}))

        status, _h, _raw = upload("note.txt", b"overwrite")
        self.assertEqual(status, 409)
        self.assertEqual(
            (self.root / "note.txt").read_text(encoding="utf-8"), "hello")
        status, _h, _raw = upload("evil.txt:stream", b"x")
        self.assertEqual(status, 400)
        status, _h, _raw = upload("new.txt", b"fresh")
        self.assertEqual(status, 200)
        self.assertEqual(
            (self.root / "new.txt").read_bytes(), b"fresh")


class CompanionClientTests(unittest.TestCase):
    def test_mixed_dns_answers_refused(self):
        infos = [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.20", 8765)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.9", 8765)),
        ]
        client = CompanionClient("desk.example")
        with mock.patch(
                "core.companion_client.socket.getaddrinfo",
                return_value=infos):
            ok, reason, pinned = client._check_lan()
        self.assertFalse(ok)
        self.assertIn("not a private LAN", reason)
        self.assertIsNone(pinned)

    def test_request_uses_pinned_ip(self):
        seen = {}

        def transport(method, url, body, headers):
            seen["url"] = url
            return 200, {}, b'{"running": true}'

        infos = [(
            socket.AF_INET, socket.SOCK_STREAM, 6, "",
            ("192.168.1.20", 8765))]
        client = CompanionClient("desk.example", transport=transport)
        with mock.patch(
                "core.companion_client.socket.getaddrinfo",
                return_value=infos):
            ok, _payload = client.status()
        self.assertTrue(ok)
        self.assertEqual(seen["url"], "http://192.168.1.20:8765/api/status")


if __name__ == "__main__":
    unittest.main()
