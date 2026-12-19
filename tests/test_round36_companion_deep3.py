import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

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
        handler.sent.append((status, data)))
    handler._send_text = (
        lambda text, status=200, content_type="text/plain":
        handler.sent.append((status, text[:20])))
    handler.close_connection = False
    handler._body_consumed = False
    return handler


class ExactRoutingTests(unittest.TestCase):
    def test_prefix_lookalike_paths_are_unknown(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        for path in ("/api/statusXYZ", "/api/filesXYZ",
                     "/screen.jpgXYZ", "/api/clipboardXYZ"):
            handler = _handler(session, token, {}, path=path)
            handler.do_GET()
            self.assertEqual(handler.sent[0][0], 404, path)
        for path in ("/api/pairXYZ", "/api/powerXYZ",
                     "/api/unpairXYZ", "/api/typeXYZ"):
            handler = _handler(
                session, token,
                {"pin": "000000", "action": "lock", "text": "hi"},
                path=path)
            with mock.patch.object(comp, "_funnel_call") as funnel:
                handler.do_POST()
            funnel.assert_not_called()
            self.assertEqual(handler.sent[0][0], 404, path)
        self.assertIn(token, session.tokens)

    def test_root_with_query_serves_page(self):
        session = _session()
        handler = _handler(session, None, {}, path="/?from=qr")
        handler.do_GET()
        self.assertEqual(handler.sent[0][0], 200)


class FutureStampTests(unittest.TestCase):
    def test_future_pin_token_notify_untrusted(self):
        session = _session()
        session.pin_minted_at = time.time() + 3600
        self.assertTrue(session.pin_expired())
        self.assertEqual(
            session.attempt_pair("192.168.1.9", "123456")[0],
            "expired")
        session = _session()
        token = session.issue_token("192.168.1.9")
        session.tokens[token]["created"] = time.time() + 86400
        self.assertFalse(session.valid_token(token, "192.168.1.9"))
        self.assertEqual(session.status()["paired_devices"], 0)
        session = _session()
        session.notify("hi")
        session._notify["at"] = time.time() + 3600
        self.assertIsNone(session.pending_notify())

    def test_uptime_and_last_seen_never_future(self):
        session = _session()
        session.started_at = time.time() + 3600
        self.assertEqual(session.status()["uptime_s"], 0)
        token = session.issue_token("192.168.1.9")
        session.tokens[token]["last_seen"] = time.time() + 3600
        self.assertLessEqual(session.last_seen(), time.time() + 1)

    def test_far_future_lockout_untrusted(self):
        session = _session()
        session.locked_until["192.168.1.9"] = time.time() + 3600
        self.assertFalse(session._pin_locked("192.168.1.9"))
        outcome, token, _snap = session.attempt_pair(
            "192.168.1.9", "123456")
        self.assertEqual(outcome, "paired")
        self.assertTrue(token)


class PairingAndNotifyTests(unittest.TestCase):
    def test_success_clears_prior_failures(self):
        session = _session()
        for _ in range(4):
            session.attempt_pair("192.168.1.9", "000000")
        outcome, _token, _snap = session.attempt_pair(
            "192.168.1.9", session.pin)
        self.assertEqual(outcome, "paired")
        self.assertNotIn("192.168.1.9", session.pin_failures)
        session.attempt_pair("192.168.1.9", "000000")
        self.assertFalse(session._pin_locked("192.168.1.9"))

    def test_notify_ids_unique_and_stop_clears_banner(self):
        session = _session()
        ids = set()
        for i in range(5):
            session.notify("m%d" % i)
            ids.add(session._notify["id"])
        self.assertEqual(len(ids), 5)
        session._stop_impl()
        self.assertIsNone(session.pending_notify())

    def test_notify_tool_names_unpaired_wait(self):
        session = _session()
        with mock.patch.object(comp, "get_session",
                               return_value=session):
            result = comp._tool_notify_my_phone.__wrapped__("hello")
        self.assertIn("No phone is paired yet", result)
        session.issue_token("192.168.1.9")
        with mock.patch.object(comp, "get_session",
                               return_value=session):
            result = comp._tool_notify_my_phone.__wrapped__("hello again")
        self.assertIn("Sent to your phone", result)


class PowerAndShapeTests(unittest.TestCase):
    def test_confirm_false_refuses_lock_and_sleep(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        for action in ("lock", "sleep"):
            for confirm in (False, "false", 0, None):
                handler = _handler(
                    session, token,
                    {"action": action, "confirm": confirm})
                with mock.patch.object(comp, "_funnel_call") as funnel:
                    handler._post_power()
                funnel.assert_not_called()
                self.assertEqual(handler.sent[0][0], 400,
                                 (action, confirm))

    def test_unknown_action_echo_bounded_and_flat(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        handler = _handler(
            session, token, {"action": "x" * 5000 + "\nForged: yes"})
        handler._post_power()
        error = handler.sent[0][1]["error"]
        self.assertLess(len(error), 120)
        self.assertNotIn("\n", error)

    def test_touch_out_of_range_refused_not_clamped(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        for body in ({"action": "move", "dx": 99999, "dy": 0},
                     {"action": "scroll", "amount": 100},
                     {"action": "scroll", "amount": -21}):
            handler = _handler(session, token, body)
            handler._cursor_position = lambda: ((0, 0), None)
            with mock.patch.object(comp, "_funnel_call") as funnel:
                handler._post_touch()
            funnel.assert_not_called()
            self.assertEqual(handler.sent[0][0], 400, body)

    def test_key_length_and_controls_refused(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        for keys in ("ctrl+" + "x" * 500, "ctrl\nc"):
            handler = _handler(session, token, {"keys": keys})
            with mock.patch.object(comp, "_funnel_call") as funnel:
                handler._post_key()
            funnel.assert_not_called()
            self.assertEqual(handler.sent[0][0], 400, keys[:10])

    def test_oversized_json_body_named_413(self):
        session = _session()
        token = session.issue_token("192.168.1.9")
        handler = _handler(session, token, {}, path="/api/clipboard")
        handler.headers["Content-Length"] = str(
            comp._MAX_BODY_BYTES + 1)
        del handler._read_json
        handler.do_POST()
        self.assertEqual(handler.sent[0][0], 413)
        self.assertIn("too large", handler.sent[0][1]["error"])


class UploadCompletenessTests(unittest.TestCase):
    def _upload(self, session, token, body, declared=None):
        handler = _handler(
            session, token, {}, path="/api/files/upload")
        handler.headers["Content-Type"] = (
            "multipart/form-data; boundary=BB")
        handler.headers["Content-Length"] = str(
            declared if declared is not None else len(body))
        handler.rfile = io.BytesIO(body)
        return handler

    def test_short_read_refused_nothing_saved(self):
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            body = (b'--BB\r\nContent-Disposition: form-data; '
                    b'name="file"; filename="a.bin"\r\n\r\nDATA'
                    b'\r\n--BB--\r\n')
            handler = self._upload(
                session, token, body[:-10], declared=len(body))
            handler._upload_file()
            self.assertEqual(handler.sent[0][0], 400)
            self.assertIn("incomplete", handler.sent[0][1]["error"])
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_two_file_parts_refused_nothing_saved(self):
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            body = (
                b'--BB\r\nContent-Disposition: form-data; '
                b'name="file"; filename="b.bin"\r\n\r\nONE\r\n'
                b'--BB\r\nContent-Disposition: form-data; '
                b'name="file"; filename="c.bin"\r\n\r\nTWO\r\n'
                b'--BB--\r\n')
            handler = self._upload(session, token, body)
            handler._upload_file()
            self.assertEqual(handler.sent[0][0], 400)
            self.assertIn("2 files", handler.sent[0][1]["error"])
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_text_field_before_file_part_still_uploads(self):
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            body = (
                b'--BB\r\nContent-Disposition: form-data; '
                b'name="file"\r\n\r\ntext\r\n'
                b'--BB\r\nContent-Disposition: form-data; '
                b'name="file"; filename="d.bin"\r\n\r\nDATA\r\n'
                b'--BB--\r\n')
            handler = self._upload(session, token, body)
            handler._upload_file()
            self.assertEqual(handler.sent[0][0], 200, handler.sent)
            self.assertEqual(
                (Path(td) / "d.bin").read_bytes(), b"DATA")

    def test_unicode_long_filename_plain_400(self):
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            name = "\U0001f4c4" * 100 + ".txt"
            body = (
                '--BB\r\nContent-Disposition: form-data; '
                'name="file"; filename="%s"\r\n\r\nDATA\r\n'
                '--BB--\r\n' % name).encode()
            handler = self._upload(session, token, body)
            handler._upload_file()
            self.assertEqual(handler.sent[0][0], 400)
            self.assertEqual(list(Path(td).iterdir()), [])

    def test_spaced_filename_refused_not_renamed(self):
        with tempfile.TemporaryDirectory() as td:
            session = _session()
            session.files_root = Path(td)
            token = session.issue_token("192.168.1.9")
            body = (b'--BB\r\nContent-Disposition: form-data; '
                    b'name="file"; filename=" a.txt"\r\n\r\nDATA'
                    b'\r\n--BB--\r\n')
            handler = self._upload(session, token, body)
            handler._upload_file()
            self.assertEqual(handler.sent[0][0], 400)
            self.assertEqual(list(Path(td).iterdir()), [])


class FileListingTests(unittest.TestCase):
    def test_symlinked_root_lists_entries(self):
        with tempfile.TemporaryDirectory() as td:
            real = Path(td) / "real"
            real.mkdir()
            (real / "a.txt").write_text("x")
            (real / "sub").mkdir()
            (real / "sub" / "b.txt").write_text("y")
            link = Path(td) / "link"
            link.symlink_to(real, target_is_directory=True)
            session = _session()
            session.files_root = link
            token = session.issue_token("192.168.1.9")
            handler = _handler(session, token, {}, path="/api/files")
            with mock.patch.object(comp, "_audit"):
                handler._list_files()
            names = [e["name"] for e in handler.sent[0][1]["entries"]]
            self.assertEqual(names, ["a.txt", "sub"])
            handler = _handler(
                session, token, {}, path="/api/files?path=sub")
            with mock.patch.object(comp, "_audit"):
                handler._list_files()
            payload = handler.sent[0][1]
            self.assertEqual(payload["parent"], ".")
            self.assertEqual(payload["entries"][0]["path"],
                             str(Path("sub") / "b.txt"))

    def test_spaced_file_downloadable_and_audit_flat(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / " a.txt").write_bytes(b"spaced")
            (root / "a\nForged").mkdir()
            session = _session()
            session.files_root = root
            token = session.issue_token("192.168.1.9")
            handler = _handler(
                session, token, {},
                path="/api/files/download?path=" + quote(" a.txt"))
            handler.send_response = lambda code: None
            handler.send_header = lambda k, v: None
            handler.end_headers = lambda: None
            with mock.patch.object(comp, "_audit"):
                handler._download_file()
            self.assertEqual(handler.wfile.getvalue(), b"spaced")
            handler = _handler(
                session, token, {},
                path="/api/files?path=" + quote("a\nForged"))
            with mock.patch.object(comp, "_audit") as audit:
                handler._list_files()
            self.assertNotIn("\n", audit.call_args[0][1])


class ClientShapeTests(unittest.TestCase):
    def _client(self, response=(200, {}, b'{"result": "ok"}')):
        calls = []

        def transport(method, url, body, headers):
            calls.append((method, url, body))
            return response

        client = CompanionClient("192.168.1.5", transport=transport)
        return client, calls

    def test_power_confirm_false_string_never_confirms(self):
        client, calls = self._client()
        with mock.patch(
                "core.companion_client.socket.getaddrinfo",
                return_value=[(2, 1, 6, "", ("192.168.1.5", 8765))]):
            ok, _reason = client.power("shutdown", confirm="false")
        self.assertTrue(ok)
        self.assertIn(b'"confirm": false', calls[0][2])

    def test_non_string_inputs_refused_pre_transport(self):
        client, calls = self._client()
        for call in (lambda: client.type_text(123),
                     lambda: client.press_key(["ctrl", "c"]),
                     lambda: client.clipboard_set({"a": 1}),
                     lambda: client.notify(123),
                     lambda: client.pair(123456),
                     lambda: client.media(action=5),
                     lambda: client.media(percent="50"),
                     lambda: client.download_file(5),
                     lambda: client.list_files(5)):
            ok, _reason = call()
            self.assertFalse(ok)
        self.assertEqual(calls, [])

    def test_touch_fractional_and_bounds_refused(self):
        client, calls = self._client()
        for kwargs in ({"dx": 0.9}, {"amount": 0},
                       {"amount": 100}, {"dx": 99999},
                       {"dx": 1, "fx": 0.5, "fy": 0.5}):
            action = "scroll" if "amount" in kwargs else "move"
            ok, _reason = client.touch(action, **kwargs)
            self.assertFalse(ok, kwargs)
        self.assertEqual(calls, [])

    def test_port_and_host_shapes(self):
        for port in (True, 8765.9, "8765"):
            self.assertEqual(
                CompanionClient("192.168.1.5", port=port).port, 0,
                repr(port))
        self.assertEqual(CompanionClient(123).host, "")

    def test_pair_paired_must_be_true_and_cookie_case(self):
        client, _calls = self._client(
            (200, {"set-cookie": "vyuk-companion=tok; HttpOnly"},
             b'{"paired": true}'))
        with mock.patch(
                "core.companion_client.socket.getaddrinfo",
                return_value=[(2, 1, 6, "", ("192.168.1.5", 8765))]):
            ok, _reason = client.pair("123456")
        self.assertTrue(ok)
        self.assertTrue(client.paired)
        client, _calls = self._client(
            (200, {"Set-Cookie": "vyuk-companion=tok"},
             b'{"paired": "false"}'))
        with mock.patch(
                "core.companion_client.socket.getaddrinfo",
                return_value=[(2, 1, 6, "", ("192.168.1.5", 8765))]):
            ok, _reason = client.pair("123456")
        self.assertFalse(ok)
        self.assertFalse(client.paired)


if __name__ == "__main__":
    unittest.main()
