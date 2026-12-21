import io
import os
import tempfile
import time
import unittest
from email.message import Message
from pathlib import Path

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


def _handler(session, token, path="/api/files"):
    handler = comp._CompanionHandler.__new__(comp._CompanionHandler)
    handler.server = type("S", (), {"session": session})()
    handler.client_address = ("192.168.1.9", 54321)
    handler.headers = _Headers()
    if token:
        handler.headers["Cookie"] = "vyuk-companion=%s" % token
    handler.path = path
    handler.wfile = io.BytesIO()
    handler.rfile = io.BytesIO()
    handler.sent = []
    handler._send_json = (
        lambda data, status=200, headers=None:
        handler.sent.append((status, data, headers)))
    handler.close_connection = False
    handler._body_consumed = False
    return handler


class PinLifecycleTests(unittest.TestCase):
    def test_lockout_map_bounded(self):
        session = _session()
        for i in range(300):
            ip = "10.1.%d.%d" % (i // 250, i % 250)
            for _ in range(5):
                session._record_pin_failure(ip)
        self.assertLessEqual(len(session.locked_until), 256)


class BannerAndStatusTests(unittest.TestCase):
    def test_notify_strips_surrogates_and_format_chars(self):
        session = _session()
        ok, text = session.notify("hi \ud800 there\u206a\ufeff")
        self.assertTrue(ok)
        self.assertNotIn("\ud800", text)
        self.assertNotIn("\u206a", text)
        note = session.pending_notify()
        self.assertIsNotNone(note)
        self.assertNotIn("\ud800", note["text"])
        session._notify = {
            "id": "1-1", "text": "bad \ud800", "at": time.time()}
        self.assertIsNone(session.pending_notify())

    def test_status_screen_reason_cleaned_and_bounded(self):
        session = _session()
        session.screen_on = False
        session.screen_reason = "bad\nline\u202e" + "x" * 5000
        reason = session.status()["screen_reason"]
        self.assertNotIn("\n", reason)
        self.assertNotIn("\u202e", reason)
        self.assertLessEqual(len(reason), 303)

    def test_frame_rect_and_size_bounded(self):
        self.assertIsNone(comp._CompanionSession._valid_rect(
            (0, 0, 10 ** 30, 10)))
        self.assertEqual(
            comp._CompanionSession._valid_rect((0, 0, 1920, 1080)),
            (0, 0, 1920, 1080))
        session = _session()
        session.frame_size = (10 ** 30, 10)
        self.assertIsNone(session.status()["screen_size"])


class RequestHygieneTests(unittest.TestCase):
    def test_lone_surrogate_json_refused(self):
        handler = comp._CompanionHandler.__new__(
            comp._CompanionHandler)
        raw = b'{"text":"hi \\ud800"}'
        handler.headers = {"Content-Length": str(len(raw))}
        handler.rfile = io.BytesIO(raw)
        handler.close_connection = False
        self.assertIsNone(handler._read_json())
        raw = b'{"text":"hi"}'
        handler.headers = {"Content-Length": str(len(raw))}
        handler.rfile = io.BytesIO(raw)
        self.assertEqual(handler._read_json(), {"text": "hi"})

    def test_https_origin_refused(self):
        handler = comp._CompanionHandler.__new__(
            comp._CompanionHandler)
        handler.client_address = ("192.168.1.9", 54321)
        msg = Message()
        msg["Host"] = "192.168.1.2:8765"
        msg["Origin"] = "https://192.168.1.2:8765"
        handler.headers = msg
        self.assertIsNotNone(handler._request_refusal())
        msg2 = Message()
        msg2["Host"] = "192.168.1.2:8765"
        msg2["Origin"] = "http://192.168.1.2:8765"
        handler.headers = msg2
        self.assertIsNone(handler._request_refusal())


class FileBoundsTests(unittest.TestCase):
    def test_root_identity_drift_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "shared"
            root.mkdir()
            (root / "a.txt").write_text("hi")
            session = _session()
            session.files_root = root
            root_stat = root.resolve().stat()
            session.files_root_id = (
                root_stat.st_dev, root_stat.st_ino)
            handler = _handler(session, None)
            path, error = handler._resolve_file("a.txt")
            self.assertIsNone(error)
            self.assertEqual(path.name, "a.txt")
            other = Path(td) / "other"
            other.mkdir()
            session.files_root = other
            path, error = handler._resolve_file("a.txt")
            self.assertIsNone(path)
            self.assertIn("changed", error)

    def test_download_special_file_refused_not_hung(self):
        if not hasattr(os, "mkfifo"):
            self.skipTest("no mkfifo")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            os.mkfifo(root / "pipe")
            (root / "real.txt").write_text("hello")
            session = _session()
            session.files_root = root
            token = session.issue_token("192.168.1.9")
            handler = _handler(
                session, token, path="/api/files/download?path=pipe")
            handler._download_file()
            self.assertEqual(handler.sent[0][0], 400)
            handler = _handler(session, token, path="/api/files")
            handler._list_files()
            self.assertEqual(handler.sent[0][0], 200)
            names = [e["name"] for e in handler.sent[0][1]["entries"]]
            self.assertEqual(names, ["real.txt"])

    def test_upload_format_char_filename_refused(self):
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            boundary = "BOUNDARY"
            name = "evil\u206a.txt"
            body = (
                "--%s\r\nContent-Disposition: form-data; "
                "name=\"file\"; filename=\"%s\"\r\n\r\n"
                "data\r\n--%s--\r\n"
                % (boundary, name, boundary)).encode("utf-8")
            handler = _handler(
                session, token, path="/api/files/upload")
            handler.headers["Content-Type"] = (
                "multipart/form-data; boundary=%s" % boundary)
            handler.headers["Content-Length"] = str(len(body))
            handler.rfile = io.BytesIO(body)
            handler._upload_file()
            self.assertEqual(handler.sent[0][0], 400)
            self.assertEqual(list(Path(td).iterdir()), [])


class ClientHonestyTests(unittest.TestCase):
    def _client(self, status, headers, raw):
        client = CompanionClient(
            "127.0.0.1",
            transport=lambda m, u, b, h: (status, headers, raw))
        client._token = "tok"
        return client

    def test_401_clears_stale_pairing(self):
        client = self._client(401, {}, b'{"error":"no"}')
        ok, _reason = client.status()
        self.assertFalse(ok)
        self.assertFalse(client.paired)

    def test_non_200_and_duplicate_keys_not_success(self):
        client = self._client(302, {}, b'{"running":true}')
        ok, _reason = client.status()
        self.assertFalse(ok)
        client = self._client(
            200, {}, b'{"running":false,"running":true}')
        ok, _reason = client.status()
        self.assertFalse(ok)

    def test_screen_content_type_must_start_with_image(self):
        client = self._client(
            200, {"Content-Type": "text/html; image/png"}, b"<html>")
        ok, _reason = client.screen()
        self.assertFalse(ok)
        client = self._client(
            200, {"Content-Type": "image/jpeg"}, b"\xff\xd8x")
        ok, raw = client.screen()
        self.assertTrue(ok)
        self.assertEqual(raw, b"\xff\xd8x")

    def test_touch_amount_and_path_bounds(self):
        client = self._client(200, {}, b'{"result":"x"}')
        ok, _reason = client.touch("click", amount=5)
        self.assertFalse(ok)
        ok, _reason = client.list_files("a" * 5000)
        self.assertFalse(ok)
        ok, _reason = client.download_file("a" * 5000)
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
