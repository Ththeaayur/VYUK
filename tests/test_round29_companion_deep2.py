import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core import companion as comp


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
        handler.sent.append((status, data)))
    handler.close_connection = False
    handler._body_consumed = False
    return handler


class PowerConfirmTests(unittest.TestCase):
    def test_shutdown_confirm_must_be_true(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        for confirm in ("false", "no", "true", 1, 0, None, ["yes"]):
            handler = _handler(
                session, token,
                {"action": "shutdown", "confirm": confirm})
            with mock.patch.object(comp, "_funnel_call") as funnel:
                handler._post_power()
            funnel.assert_not_called()
            self.assertEqual(handler.sent[0][0], 400, repr(confirm))
        handler = _handler(
            session, token, {"action": "restart", "confirm": True})
        with mock.patch.object(
                comp, "_funnel_call",
                return_value=({"result": "ok"}, 200)) as funnel:
            handler._post_power()
        funnel.assert_called_once_with(
            "power_control", {"action": "restart", "confirm": True})


class InjectionShapeTests(unittest.TestCase):
    def test_non_string_text_keys_clipboard_refused_pre_funnel(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        cases = [
            ("_post_type", {"text": 123}),
            ("_post_type", {"text": ["a", "b"]}),
            ("_post_key", {"keys": ["ctrl", "c"]}),
            ("_post_key", {"keys": 5}),
            ("_post_clipboard", {"text": 42}),
            ("_post_clipboard", {"text": {"a": 1}}),
        ]
        for method, body in cases:
            handler = _handler(session, token, body)
            with mock.patch.object(comp, "_funnel_call") as funnel:
                getattr(handler, method)()
            funnel.assert_not_called()
            self.assertEqual(handler.sent[0][0], 400, (method, body))

    def test_fractional_touch_and_scroll_refused_pre_funnel(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        for body in ({"action": "move", "dx": 0.9, "dy": 0},
                     {"action": "move", "dx": 0, "dy": -0.5},
                     {"action": "scroll", "amount": 1.9}):
            handler = _handler(session, token, body)
            handler._cursor_position = lambda: ((100, 100), None)
            with mock.patch.object(comp, "_funnel_call") as funnel:
                handler._post_touch()
            funnel.assert_not_called()
            self.assertEqual(handler.sent[0][0], 400, body)

    def test_media_percent_and_action_together_refused(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        handler = _handler(
            session, token, {"action": "stop", "percent": 10})
        with mock.patch.object(comp, "_funnel_call") as funnel:
            handler._post_media()
        funnel.assert_not_called()
        self.assertEqual(handler.sent[0][0], 400)

    def test_notify_non_string_refused_without_crash(self):
        session = _session()
        for text in (123, ["hi"], {"a": 1}, None):
            ok, _reason = session.notify(text)
            self.assertFalse(ok, repr(text))


class SessionExpiryHonestyTests(unittest.TestCase):
    def test_status_and_last_seen_ignore_expired_tokens(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        session.tokens[token]["created"] = (
            time.time() - comp._SESSION_TTL_S - 1)
        self.assertEqual(session.status()["paired_devices"], 0)
        self.assertIsNone(session.last_seen())
        self.assertEqual(session.tokens, {})

    def test_expired_token_does_not_evict_live_device(self):
        session = _session()
        stale = session.issue_token("192.168.1.9")
        session.tokens[stale]["created"] = (
            time.time() - comp._SESSION_TTL_S - 1)
        live = [session.issue_token("192.168.1.%d" % (10 + i))
                for i in range(comp._MAX_DEVICES)]
        for token in live:
            self.assertIn(token, session.tokens)

    def test_pin_failure_bookkeeping_bounded_and_pruned(self):
        session = _session()
        session.locked_until["192.168.9.9"] = time.time() - 1
        session.pin_failures["192.168.9.8"] = [
            time.time() - comp._PIN_WINDOW_S - 1]
        for i in range(300):
            session._record_pin_failure("10.0.%d.%d" % (i // 250, i % 250))
        self.assertNotIn("192.168.9.9", session.locked_until)
        self.assertNotIn("192.168.9.8", session.pin_failures)
        self.assertLessEqual(len(session.pin_failures), 256)


class PortShapeTests(unittest.TestCase):
    def test_start_port_shapes_refused_plainly(self):
        session = comp._CompanionSession()
        for port in (True, 8765.9, "8765", 80, 1023, 8800, 99999, -1):
            ok, message = session.start(port)
            self.assertFalse(ok, repr(port))
            self.assertIn("port", message.lower(), repr(port))
            self.assertFalse(session.is_running())

    def test_files_root_shape_refused_plainly(self):
        session = comp._CompanionSession()
        ok, message = session.start(8765, ["x"])
        self.assertFalse(ok)
        self.assertIn("files_root", message)
        self.assertFalse(session.is_running())


class DownloadTests(unittest.TestCase):
    def _download(self, session, token, rel):
        handler = _handler(
            session, token, {},
            path="/api/files/download?path=" + rel)
        headers = []
        handler.send_response = lambda code: headers.append(
            ("code", code))
        handler.send_header = lambda k, v: headers.append((k, v))
        handler.end_headers = lambda: headers.append(("end", ""))
        return handler, headers

    def test_unicode_filename_header_latin1_safe_and_audited(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            name = "report-\U0001f4c4.txt"
            (root / name).write_bytes(b"hello")
            session = _session()
            session.files_root = root
            token = session.issue_token("192.168.1.9")
            handler, headers = self._download(session, token, name)
            with mock.patch.object(comp, "_audit") as audit:
                handler._download_file()
            self.assertEqual(handler.wfile.getvalue(), b"hello")
            for _key, value in headers:
                str(value).encode("latin-1")
            disposition = dict(headers)["Content-Disposition"]
            self.assertIn("filename*=UTF-8''", disposition)
            audit.assert_called_once()

    def test_revoked_mid_download_not_served_or_audited(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "a.txt").write_bytes(b"hello")
            session = _session()
            session.files_root = root
            token = session.issue_token("192.168.1.9")
            handler, _headers = self._download(session, token, "a.txt")
            real_valid = session.valid_token
            calls = []

            def revoke_after_first(tok, ip=None):
                calls.append(tok)
                if len(calls) == 1:
                    return real_valid(tok, ip)
                session.revoke_token(tok)
                return real_valid(tok, ip)

            session.valid_token = revoke_after_first
            with mock.patch.object(comp, "_audit") as audit:
                handler._download_file()
            self.assertEqual(handler.wfile.getvalue(), b"")
            self.assertEqual(handler.sent[0][0], 401)
            audit.assert_not_called()


class UploadTests(unittest.TestCase):
    def _upload(self, session, token, filename, data):
        boundary = "----vyuktest"
        body = (
            ("--%s\r\nContent-Disposition: form-data; "
             "name=\"file\"; filename=\"%s\"\r\n"
             "Content-Type: application/octet-stream\r\n\r\n"
             % (boundary, filename)).encode()
            + data + ("\r\n--%s--\r\n" % boundary).encode())
        handler = _handler(
            session, token, {}, path="/api/files/upload")
        handler.headers["Content-Type"] = (
            "multipart/form-data; boundary=%s" % boundary)
        handler.headers["Content-Length"] = str(len(body))
        handler.rfile = io.BytesIO(body)
        return handler

    def test_file_at_cap_with_multipart_overhead_accepted(self):
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            with mock.patch.object(
                    comp, "_FILE_UPLOAD_MAX_BYTES", 10):
                handler = self._upload(
                    session, token, "a.bin", b"0123456789")
                handler._upload_file()
            self.assertEqual(handler.sent[0][0], 200, handler.sent)
            self.assertEqual(
                (Path(td) / "a.bin").read_bytes(), b"0123456789")

    def test_file_over_cap_refused_and_not_written(self):
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            with mock.patch.object(
                    comp, "_FILE_UPLOAD_MAX_BYTES", 10):
                handler = self._upload(
                    session, token, "a.bin", b"0123456789x")
                handler._upload_file()
            self.assertEqual(handler.sent[0][0], 403)
            self.assertFalse((Path(td) / "a.bin").exists())

    def test_revoked_mid_upload_not_written(self):
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            handler = self._upload(session, token, "a.bin", b"data")
            real_valid = session.valid_token
            calls = []

            def revoke_after_first(tok, ip=None):
                calls.append(tok)
                if len(calls) == 1:
                    return real_valid(tok, ip)
                session.revoke_token(tok)
                return real_valid(tok, ip)

            session.valid_token = revoke_after_first
            handler._upload_file()
            self.assertEqual(handler.sent[0][0], 401)
            self.assertFalse((Path(td) / "a.bin").exists())

    def test_long_filename_and_folder_collision_plain(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "taken").mkdir()
            session = _session()
            session.files_root = root
            token = session.issue_token("192.168.1.9")
            handler = self._upload(
                session, token, "x" * 250 + ".txt", b"data")
            handler._upload_file()
            self.assertEqual(handler.sent[0][0], 400)
            handler = self._upload(session, token, "taken", b"data")
            handler._upload_file()
            self.assertEqual(handler.sent[0][0], 409)
            self.assertIn("folder", handler.sent[0][1]["error"])


class PhoneStatusTests(unittest.TestCase):
    def test_phone_status_omits_files_root_path(self):
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            handler = _handler(session, token, {}, path="/api/status")
            handler._get_status()
            status, payload = handler.sent[0]
            self.assertEqual(status, 200)
            self.assertTrue(payload["files_on"])
            self.assertNotIn("files_root", payload)


if __name__ == "__main__":
    unittest.main()
