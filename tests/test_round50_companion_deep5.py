import io
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from core import companion as comp
from core.companion_client import CompanionClient


def _session():
    session = comp._CompanionSession()
    session.server = object()
    session.pin = "123456"
    session.pin_minted_at = time.time()
    session.url = "http://192.168.1.5:8765/"
    session.started_at = time.time()
    return session


class _Headers(dict):
    def get_all(self, key):
        return [self[key]] if key in self else []


def _handler(session, token, body=None, path="/api/power"):
    handler = comp._CompanionHandler.__new__(comp._CompanionHandler)
    handler.server = type("S", (), {"session": session})()
    handler.client_address = ("192.168.1.9", 54321)
    handler.headers = _Headers()
    if token:
        handler.headers["Cookie"] = "vyuk-companion=%s" % token
    handler.path = path
    handler.wfile = io.BytesIO()
    handler.rfile = io.BytesIO()
    handler._body = body or {}
    handler._read_json = lambda: handler._body
    handler.sent = []
    handler._send_json = (
        lambda data, status=200, headers=None:
        handler.sent.append((status, data, headers)))
    handler.close_connection = False
    handler._body_consumed = False
    return handler


class BodyExactnessTests(unittest.TestCase):
    def test_duplicate_json_keys_refused(self):
        handler = comp._CompanionHandler.__new__(
            comp._CompanionHandler)
        raw = b'{"action":"lock","action":"shutdown","confirm":true}'
        handler.headers = {"Content-Length": str(len(raw))}
        handler.rfile = io.BytesIO(raw)
        handler.close_connection = False
        self.assertIsNone(handler._read_json())
        raw = b'{"pin":"000000","pin":"123456"}'
        handler.headers = {"Content-Length": str(len(raw))}
        handler.rfile = io.BytesIO(raw)
        self.assertIsNone(handler._read_json())

    def test_huge_numbers_refused_not_crash(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        handler = _handler(
            session, token,
            {"action": "move", "dx": 10 ** 400, "dy": 0},
            path="/api/touch")
        handler._post_touch()
        self.assertEqual(handler.sent[0][0], 400)
        handler = _handler(
            session, token, {"percent": 10 ** 400},
            path="/api/media")
        handler._post_media()
        self.assertEqual(handler.sent[0][0], 400)
        self.assertIsNone(comp._finite_number(10 ** 400))

    def test_duplicate_path_query_refused(self):
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            handler = _handler(
                session, token, path="/api/files?path=&path=sub")
            handler._list_files()
            self.assertEqual(handler.sent[0][0], 400)
            handler = _handler(
                session, token,
                path="/api/files/download?path=a&path=b")
            handler._download_file()
            self.assertEqual(handler.sent[0][0], 400)


class PinLifecycleShapeTests(unittest.TestCase):
    def test_nonfinite_or_junk_mint_never_pairs(self):
        for minted in (float("nan"), float("inf"), "tomorrow", None):
            session = _session()
            session.pin_minted_at = minted
            self.assertTrue(session.pin_expired())
            outcome, token, _snap = session.attempt_pair(
                "192.168.1.9", "123456")
            self.assertEqual(outcome, "expired")
            self.assertIsNone(token)
        session = _session()
        session.pin = 123456
        self.assertTrue(session.pin_expired())
        outcome, _token, _snap = session.attempt_pair(
            "192.168.1.9", "123456")
        self.assertEqual(outcome, "expired")
        with mock.patch.object(
                comp, "_show_pairing_on_laptop",
                lambda *args: True):
            ok, info = session.pairing_info()
        self.assertTrue(ok)
        self.assertIsInstance(session.pin, str)
        self.assertEqual(len(session.pin), 6)

    def test_lockout_and_failure_bookkeeping_junk_safe(self):
        session = _session()
        session.locked_until = {"192.168.1.9": "soon"}
        self.assertFalse(session._pin_locked("192.168.1.9"))
        session.locked_until = {"192.168.1.9": float("nan")}
        self.assertFalse(session._pin_locked("192.168.1.9"))
        session.pin_failures = {"192.168.1.9": ["x", float("nan")]}
        session.pin_failure_total = "many"
        self.assertFalse(session._record_pin_failure("192.168.1.9"))
        self.assertEqual(len(session.pin_failures["192.168.1.9"]), 1)
        self.assertEqual(session.pin_failure_total, 1)


class TokenLifetimeShapeTests(unittest.TestCase):
    def test_nonfinite_created_never_valid(self):
        for created in (float("nan"), float("inf"), float("-inf")):
            session = _session()
            session.tokens = {"tok": {
                "created": created, "ip": "192.168.1.9",
                "last_seen": time.time()}}
            self.assertFalse(
                session.valid_token("tok", "192.168.1.9"))
            self.assertEqual(session.tokens, {})
            session.tokens = {"tok": {
                "created": created, "ip": "192.168.1.9",
                "last_seen": time.time()}}
            self.assertEqual(
                session.status()["paired_devices"], 0)

    def test_last_seen_nonfinite_ignored(self):
        session = _session()
        session.tokens = {"tok": {
            "created": time.time(), "ip": "192.168.1.9",
            "last_seen": float("inf")}}
        self.assertIsNone(session.last_seen())
        session.tokens["tok"]["last_seen"] = float("nan")
        self.assertIsNone(session.last_seen())


class DeadThreadTests(unittest.TestCase):
    def test_dead_server_thread_not_running_or_pairing(self):
        session = _session()
        thread = threading.Thread(target=lambda: None)
        thread.start()
        thread.join()
        session.thread = thread
        self.assertFalse(session.is_running())
        self.assertEqual(session.status(), {"running": False})
        outcome, token, _snap = session.attempt_pair(
            "192.168.1.9", "123456")
        self.assertEqual(outcome, "not_running")
        self.assertIsNone(token)
        ok, _reason = session.notify("hello")
        self.assertFalse(ok)
        with mock.patch.object(
                comp, "_show_pairing_on_laptop",
                lambda *args: True):
            ok, _info = session.stop()
        self.assertTrue(ok)
        self.assertIsNone(session.server)


class RevokedMidRequestTests(unittest.TestCase):
    def test_pair_stop_race_not_claimed_paired(self):
        session = _session()
        handler = _handler(
            session, None, {"pin": "123456"}, path="/api/pair")
        original = session.attempt_pair

        def attempt(ip, pin):
            outcome = original(ip, pin)
            session.tokens.clear()
            session.server = None
            session.pin = None
            return outcome

        session.attempt_pair = attempt
        with mock.patch.object(
                comp, "_show_pairing_on_laptop",
                lambda *args: True):
            handler._post_pair()
        self.assertEqual(handler.sent[0][0], 503)
        self.assertNotIn("paired", handler.sent[0][1])

    def test_list_and_status_revoked_not_sent(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.txt").write_text("x")
            session = _session()
            session.files_root = root
            token = session.issue_token("192.168.1.9")
            handler = _handler(session, token, path="/api/files")

            def audit(_name, _status):
                session.revoke_token(token)

            with mock.patch.object(comp, "_audit", audit):
                handler._list_files()
            self.assertEqual(handler.sent[0][0], 401)
            token = session.issue_token("192.168.1.9")
            handler = _handler(
                session, token, path="/api/status")
            original = session.pending_notify

            def pending():
                session.revoke_token(token)
                return original()

            session.pending_notify = pending
            handler._get_status()
            self.assertEqual(handler.sent[0][0], 401)

    def test_notify_revoked_atomically_refused(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        session.revoke_token(token)
        ok, _reason = session.notify(
            "hi", token=token, ip="192.168.1.9")
        self.assertFalse(ok)
        self.assertIsNone(session.pending_notify())
        handler = _handler(
            session, token, {"text": "hi"}, path="/api/notify")
        handler._post_notify()
        self.assertEqual(handler.sent[0][0], 401)

    def test_screen_revoked_during_capture_not_served(self):
        session = _session()
        session.screen_on = True
        token = session.issue_token("192.168.1.9")
        handler = _handler(
            session, token, path="/screen.jpg")

        def capture():
            session.revoke_token(token)
            return b"jpeg", None

        session.capture_frame = capture
        handler._get_screen()
        self.assertEqual(handler.sent[0][0], 401)
        self.assertEqual(handler.wfile.getvalue(), b"")


class SymlinkComponentTests(unittest.TestCase):
    def test_upload_and_download_through_link_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "real.txt").write_text("data")
            (root / "link.txt").symlink_to(root / "real.txt")
            (root / "dangling.txt").symlink_to(root / "target.txt")
            (root / "sub").mkdir()
            (root / "sub" / "inner.txt").write_text("inner")
            (root / "dirlink").symlink_to(
                root / "sub", target_is_directory=True)
            session = _session()
            session.files_root = root
            token = session.issue_token("192.168.1.9")
            for rel in ("link.txt", "dangling.txt",
                        "dirlink/inner.txt"):
                handler = _handler(
                    session, token,
                    path="/api/files/download?path=" + rel)
                handler._download_file()
                self.assertEqual(handler.sent[0][0], 403, rel)
            body = (b'--B\r\nContent-Disposition: form-data; '
                    b'name="file"; filename="dangling.txt"\r\n\r\n'
                    b'hello\r\n--B--\r\n')
            handler = _handler(
                session, token, path="/api/files/upload")
            handler.headers = _Headers({
                "Cookie": "vyuk-companion=" + token,
                "Content-Type": "multipart/form-data; boundary=B",
                "Content-Length": str(len(body))})
            handler.rfile = io.BytesIO(body)
            with mock.patch.object(comp, "_audit", lambda *a: None):
                handler._upload_file()
            self.assertEqual(handler.sent[0][0], 403)
            self.assertFalse((root / "target.txt").exists())


class MultipartParsingTests(unittest.TestCase):
    def test_boundary_param_case_and_quoted_semicolon(self):
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            for content_type, boundary in (
                    ("multipart/form-data; Boundary=B", "B"),
                    ('multipart/form-data; boundary="a;b"', "a;b")):
                body = (
                    "--" + boundary + "\r\n"
                    'Content-Disposition: form-data; Name="file"; '
                    'Filename="a.txt"\r\n\r\nhi\r\n--'
                    + boundary + "--\r\n").encode()
                handler = _handler(
                    session, token, path="/api/files/upload")
                handler.headers = _Headers({
                    "Cookie": "vyuk-companion=" + token,
                    "Content-Type": content_type,
                    "Content-Length": str(len(body))})
                handler.rfile = io.BytesIO(body)
                with mock.patch.object(
                        comp, "_audit", lambda *a: None), \
                        mock.patch(
                            "core.file_qa.set_current_files",
                            lambda paths: None):
                    handler._upload_file()
                self.assertEqual(handler.sent[0][0], 200)
                (Path(td) / "a.txt").unlink()

    def test_disposition_name_exact(self):
        body = (b'--B\r\nContent-Disposition: form-data; '
                b'name="other"; note="name=file"; '
                b'filename="a.txt"\r\n\r\nhi\r\n--B--\r\n')
        self.assertEqual(comp._parse_multipart_files(body, "B"), [])
        body = (b'--B\r\nContent-Disposition: form-data; '
                b'name="file2"; filename="a.txt"\r\n\r\n'
                b'hi\r\n--B--\r\n')
        self.assertEqual(comp._parse_multipart_files(body, "B"), [])


class StatusShapeTests(unittest.TestCase):
    def test_status_and_notify_junk_shapes_safe(self):
        session = _session()
        session.started_at = float("nan")
        session.screen_on = "false"
        session.screen_reason = {"x": 1}
        session.port = "8765"
        info = session.status()
        self.assertEqual(info["uptime_s"], 0)
        self.assertIs(info["screen_on"], False)
        self.assertEqual(info["screen_reason"], "")
        self.assertIsNone(info["port"])
        session._notify = {
            "id": {"a": 1}, "text": 123, "at": time.time()}
        self.assertIsNone(session.pending_notify())
        session._notify = {
            "id": "1-1", "text": "x" * 281, "at": time.time()}
        self.assertIsNone(session.pending_notify())

    def test_capture_junk_frame_stamp_and_screen_flag(self):
        session = _session()
        session.screen_on = "false"
        frame, error = session.capture_frame()
        self.assertIsNone(frame)
        self.assertIn("off", error)
        session.screen_on = True
        session.last_frame = b"old"
        session.last_frame_at = "now"
        with mock.patch(
                "core.capture_guard.foreground_capture_block",
                return_value=None), mock.patch(
                "core.desktop.control_system._capture_screen_frame",
                return_value=(b"new", "image/jpeg", (0, 0, 10, 10))):
            frame, error = session.capture_frame()
        self.assertEqual(frame, b"new")
        self.assertIsNone(error)


class ClientBoundsTests(unittest.TestCase):
    def test_transport_and_host_echo_bounded_flat(self):
        def boom(*_args):
            raise RuntimeError("line1\nForged: ok " + "x" * 5000)

        client = CompanionClient("127.0.0.1", 8765, transport=boom)
        ok, reason = client.status()
        self.assertFalse(ok)
        self.assertLess(len(reason), 600)
        self.assertNotIn("\n", reason)
        client = CompanionClient(
            "x" * 5000 + ".evil.com", 8765, transport=boom)
        ok, reason = client.status()
        self.assertFalse(ok)
        self.assertLess(len(reason), 600)

    def test_actions_bounded_pre_transport(self):
        sent = []

        def transport(method, url, body, headers):
            sent.append((url, body))
            return 200, {}, b'{"result":"ok"}'

        client = CompanionClient(
            "127.0.0.1", 8765, transport=transport)
        client._token = "tok"
        self.assertFalse(client.power("hibernate")[0])
        self.assertFalse(client.type_text("x" * 2001)[0])
        self.assertFalse(client.type_text("")[0])
        self.assertFalse(client.press_key("k" * 101)[0])
        self.assertFalse(client.clipboard_set("x" * 60001)[0])
        self.assertFalse(client.notify("x" * 281)[0])
        self.assertEqual(sent, [])
        self.assertTrue(client.power("lock")[0])
        self.assertEqual(len(sent), 1)

    def test_download_filename_reserved_hidden_and_extension(self):
        def make(disposition):
            def transport(method, url, body, headers):
                return 200, {
                    "Content-Type": "application/octet-stream",
                    "Content-Disposition": disposition}, b"data"
            client = CompanionClient(
                "127.0.0.1", 8765, transport=transport)
            client._token = "tok"
            return client.download_file("fallback.bin")

        self.assertEqual(
            make('attachment; filename="CON.txt"')[1][0],
            "_CON.txt")
        self.assertEqual(
            make('attachment; filename=".env"')[1][0], "_.env")
        ok, result = make(
            'attachment; filename="' + "a" * 500 + '.txt"')
        self.assertTrue(ok)
        self.assertEqual(len(result[0]), 200)
        self.assertTrue(result[0].endswith(".txt"))


if __name__ == "__main__":
    unittest.main()
