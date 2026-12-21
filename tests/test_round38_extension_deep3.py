import json
import os
import time
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from core.browser import extension_route as er
from core.browser.bridge_host import BridgeHost
from core.browser.browser_host_channel import BrowserHostChannel


class ChannelShapeTests(unittest.TestCase):
    def setUp(self):
        self._appdata = mock.patch.dict(
            os.environ, {"APPDATA": "/tmp/fz-test-appdata"})
        self._appdata.start()
        self.channel = BrowserHostChannel()
        ok, _message = self.channel.start()
        self.assertTrue(ok)

    def tearDown(self):
        self.channel.stop()
        self._appdata.stop()

    def request(self, path, body):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (self.channel.port, path),
            data=json.dumps(body).encode("utf-8"),
            headers={
                "X-VYUK-Browser-Token": self.channel.token,
                "Content-Type": "application/json",
            })
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_handshake_unhashable_dpi_refused_not_dropped(self):
        for level in (["per-monitor-v2"], {"x": 1}, 7, None):
            status, _payload = self.request("/handshake", {
                "v": 1, "host_id": "h1", "extension_id": "ext", "dpi_awareness": level})
            self.assertEqual(status, 403)
        self.assertEqual(self.channel.hosts_connected(), 0)
        status, _payload = self.request("/handshake", {
            "v": 1, "host_id": "h1", "extension_id": "",
            "dpi_awareness": "unknown"})
        self.assertEqual(status, 400)

    def test_handshake_carries_latest_pass_id(self):
        self.channel._note_observation("pass-42")
        status, payload = self.request("/handshake", {
            "v": 1, "host_id": "h1", "extension_id": "ext", "dpi_awareness": "unknown"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["latest_pass_id"], "pass-42")
        host = BridgeHost()
        host.latest_pass_id = payload["latest_pass_id"]
        refused = host.handle_convert({
            "observation_pass_id": "pass-old",
            "latest_pass_id": "pass-old",
            "observation": {"frames": []}})
        self.assertFalse(refused["ok"])

    def test_start_rendezvous_failure_rolls_back(self):
        channel = BrowserHostChannel()
        with mock.patch.object(
                BrowserHostChannel, "_write_rendezvous",
                side_effect=OSError("disk full")):
            ok, message = channel.start()
        self.assertFalse(ok)
        self.assertIn("nothing is listening", message)
        self.assertIsNone(channel.server)
        self.assertIsNone(channel.port)
        ok, _message = channel.start()
        self.assertTrue(ok)
        channel.stop()


class ChannelStoreBoundTests(unittest.TestCase):
    def test_duplicate_and_shaped_command_ids_refused(self):
        channel = BrowserHostChannel()
        self.assertEqual(channel.queue_act_command(
            {"kind": "act", "command_id": "dup"}), "dup")
        self.assertFalse(channel.queue_act_command(
            {"kind": "act", "command_id": "dup"}))
        self.assertFalse(channel.queue_act_command(
            {"kind": "act", "command_id": 123}))
        self.assertFalse(channel.queue_act_command(
            {"kind": "act", "command_id": True}))
        self.assertFalse(channel.queue_act_command(
            {"kind": "act", "command_id": "x" * 200}))
        channel._take_command(timeout=0.01)
        self.assertFalse(channel.queue_act_command(
            {"kind": "act", "command_id": "dup"}))
        channel.store_act_result("done-1", {"ok": True})
        self.assertFalse(channel.queue_act_command(
            {"kind": "act", "command_id": "done-1"}))

    def test_unserializable_and_oversize_commands_refused(self):
        channel = BrowserHostChannel()
        self.assertFalse(channel.queue_command(
            {"v": 1, "kind": "act", "x": object()}))
        self.assertFalse(channel.queue_command(
            {"v": 1, "kind": "act", "text": "x" * 300000}))
        self.assertTrue(channel.queue_command(
            {"v": 1, "kind": "goal-start"}))
        self.assertEqual(len(channel._commands), 1)

    def test_act_results_bounded(self):
        channel = BrowserHostChannel()
        for index in range(3000):
            self.assertTrue(channel.store_act_result(
                "r%d" % index, {"ok": True}))
        self.assertLessEqual(len(channel._results), 1024)
        self.assertIsNotNone(channel.wait_for_act_result(
            "r2999", timeout=0.01))

    def test_goal_stamps_so_expiry_can_prove_itself(self):
        channel = BrowserHostChannel()
        self.assertTrue(channel.set_goal({"state": "paused"}))
        goal = channel.get_goal()
        self.assertIn("updated_at", goal)
        old = time.time() - 3600
        self.assertTrue(channel.set_goal(
            {"state": "running", "updated_at": old,
             "started_at": old, "last_activity_at": old}))
        self.assertIsNone(channel.get_goal())


class RouteHonestyTests(unittest.TestCase):
    def tearDown(self):
        er.reset_for_tests()

    def test_origin_normalised_like_url_origin(self):
        self.assertEqual(
            er._origin_of_url("https://user:pass@Bank.COM:443/x"),
            "https://bank.com")
        self.assertEqual(
            er._origin_of_url("http://bank.com:80/x"),
            "http://bank.com")
        self.assertEqual(
            er._origin_of_url("https://bank.com:8443/x"),
            "https://bank.com:8443")
        self.assertEqual(
            er._origin_of_url("http://[::1]:8080/x"),
            "http://[::1]:8080")
        self.assertIsNone(er._origin_of_url("https://bank.com:99999/x"))
        self.assertIsNone(er._origin_of_url("file:///etc/passwd"))

    def test_begin_invalid_goal_records_nothing(self):
        channel = BrowserHostChannel()
        with mock.patch.object(
                er, "ensure_channel",
                return_value=(channel, True, "")):
            self.assertIsNone(er.begin_browser_goal({"state": "banana"}))
            self.assertIsNone(er.begin_browser_goal(
                {"state": "running", "scope": "x" * 300000}))
        self.assertIsNone(channel.get_goal())
        self.assertEqual(channel._commands, [])

    def test_caller_cannot_strip_denylist_or_pin(self):
        sent = {}

        class FakeChannel:
            server = object()
            port = 1

            def queue_act_command(self, cmd):
                sent["act"] = cmd
                return cmd["command_id"]

            def wait_for_act_result(self, command_id, timeout=30.0):
                return {"ok": True}

            def hosts_connected(self):
                return 1

        er.set_pinned_tab_id(7, "https://example.com")
        with mock.patch.object(
                er, "ensure_channel",
                return_value=(FakeChannel(), True, "")), \
                mock.patch.object(er, "begin_browser_goal",
                                  return_value={}), \
                mock.patch.object(er, "_denied_origins",
                                  return_value=["bank.example"]):
            result = er.send_act_command({
                "action": "click", "v": 2,
                "denied_origins": [],
                "expected_origin": "https://evil.example",
                "target": {"name": "Go"}}, timeout=1)
        self.assertTrue(result["ok"])
        self.assertEqual(sent["act"]["v"], 1)
        self.assertEqual(sent["act"]["denied_origins"], ["bank.example"])
        self.assertEqual(
            sent["act"]["expected_origin"], "https://example.com")

    def test_observation_for_other_tab_refused(self):
        class FakeChannel:
            server = object()
            port = 1

            def queue_command(self, cmd):
                return True

            def wait_for_observation(self, pass_id=None, timeout=30.0):
                return {"observation_pass_id": pass_id, "tabId": 9,
                        "observations": [
                            {"url": "https://example.com/",
                             "frames": []}]}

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
            observation, error = er.request_observation(timeout=1)
        self.assertIsNone(observation)
        self.assertIn("different tab", error)
        self.assertIsNone(er.get_pinned_tab_id())

    def test_grant_needs_true_ok_and_named_origin(self):
        for answer in ({"ok": "false", "origin": "https://example.com"},
                       {"ok": True},
                       {"ok": True, "origin": "not a url"},
                       {"ok": True, "origin": "https://evil.example"}):
            with mock.patch.object(
                    er, "send_act_command", return_value=answer):
                self.assertEqual(er.request_site_grant("example.com"), {})

    def test_pid_shape(self):
        self.assertFalse(er._pid_alive(True))
        self.assertFalse(er._pid_alive(1.5))
        self.assertFalse(er._pid_alive("123"))
        self.assertTrue(er._pid_alive(os.getpid()))


class BridgeBoundTests(unittest.TestCase):
    def test_observation_frames_and_text_boxes_bounded(self):
        frames = []
        for index in range(600):
            frames.append({
                "elements": [{
                    "name": "Go",
                    "text_boxes": [{"text": "x"}] * 200,
                }],
                "frames": [],
            })
        obs = {"observations": [{"frames": frames}]}
        BridgeHost._truncate_observation(obs)
        first = obs["observations"][0]["frames"][0]
        self.assertLessEqual(len(first["elements"][0]["text_boxes"]), 64)
        self.assertTrue(first["elements"][0]["text_boxes_truncated"])
        capped = [f for f in frames if f.get("frames_truncated")]
        self.assertTrue(capped)

    def test_observation_record_shapes_do_not_crash(self):
        for obs in ({"observations": "junk"},
                    {"observations": [{"frames": "junk"}]},
                    {"observations": [None, {"frames": [None]}]}):
            self.assertIs(BridgeHost._truncate_observation(obs), obs)


class ExtensionJsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.background = Path(
            "browser_extension/background.js").read_text(
                encoding="utf-8")
        cls.popup = Path(
            "browser_extension/popup.js").read_text(encoding="utf-8")

    def test_hello_needs_host_id(self):
        self.assertIn("typeof message.host_id !== 'string'",
                      self.background)
        self.assertIn("answered without an id", self.background)

    def test_goal_status_shape_and_session_truth(self):
        self.assertIn("items[GOAL_ACTIVE_KEY] === true",
                      self.background)
        self.assertIn("message.alarm === 'keep'", self.background)
        self.assertIn("Math.min(Math.max(value, 0)",
                      self.background)

    def test_popup_asks_status_on_open(self):
        self.assertIn("message.kind === 'status'", self.background)
        self.assertIn("kind: 'status'", self.popup)
        self.assertIn("reply.connected === true", self.popup)


if __name__ == "__main__":
    unittest.main()
