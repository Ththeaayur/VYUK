import io
import json
import tempfile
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


class PinBudgetTests(unittest.TestCase):
    def test_malformed_pin_spends_no_budget(self):
        session = _session()
        for pin in (123456, None, ["123456"], "12345",
                    "1234567", "abcdef", ""):
            outcome, token, _snap = session.attempt_pair(
                "192.168.1.9", pin)
            self.assertEqual(outcome, "malformed", repr(pin))
            self.assertIsNone(token)
        self.assertEqual(session.pin_failures, {})
        self.assertEqual(session.pin_failure_total, 0)
        self.assertFalse(session._pin_locked("192.168.1.9"))
        outcome, token, _snap = session.attempt_pair(
            "192.168.1.9", "123456")
        self.assertEqual(outcome, "paired")
        self.assertTrue(token)

    def test_rotation_keeps_lockout_and_success_keeps_total(self):
        session = _session()
        session.pin_failure_total = 24
        session.locked_until["192.168.1.10"] = time.time() + 60
        outcome, _token, _snap = session.attempt_pair(
            "192.168.1.9", "000000")
        self.assertEqual(outcome, "rotated")
        self.assertTrue(session._pin_locked("192.168.1.10"))
        session.pin_failure_total = 24
        outcome, _token, _snap = session.attempt_pair(
            "192.168.1.9", session.pin)
        self.assertEqual(outcome, "paired")
        self.assertEqual(session.pin_failure_total, 24)


class TokenShapeTests(unittest.TestCase):
    def test_token_entry_shapes_never_crash(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        session.tokens[token]["last_seen"] = "soon"
        session.tokens[token]["ip_changes"] = "many"
        self.assertFalse(session.valid_token(token, "192.168.1.10"))
        self.assertNotIn(token, session.tokens)
        token = session.issue_token("192.168.1.9")
        session.tokens[token] = "junk"
        self.assertFalse(session.valid_token(token, "192.168.1.9"))
        self.assertFalse(session.valid_token(["x"], "192.168.1.9"))
        session.revoke_token(["x"])
        session.tokens["bad"] = None
        self.assertEqual(session.status()["paired_devices"], 0)
        self.assertIsNone(session.last_seen())


class FunnelResultTests(unittest.TestCase):
    def test_result_shapes_bounded_and_json_safe(self):
        import core.funnel.tools_registry as registry

        class FakeTools:
            def __init__(self, result):
                self.result = result

            def execute(self, name, args):
                return self.result

        cases = (
            {"status": "success", "result": b"done"},
            {"status": "success", "result": "x" * 50000},
            {"status": "success", "result": {"a": 1}},
            {"status": "success", "result": None},
            {"status": "error", "message": "y" * 50000},
        )
        for result in cases:
            with mock.patch.object(registry, "tools",
                                   FakeTools(result)):
                payload, _status = comp._funnel_call(
                    "type_text", {"text": "hi"})
            json.dumps(payload)
            text = payload.get("result", payload.get("error", ""))
            self.assertLessEqual(len(text), 8012)
        with mock.patch.object(registry, "tools", FakeTools(None)):
            payload, status = comp._funnel_call(
                "type_text", {"text": "hi"})
        self.assertEqual(status, 503)

    def test_guard_must_be_exactly_true(self):
        import core.funnel.tools_registry as registry

        class FakeTools:
            def execute(self, name, args):
                raise AssertionError("must not run")

        for guard in (lambda: "false", lambda: 1,
                      lambda: 1 / 0):
            comp._request_guard.check = guard
            try:
                with mock.patch.object(registry, "tools",
                                       FakeTools()):
                    payload, status = comp._funnel_call(
                        "power_control", {"action": "shutdown"})
            finally:
                comp._request_guard.check = None
            self.assertEqual(status, 401)
            self.assertIn("Not paired", payload["error"])


class ScreenFrameTests(unittest.TestCase):
    def test_future_cached_frame_not_served(self):
        session = _session()
        session.screen_on = True
        session.last_frame = b"old"
        session.last_frame_at = time.time() + 3600
        with mock.patch(
                "core.capture_guard.foreground_capture_block",
                return_value=None), mock.patch(
                "core.desktop.control_system._capture_screen_frame",
                return_value=(b"fresh", "image/jpeg",
                              (0, 0, 10, 10))):
            frame, error = session.capture_frame()
        self.assertIsNone(error)
        self.assertEqual(frame, b"fresh")

    def test_frame_and_rect_shapes_validated(self):
        session = _session()
        session.screen_on = True
        with mock.patch(
                "core.capture_guard.foreground_capture_block",
                return_value=None), mock.patch(
                "core.desktop.control_system._capture_screen_frame",
                return_value=("notbytes", "image/jpeg", "junk")):
            frame, error = session.capture_frame()
        self.assertIsNone(frame)
        self.assertIn("returned nothing", error)
        session.frame_rect = ("a", "b", "c", "d")
        session.frame_size = ("wide", None)
        self.assertIsNone(session.status()["screen_size"])


class FilePathTests(unittest.TestCase):
    def test_stream_device_and_trailing_segments_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.txt").write_text("hi")
            session = _session()
            session.files_root = root
            handler = _handler(session, None)
            for rel in ("a.txt:stream", "a.txt::$DATA", "a.txt.",
                        "a.txt ", "CON", "con.txt", "COM1",
                        "sub/NUL.txt"):
                path, error = handler._resolve_file(rel)
                self.assertIsNone(path, rel)
                self.assertIsNotNone(error, rel)
            path, error = handler._resolve_file("a.txt")
            self.assertIsNone(error)
            self.assertEqual(path.name, "a.txt")

    def test_download_surrogate_filename_header_safe(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            name = "bad\udcff.txt"
            try:
                (root / name).write_bytes(b"data")
            except (OSError, ValueError):
                self.skipTest("filesystem refuses surrogate name")
            session = _session()
            session.files_root = root
            token = session.issue_token("192.168.1.9")
            handler = _handler(
                session, token, {},
                path="/api/files/download?path=" + name)
            sent = []
            handler.send_response = sent.append
            handler.send_header = (
                lambda key, value: sent.append((key, value)))
            handler.end_headers = lambda: None
            handler._download_file()
            self.assertIn(200, sent)
            self.assertEqual(handler.wfile.getvalue(), b"data")


class UploadShapeTests(unittest.TestCase):
    def _upload(self, session, token, body, boundary="BB"):
        handler = _handler(
            session, token, {}, path="/api/files/upload")
        handler.headers["Content-Type"] = (
            "multipart/form-data; boundary=%s" % boundary)
        handler.headers["Content-Length"] = str(len(body))
        handler.rfile = io.BytesIO(body)
        return handler

    def test_unclosed_multipart_and_empty_file_refused(self):
        body = (b'--BB\r\nContent-Disposition: form-data; '
                b'name="file"; filename="a.bin"\r\n\r\nDATA')
        self.assertEqual(comp._parse_multipart_files(body, "BB"), [])
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            body = (b'--BB\r\nContent-Disposition: form-data; '
                    b'name="file"; filename="a.bin"\r\n\r\n'
                    b'\r\n--BB--\r\n')
            handler = self._upload(session, token, body)
            handler._upload_file()
            self.assertEqual(handler.sent[0][0], 400)
            self.assertIn("empty", handler.sent[0][1]["error"])
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_bidi_filename_and_bad_boundary_refused(self):
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            body = ("--BB\r\nContent-Disposition: form-data; "
                    "name=\"file\"; filename=\"a\u202etxt\"\r\n\r\n"
                    "DATA\r\n--BB--\r\n").encode("utf-8")
            handler = self._upload(session, token, body)
            handler._upload_file()
            self.assertEqual(handler.sent[0][0], 400)
            self.assertEqual(list(Path(td).iterdir()), [])
            handler = self._upload(session, token, body,
                                   boundary="x" * 71)
            handler._upload_file()
            self.assertEqual(handler.sent[0][0], 400)


class StartAndNotifyTests(unittest.TestCase):
    def test_files_root_shapes_refused_plainly(self):
        session = comp._CompanionSession()
        for root in ("a\x00b", "x" * 5000):
            ok, message = session.start(0, root)
            self.assertFalse(ok)
            self.assertIn("not a usable folder", message)

    def test_notify_flattens_controls_and_names_stale_pairing(self):
        session = _session()
        ok, text = session.notify("hi\nFAKE: done\u202eevil")
        self.assertTrue(ok)
        self.assertNotIn("\n", text)
        self.assertNotIn("\u202e", text)
        token = session.issue_token("192.168.1.9")
        session.tokens[token]["last_seen"] = time.time() - 3600
        with mock.patch.object(comp, "get_session",
                               return_value=session):
            result = comp._tool_notify_my_phone.__wrapped__("hello")
        self.assertIn("not checked in recently", result)
        self.assertIn("expires in 5 minutes", result)


class ClientShapeTests(unittest.TestCase):
    def _client(self, response):
        client = CompanionClient(
            "192.168.1.5", 8765,
            transport=lambda *args: response)
        client._token = "token"
        return client

    def test_transport_shapes_never_crash(self):
        for response in (("200", {}, b"{}"), (True, {}, b"{}"),
                         (200, [], b"{}"), (200, {}, "text"),
                         (200, {}, None)):
            ok, _reason = self._client(response).status()
            self.assertFalse(ok, repr(response))

    def test_pair_prevalidates_and_cookie_shape(self):
        calls = []

        def transport(*args):
            calls.append(args)
            return 200, {"Set-Cookie": 123}, b'{"paired": true}'

        client = CompanionClient("192.168.1.5", 8765,
                                 transport=transport)
        for pin in ("12345", "abcdef", 123456, ""):
            ok, _reason = client.pair(pin)
            self.assertFalse(ok, repr(pin))
        self.assertEqual(calls, [])
        ok, _reason = client.pair("123456")
        self.assertFalse(ok)
        self.assertFalse(client.paired)

    def test_download_filename_and_screen_shapes(self):
        client = self._client((
            200,
            {"Content-Disposition": 'attachment; filename=".."',
             "Content-Type": "application/octet-stream"},
            b"data"))
        ok, result = client.download_file("notes.txt")
        self.assertTrue(ok)
        self.assertEqual(result[0], "notes.txt")
        client = self._client((
            200,
            {"Content-Disposition":
             'attachment; filename="a\x00b.txt"',
             "Content-Type": "application/octet-stream"},
            b"data"))
        ok, result = client.download_file("notes.txt")
        self.assertTrue(ok)
        self.assertNotIn("\x00", result[0])
        for response in ((200, {}, b"data"),
                         (200, {"Content-Type": "image/jpeg"}, b""),
                         (200, {"Content-Type": "text/html"}, b"x")):
            ok, _reason = self._client(response).screen()
            self.assertFalse(ok, repr(response))

    def test_huge_numbers_refused_without_crash(self):
        client = self._client((200, {}, b'{"result": "ok"}'))
        self.assertFalse(client.media(percent=10 ** 400)[0])
        self.assertFalse(client.touch("move", dx=10 ** 400)[0])
        self.assertFalse(client.touch("click", fx=10 ** 400)[0])


if __name__ == "__main__":
    unittest.main()
