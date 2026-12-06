"""Phase 21 §8 — PC-to-PC remote control. The real
CompanionClient is exercised against a fake transport (no
sockets, no real target); the voice handlers are exercised
against a fake client through p21._PHASE21_INJECT. The only
real network the client ever touches is a private LAN address.
"""

import json
import tempfile
import unittest
from pathlib import Path

from core import phase21_tools as p21
from core.companion_client import CompanionClient


class FakeTransport:
    """Canned companion-server responses + a call log."""

    def __init__(self):
        self.calls = []
        self.paired_token = "tok-abc123"
        self.wrong_pin = False
        self.locked_out = False
        self.notify_fails = False
        self.screen_bytes = b"\xff\xd8\xff fake-jpeg"
        self.status_payload = {
            "running": True, "url": "http://192.168.1.20:8765",
            "port": 8765, "uptime_s": 3600, "screen_on": True,
            "screen_reason": "", "files_on": True,
            "files_root": "C:/Shared", "paired_devices": 1,
            "max_devices": 3, "screen_size": [1920, 1080]}

    def __call__(self, method, url, body, headers):
        self.calls.append((method, url, body, dict(headers or {})))
        path = url.split("://", 1)[-1].split("/", 1)[-1]
        path = "/" + path
        if path == "/api/pair":
            if self.locked_out:
                return 429, {}, b'{"error": "Too many wrong PINs."}'
            if self.wrong_pin:
                return 401, {}, b'{"error": "Wrong PIN."}'
            cookie = ("vyuk-companion=%s; HttpOnly; Path=/; "
                      "Max-Age=28800; SameSite=Strict"
                      % self.paired_token)
            return 200, {"Set-Cookie": cookie}, b'{"paired": true}'
        if path == "/api/notify":
            if self.notify_fails:
                return 400, {}, b'{"error": "nope"}'
            return 200, {}, b'{"notified": true}'
        if path == "/api/unpair":
            return 200, {}, b'{"unpaired": true}'
        if path == "/api/status":
            return 200, {}, json.dumps(self.status_payload).encode()
        if path == "/screen.jpg":
            return 200, {"Content-Type": "image/jpeg"}, \
                self.screen_bytes
        if path == "/api/touch":
            return 200, {}, b'{"result": "Clicked (100, 200)."}'
        if path == "/api/type":
            return 200, {}, b'{"result": "Typed 5 characters."}'
        if path == "/api/key":
            return 200, {}, b'{"result": "Pressed alt+tab."}'
        if path == "/api/media":
            return 200, {}, b'{"result": "Volume 50%."}'
        if path == "/api/clipboard":
            if method == "GET":
                return 200, {}, b'{"text": "hello", "note": ""}'
            return 200, {}, b'{"result": "Clipboard set."}'
        if path.startswith("/api/files/download"):
            return 200, {
                "Content-Disposition":
                    'attachment; filename="notes.txt"',
            }, b"file-bytes"
        if path.startswith("/api/files"):
            return 200, {}, json.dumps({
                "path": "", "parent": None, "entries": [
                    {"name": "notes.txt", "kind": "file",
                     "size": 10, "path": "notes.txt"},
                    {"name": "pics", "kind": "dir", "size": 0,
                     "path": "pics"}]}).encode()
        if path == "/api/power":
            payload = json.loads(body or b"{}")
            if payload.get("action") in ("shutdown", "restart") \
                    and not payload.get("confirm"):
                return 400, {}, b'{"error": "shutdown needs a confirmation."}'
            return 200, {}, b'{"result": "Done."}'
        return 404, {}, b'{"error": "Unknown path."}'


class ClientTests(unittest.TestCase):
    def _client(self, host="127.0.0.1", **kw):
        transport = FakeTransport()
        return CompanionClient(host, transport=transport), transport

    def test_pair_stores_token_in_memory(self):
        client, transport = self._client()
        ok, reason = client.pair("123456")
        self.assertTrue(ok, reason)
        self.assertTrue(client.paired)
        self.assertEqual(client._token, "tok-abc123")

    def test_pair_wrong_pin(self):
        client, transport = self._client()
        transport.wrong_pin = True
        ok, reason = client.pair("000000")
        self.assertFalse(ok)
        self.assertIn("Wrong PIN", reason)
        self.assertFalse(client.paired)

    def test_pair_lockout(self):
        client, transport = self._client()
        transport.locked_out = True
        ok, reason = client.pair("000000")
        self.assertFalse(ok)
        self.assertIn("locked", reason)

    def test_public_address_refused_without_contact(self):
        client, transport = self._client(host="8.8.8.8")
        ok, reason = client.pair("123456")
        self.assertFalse(ok)
        self.assertIn("LAN-only", reason)
        self.assertEqual(transport.calls, [])

    def test_unresolvable_host_refused(self):
        # This VM's DNS wildcard-answers unknown names, so the
        # failure is injected at getaddrinfo instead.
        import socket
        from unittest import mock

        client, transport = self._client(host="other-pc")
        with mock.patch.object(
                socket, "getaddrinfo",
                side_effect=socket.gaierror("Name or service not known")):
            ok, reason = client.pair("123456")
        self.assertFalse(ok)
        self.assertIn("resolve", reason)
        self.assertEqual(transport.calls, [])

    def test_authed_calls_carry_cookie(self):
        client, transport = self._client()
        client.pair("123456")
        client.status()
        _method, _url, _body, headers = transport.calls[-1]
        self.assertEqual(headers.get("Cookie"),
                         "vyuk-companion=tok-abc123")

    def test_unpair_forgets_token(self):
        client, transport = self._client()
        client.pair("123456")
        client.unpair()
        self.assertFalse(client.paired)
        self.assertIsNone(client._token)

    def test_screen_download_power(self):
        client, transport = self._client()
        client.pair("123456")
        ok, frame = client.screen()
        self.assertTrue(ok)
        self.assertEqual(frame, b"\xff\xd8\xff fake-jpeg")
        ok, result = client.download_file("notes.txt")
        self.assertTrue(ok)
        self.assertEqual(result, ("notes.txt", b"file-bytes"))
        ok, reason = client.power("shutdown", confirm=False)
        self.assertFalse(ok)
        self.assertIn("confirmation", reason)
        ok, _result = client.power("shutdown", confirm=True)
        self.assertTrue(ok)


class FakeClient:
    """A paired companion client for the handler tests."""

    def __init__(self):
        self.calls = []
        self.notify_fails = False
        self.pair_fails = False

    def pair(self, pin):
        self.calls.append(("pair", pin))
        if self.pair_fails:
            return False, "Wrong PIN."
        return True, ""

    def unpair(self):
        self.calls.append(("unpair",))
        return True, ""

    def notify(self, text):
        self.calls.append(("notify", text))
        if self.notify_fails:
            return False, "banner refused"
        return True, ""

    def status(self):
        return True, {"running": True, "uptime_s": 3600,
                      "paired_devices": 1, "screen_on": True,
                      "files_on": False}

    def screen(self):
        return True, b"\xff\xd8\xff fake-jpeg"

    def touch(self, action, **kw):
        self.calls.append(("touch", action, kw))
        return True, "Clicked."

    def type_text(self, text):
        self.calls.append(("type", text))
        return True, "Typed."

    def press_key(self, keys):
        self.calls.append(("key", keys))
        return True, "Pressed."

    def media(self, action=None, percent=None):
        self.calls.append(("media", action, percent))
        return True, "Done."

    def clipboard_get(self):
        return True, {"text": "hello", "note": ""}

    def clipboard_set(self, text):
        self.calls.append(("clipboard_set", text))
        return True, "Clipboard set."

    def list_files(self, path=""):
        return True, {"entries": [
            {"name": "notes.txt", "kind": "file"},
            {"name": "pics", "kind": "dir"}]}

    def download_file(self, path):
        return True, ("notes.txt", b"file-bytes")

    def power(self, action, confirm=False):
        self.calls.append(("power", action, confirm))
        return True, "Done."


class HandlerTests(unittest.TestCase):
    def setUp(self):
        self._saved = dict(p21._PHASE21_INJECT)
        self._tmp = tempfile.TemporaryDirectory()
        self._saved_data_dir = p21._DATA_DIR
        p21._DATA_DIR = Path(self._tmp.name)
        self.fake = FakeClient()
        p21._PHASE21_INJECT["pc2pc_client"] = lambda: self.fake
        self.wakes = []
        p21._PHASE21_INJECT["wake"] = lambda mac: (
            self.wakes.append(mac), "packet sent")[1]
        p21._PC2PC["client"] = None
        p21._PC2PC["target"] = None
        p21._PC2PC["host"] = None

    def tearDown(self):
        p21._PHASE21_INJECT.clear()
        p21._PHASE21_INJECT.update(self._saved)
        p21._DATA_DIR = self._saved_data_dir
        p21._PC2PC["client"] = None
        p21._PC2PC["target"] = None
        p21._PC2PC["host"] = None
        self._tmp.cleanup()

    def _connect(self, **kw):
        return json.loads(p21.connect_other_pc_handler(**kw))

    def test_connect_needs_target_host_pin(self):
        self.assertIn("Which PC", self._connect()["message"])
        result = self._connect(target="desk")
        self.assertIn("address", result["message"])
        result = self._connect(target="desk", host="192.168.1.20")
        self.assertIn("PIN", result["message"])

    def test_connect_records_target_not_pin_or_token(self):
        result = self._connect(target="desk", host="192.168.1.20",
                               mac="AA:BB:CC:DD:EE:FF", pin="123456")
        self.assertTrue(result["ok"], result)
        self.assertEqual(self.wakes, ["AA:BB:CC:DD:EE:FF"])
        saved = json.loads(
            (Path(self._tmp.name) / "phase21-pc2pc.json")
            .read_text())
        self.assertEqual(saved["targets"]["desk"]["host"],
                         "192.168.1.20")
        blob = json.dumps(saved).lower()
        self.assertNotIn("123456", blob)
        self.assertNotIn("token", blob)
        # The banner was posted to the target.
        self.assertTrue(any(c[0] == "notify" for c in self.fake.calls))

    def test_connect_wrong_pin_no_session(self):
        self.fake.pair_fails = True
        result = self._connect(target="desk", host="192.168.1.20",
                               pin="000000")
        self.assertFalse(result["ok"])
        self.assertIn("Wrong PIN", result["message"])
        self.assertIsNone(p21._PC2PC["client"])

    def test_connect_banner_failure_refuses(self):
        self.fake.notify_fails = True
        result = self._connect(target="desk", host="192.168.1.20",
                               pin="123456")
        self.assertFalse(result["ok"])
        self.assertIn("banner", result["message"])
        self.assertIsNone(p21._PC2PC["client"])
        self.assertIn(("unpair",), self.fake.calls)

    def test_remote_needs_session(self):
        result = json.loads(p21.remote_control_handler(action="type",
                                                       text="hi"))
        self.assertFalse(result["ok"])
        self.assertIn("connect first", result["message"])

    def _connected(self):
        self.assertTrue(self._connect(
            target="desk", host="192.168.1.20", pin="123456")["ok"])

    def test_remote_click_type_key(self):
        self._connected()
        result = json.loads(p21.remote_control_handler(
            action="click", fx=0.5, fy=0.5))
        self.assertTrue(result["ok"], result)
        result = json.loads(p21.remote_control_handler(
            action="type", text="hello"))
        self.assertTrue(result["ok"])
        result = json.loads(p21.remote_control_handler(
            action="key", keys="alt+tab"))
        self.assertTrue(result["ok"])

    def test_remote_screen_saved(self):
        self._connected()
        result = json.loads(p21.remote_control_handler(action="screen"))
        self.assertTrue(result["ok"], result)
        shot = Path(result["screen_path"])
        self.assertTrue(shot.exists())
        self.assertEqual(shot.read_bytes(), b"\xff\xd8\xff fake-jpeg")

    def test_remote_clipboard_files_download(self):
        self._connected()
        result = json.loads(p21.remote_control_handler(
            action="clipboard"))
        self.assertIn("hello", result["message"])
        result = json.loads(p21.remote_control_handler(
            action="files", path=""))
        self.assertIn("notes.txt", result["message"])
        result = json.loads(p21.remote_control_handler(
            action="download", path="notes.txt"))
        self.assertTrue(result["ok"], result)
        self.assertTrue(Path(result["local_path"]).exists())

    def test_remote_power_two_step(self):
        self._connected()
        result = json.loads(p21.remote_control_handler(
            action="power", power_action="shutdown"))
        self.assertFalse(result["ok"])
        self.assertTrue(result.get("needs_approval"))
        result = json.loads(p21.remote_control_handler(
            action="power", power_action="shutdown", confirm=True))
        self.assertTrue(result["ok"], result)

    def test_remote_status(self):
        self._connected()
        result = json.loads(p21.remote_control_handler(action="status"))
        self.assertTrue(result["ok"])
        self.assertIn("3600", result["message"])

    def test_disconnect_revokes_and_forgets(self):
        self._connected()
        result = json.loads(p21.disconnect_other_pc_handler())
        self.assertTrue(result["ok"])
        self.assertIn(("unpair",), self.fake.calls)
        self.assertIsNone(p21._PC2PC["client"])
        result = json.loads(p21.disconnect_other_pc_handler())
        self.assertIn("Not connected", result["message"])


if __name__ == "__main__":
    unittest.main()
