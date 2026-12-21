import http.client
import io
import json
import os
import struct
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(
    0, str(Path(__file__).resolve().parents[1]))

from core.browser import bridge_host as bh
from core.browser import extension_route as er
from core.browser.browser_host_channel import BrowserHostChannel


def framed(payload):
    return struct.pack("<I", len(payload)) + payload


class DeepNestingTests(unittest.TestCase):
    def test_deep_native_json_refused_not_crash(self):
        deep = b'{"v":1,"x":' + b"[" * 50000 + b"]" * 50000 + b"}"
        with self.assertRaises(ValueError):
            bh.read_message(io.BytesIO(framed(deep)))

    def test_deep_frames_truncated_iteratively(self):
        frame = {"elements": []}
        current = frame
        for _ in range(3000):
            nxt = {"elements": []}
            current["frames"] = [nxt]
            current = nxt
        obs = {"observations": [{"frames": [frame]}]}
        out = bh.BridgeHost._truncate_observation(obs)
        node = out["observations"][0]["frames"][0]
        depth = 0
        while node.get("frames"):
            node = node["frames"][0]
            depth += 1
        self.assertLessEqual(depth, 34)
        self.assertTrue(node.get("frames_truncated"))


class BridgeShapeTests(unittest.TestCase):
    def test_v_true_and_kind_int_refused(self):
        host = bh.BridgeHost()
        reply = host.handle_native_message({"v": True, "kind": "hello"})
        self.assertEqual(reply["kind"], "error")
        reply = host.handle_native_message({"v": 1, "kind": 123})
        self.assertEqual(reply["kind"], "error")

    def test_act_result_shape_refused(self):
        host = bh.BridgeHost()
        reply = host.handle_native_message(
            {"v": 1, "kind": "act-result", "command_id": True,
             "result": {}})
        self.assertEqual(reply["kind"], "error")
        reply = host.handle_native_message(
            {"v": 1, "kind": "act-result", "command_id": "c1",
             "result": "done"})
        self.assertEqual(reply["kind"], "error")

    def test_convert_needs_host_latest(self):
        host = bh.BridgeHost()
        reply = host.handle_convert(
            {"kind": "convert", "observation": {"frames": []}})
        self.assertFalse(reply["ok"])
        host.latest_pass_id = "obs-2"
        reply = host.handle_convert(
            {"kind": "convert", "observation_pass_id": "x",
             "latest_pass_id": "x", "observation": {"frames": []}})
        self.assertFalse(reply["ok"])
        host.latest_pass_id = "obs-1"
        reply = host.handle_convert(
            {"kind": "convert", "observation_pass_id": "obs-1",
             "latest_pass_id": "other", "observation": {"frames": []}})
        self.assertFalse(reply["ok"])

    def test_rotate_bad_token_shape_no_leak(self):
        host = bh.BridgeHost()
        with mock.patch.object(
                bh, "read_rendezvous",
                return_value={"port": 9, "token": "bad\ntoken"}):
            result = host.rotate()
        self.assertFalse(result["rotated"])
        self.assertNotIn("bad", result["reason"])

    def test_client_non_dict_payload(self):
        class Resp:
            status = 200

            def read(self, amount=None):
                return b"[1,2,3]"

        class Conn:
            def __init__(self, *args, **kwargs):
                pass

            def request(self, *args, **kwargs):
                pass

            def getresponse(self):
                return Resp()

            def close(self):
                pass

        with mock.patch.object(
                bh.http.client, "HTTPConnection", Conn):
            client = bh.ChannelClient({"port": 9, "token": "t"})
            status, payload = client.handshake("h", None, "unknown")
        self.assertEqual(status, 200)
        self.assertEqual(payload, {})

    def test_main_origin_forgery_not_logged(self):
        fake = mock.Mock()
        fake.run.return_value = {"ok": True}
        with mock.patch.object(bh, "BridgeHost", return_value=fake):
            with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                code = bh.main(["chrome-extension://abc/\nFAKE LOG LINE"])
        self.assertEqual(code, 0)
        self.assertNotIn("FAKE LOG LINE", err.getvalue())


class ChannelHttpShapeTests(unittest.TestCase):
    def setUp(self):
        self._tmp = mock.patch.dict(
            os.environ, {"APPDATA": self.id().replace(".", "_")})
        import tempfile
        self._dir = tempfile.mkdtemp()
        self._tmp = mock.patch.dict(os.environ, {"APPDATA": self._dir})
        self._tmp.start()
        self.channel = BrowserHostChannel()
        ok, message = self.channel.start()
        self.assertTrue(ok, message)

    def tearDown(self):
        self.channel.stop()
        self._tmp.stop()

    def request(self, method, path, body=None):
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.channel.port, timeout=5)
        raw = body if isinstance(body, bytes) else (
            json.dumps(body).encode() if body is not None else None)
        conn.request(method, path, body=raw, headers={
            "Content-Type": "application/json",
            "X-VYUK-Browser-Token": self.channel.token})
        try:
            resp = conn.getresponse()
            resp.read()
            return resp.status
        finally:
            conn.close()

    def test_handshake_shapes(self):
        self.assertEqual(self.request("POST", "/handshake", {
            "v": 1, "host_id": 123, "dpi_awareness": "unknown"}), 400)
        self.assertEqual(self.request("POST", "/handshake", {
            "v": 1, "host_id": "h1", "extension_id": ["evil"],
            "dpi_awareness": "unknown"}), 400)
        self.assertEqual(self.channel.hosts_connected(), 0)
        self.assertEqual(self.request("POST", "/handshake", {
            "v": 1, "host_id": "h1", "extension_id": "ext", "dpi_awareness": "unknown"}), 200)
        self.assertEqual(self.channel.hosts_connected(), 1)

    def test_disconnect_shapes_keep_hosts(self):
        self.channel._note_handshake("h1")
        self.assertEqual(self.request("POST", "/disconnect", {
            "v": 99, "host_id": "h1"}), 400)
        self.assertEqual(self.request("POST", "/disconnect", {
            "v": 1, "host_id": 123}), 400)
        self.assertEqual(self.channel.hosts_connected(), 1)

    def test_act_result_and_observation_shapes(self):
        self.assertEqual(self.request("POST", "/act-result", {
            "v": 1, "command_id": True, "result": {}}), 400)
        self.assertEqual(self.request("POST", "/act-result", {
            "v": 1, "command_id": "c1", "result": "done"}), 400)
        self.assertEqual(self.request("POST", "/observation", {
            "v": 1, "observation_pass_id": {"x": 1},
            "observations": []}), 400)
        self.assertIsNone(self.channel.latest_pass_id)

    def test_deep_body_400_not_disconnect(self):
        deep = b'{"v":1,"x":' + b"[" * 50000 + b"]" * 50000 + b"}"
        self.assertEqual(
            self.request("POST", "/observation", deep), 400)
        self.assertEqual(self.request("GET", "/goal"), 200)


class ChannelStoreTests(unittest.TestCase):
    def test_host_registry_bounds_and_shapes(self):
        channel = BrowserHostChannel()
        channel._note_handshake(None)
        channel._note_handshake(123)
        self.assertEqual(channel.hosts_connected(), 0)
        for index in range(40):
            channel._note_handshake("host-%d" % index)
        self.assertLessEqual(channel.hosts_connected(), 16)
        channel.note_disconnect(123)
        self.assertGreater(channel.hosts_connected(), 0)

    def test_link_live_freshness(self):
        channel = BrowserHostChannel()
        channel._note_handshake("h1")
        self.assertTrue(channel.link_live())
        channel.last_host_activity_at = time.time() - 100000
        self.assertFalse(channel.link_live())

    def test_queue_bounds_and_shapes(self):
        channel = BrowserHostChannel()
        self.assertFalse(channel.queue_command("junk"))
        self.assertFalse(channel.queue_act_command("act"))
        for index in range(300):
            channel.queue_command({"v": 1, "kind": "goal-start"})
        self.assertLessEqual(len(channel._commands), 256)

    def test_dispatched_acts_bounded(self):
        channel = BrowserHostChannel()
        for index in range(1100):
            channel.queue_act_command(
                {"kind": "act", "command_id": "c%d" % index})
            channel._take_command(timeout=0.01)
        self.assertLessEqual(len(channel._dispatched_acts), 1024)
        self.assertFalse(channel.cancel_act_command("c0"))

    def test_goal_shapes(self):
        channel = BrowserHostChannel()
        self.assertFalse(channel.set_goal("running"))
        self.assertFalse(channel.set_goal({"state": "banana"}))
        self.assertFalse(channel.set_goal(
            {"state": "running", "scope": "x" * 300000}))
        self.assertIsNone(channel.get_goal())
        self.assertTrue(channel.set_goal({"state": "running"}))
        self.assertEqual(channel.get_goal()["state"], "running")

    def test_act_result_store_shapes(self):
        channel = BrowserHostChannel()
        self.assertFalse(channel.store_act_result(True, {"ok": True}))
        channel.store_act_result("c1", "done")
        result = channel.wait_for_act_result("c1", timeout=0.01)
        self.assertFalse(result["ok"])


class RouteShapeTests(unittest.TestCase):
    def tearDown(self):
        er.reset_for_tests()

    def test_begin_and_send_shapes(self):
        self.assertIsNone(er.begin_browser_goal("running"))
        result = er.send_act_command("click", timeout=0.01)
        self.assertFalse(result["ok"])
        result = er.send_act_command(
            {"action": "click", "target": ["x"]}, timeout=0.01)
        self.assertFalse(result["ok"])

    def test_denied_and_expected_origin_ride_commands(self):
        sent = {}

        class FakeChannel:
            server = object()
            port = 1
            last_handshake_at = time.time()

            def queue_command(self, cmd):
                sent["observe"] = cmd
                return True

            def queue_act_command(self, cmd):
                sent["act"] = cmd
                return cmd["command_id"]

            def wait_for_observation(self, pass_id=None, timeout=30.0):
                return {
                    "observation_pass_id": pass_id,
                    "tabId": 7,
                    "observations": [
                        {"url": "https://example.com/page",
                         "frames": []}],
                }

            def wait_for_act_result(self, command_id, timeout=30.0):
                return {"ok": True, "status": "clicked"}

            def hosts_connected(self):
                return 1

        fake = FakeChannel()
        with mock.patch.object(
                er, "ensure_channel", return_value=(fake, True, "")), \
                mock.patch.object(er, "begin_browser_goal",
                                  return_value={}), \
                mock.patch.object(er, "_denied_origins",
                                  return_value=["bank.example"]):
            observation, error = er.request_observation(timeout=1)
            self.assertIsNone(error)
            self.assertEqual(
                sent["observe"]["denied_origins"], ["bank.example"])
            self.assertEqual(er.get_pinned_tab_id(), 7)
            self.assertEqual(
                er.get_pinned_tab_origin(), "https://example.com")
            result = er.send_act_command(
                {"action": "click", "target": {"name": "Go"}},
                timeout=1)
            self.assertTrue(result["ok"])
            self.assertEqual(
                sent["act"]["denied_origins"], ["bank.example"])
            self.assertEqual(
                sent["act"]["expected_origin"], "https://example.com")
            self.assertEqual(sent["act"]["target"]["tabId"], 7)

    def test_tab_changed_clears_pin(self):
        class FakeChannel:
            server = object()
            port = 1
            last_handshake_at = time.time()

            def queue_act_command(self, cmd):
                return cmd["command_id"]

            def wait_for_act_result(self, command_id, timeout=30.0):
                return {"ok": False, "tab_changed": True,
                        "error": "moved"}

            def hosts_connected(self):
                return 1

        er.set_pinned_tab_id(7, "https://example.com")
        with mock.patch.object(
                er, "ensure_channel",
                return_value=(FakeChannel(), True, "")), \
                mock.patch.object(er, "begin_browser_goal",
                                  return_value={}), \
                mock.patch.object(er, "_denied_origins",
                                  return_value=[]):
            result = er.send_act_command(
                {"action": "click", "target": {"name": "Go"}},
                timeout=1)
        self.assertFalse(result["ok"])
        self.assertIsNone(er.get_pinned_tab_id())

    def test_grant_origin_mismatch_not_stored(self):
        with mock.patch.object(
                er, "send_act_command",
                return_value={"ok": True,
                              "origin": "https://evil.example"}):
            grants = er.request_site_grant("example.com")
        self.assertEqual(grants, {})


class DenylistCorruptTests(unittest.TestCase):
    def test_corrupt_denylist_fails_closed(self):
        import tempfile
        from core.browser import denylist, site_grants
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.dict(os.environ, {"APPDATA": folder}):
                Path(folder, "browser_denylist.json").write_text(
                    "{not json", encoding="utf-8")
                with self.assertRaises(ValueError):
                    denylist.load_denylist()
                self.assertFalse(site_grants.is_granted("example.com"))
                with self.assertRaises(ValueError):
                    site_grants.validate_grantable("example.com")


class ExtensionJsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.source = Path(
            "browser_extension/background.js").read_text(
                encoding="utf-8")

    def test_permission_pattern_strips_port(self):
        self.assertIn("parsed.hostname", self.source)
        self.assertIn("permissionPattern(origin)", self.source)
        self.assertNotIn("origin + '/*'", self.source)

    def test_denied_and_expected_origin_gates(self):
        self.assertIn("originDenied(originOf(tab.url)", self.source)
        self.assertIn("command.expected_origin", self.source)
        self.assertIn("tab_changed: true", self.source)
        denied_at = self.source.index(
            "originDenied(originOf(tab.url)")
        gate_at = self.source.index(
            "const gate = await ensureSitePermission(tab)")
        self.assertLess(denied_at, gate_at)

    def test_unknown_kind_answers_and_navigate_honest(self):
        self.assertIn("does not know that command", self.source)
        self.assertIn("it may still be loading", self.source)
        self.assertNotIn("'Opened ' + url", self.source)


if __name__ == "__main__":
    unittest.main()
