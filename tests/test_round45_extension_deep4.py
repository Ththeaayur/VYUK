import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from core.browser import bridge_host as bh
from core.browser import denylist as deny
from core.browser import extension_route as er
from core.browser import install_register as ir
from core.browser import site_grants as grants
from core.browser.browser_host_channel import BrowserHostChannel


class TmpSymlinkTests(unittest.TestCase):
    def test_rendezvous_and_manifest_writes_ignore_planted_tmp(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            victim = root / "victim.txt"
            victim.write_text("keep", encoding="utf-8")
            with mock.patch.dict(os.environ, {"APPDATA": tmp}):
                planted = root / "browser_host.json.tmp"
                planted.symlink_to(victim)
                channel = BrowserHostChannel()
                ok, _message = channel.start()
                try:
                    self.assertTrue(ok)
                    self.assertEqual(
                        victim.read_text(encoding="utf-8"), "keep")
                    data = json.loads(
                        (root / "browser_host.json").read_text(
                            encoding="utf-8"))
                    self.assertEqual(data["token"], channel.token)
                finally:
                    channel.stop()
            manifest = root / "host.json"
            (root / "host.json.tmp").symlink_to(victim)
            ir._write_json_file({"name": "x"}, manifest)
            self.assertEqual(victim.read_text(encoding="utf-8"), "keep")
            self.assertEqual(
                json.loads(manifest.read_text(encoding="utf-8")),
                {"name": "x"})


class AllowedOriginTests(unittest.TestCase):
    def test_preserved_origins_must_be_exact_extension_origins(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "m.json"
            good = "chrome-extension://" + "a" * 32 + "/"
            path.write_text(json.dumps({"allowed_origins": [
                "chrome-extension://*/", "https://evil.example/",
                good, good, 7]}), encoding="utf-8")
            self.assertEqual(ir._read_existing_origins(path), [good])
            path.write_text(json.dumps(
                {"allowed_origins": good}), encoding="utf-8")
            self.assertEqual(ir._read_existing_origins(path), [])
            path.write_text(json.dumps({"allowed_extensions": [
                "*", "vyuk@example.com", "bad id"]}),
                encoding="utf-8")
            self.assertEqual(
                ir._read_existing_extensions(path),
                ["vyuk@example.com"])
        manifest = ir.host_manifest(
            "x", "/tmp/launcher",
            allowed_origins=["chrome-extension://*/", good])
        self.assertEqual(manifest["allowed_origins"], [good])
        firefox = ir.firefox_host_manifest(
            "x", "/tmp/launcher", allowed_extensions=["*"])
        self.assertEqual(firefox["allowed_extensions"], [])


class DenylistStoreTests(unittest.TestCase):
    def test_percent_host_and_store_shapes_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"APPDATA": tmp}):
                deny.add_domain("bank.example.com")
                self.assertTrue(deny.is_denied_url(
                    "https://bank%2eexample.com/login"))
                self.assertTrue(deny.is_denied_url(
                    "https://sub.bank.example.com./login"))
                self.assertEqual(
                    er._origin_of_url("https://bank%2eexample.com/x"),
                    "https://bank.example.com")
                self.assertEqual(
                    grants.host_of("https://bank%2eexample.com/x"),
                    "bank.example.com")
                path = deny.denylist_path()
                for payload in (
                        '{"version": 99, "domains": ["a.example"]}',
                        '{"version": 1, "domains": ["a.example"],'
                        ' "domains": []}',
                        '{"version": 1, "domains": [7]}',
                        '{"version": 1, "domains": ["bank_example.com"]}',
                        '{"version": 1, "domains": [""]}'):
                    path.write_text(payload, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        deny.load_denylist()


class RoutePinTests(unittest.TestCase):
    def tearDown(self):
        er.reset_for_tests()

    def _fake(self, sent):
        class FakeChannel:
            server = object()
            port = 1

            def queue_act_command(self, cmd):
                sent["act"] = cmd
                return cmd["command_id"]

            def wait_for_act_result(self, command_id, timeout=30.0):
                sent["timeout"] = timeout
                return {"ok": True}

            def hosts_connected(self):
                return 1
        return FakeChannel()

    def test_caller_tab_expected_origin_and_command_id_do_not_win(self):
        sent = {}
        er.set_pinned_tab_id(7, "https://example.com")
        with mock.patch.object(
                er, "ensure_channel",
                return_value=(self._fake(sent), True, "")), \
                mock.patch.object(er, "begin_browser_goal",
                                  return_value={}), \
                mock.patch.object(er, "_denied_origins",
                                  return_value=[]):
            refused = er.send_act_command({
                "action": "click",
                "target": {"name": "Go", "tabId": 9}}, timeout=1)
            self.assertFalse(refused["ok"])
            self.assertNotIn("act", sent)
            result = er.send_act_command({
                "action": "click", "command_id": "planted",
                "expected_origin": "https://evil.example",
                "target": {"name": "Go"}}, timeout=100000)
        self.assertTrue(result["ok"])
        self.assertNotEqual(sent["act"]["command_id"], "planted")
        self.assertEqual(
            sent["act"]["expected_origin"], "https://example.com")
        self.assertEqual(sent["act"]["target"]["tabId"], 7)
        self.assertEqual(sent["timeout"], 300.0)

    def test_pin_origin_comes_from_main_frame_record(self):
        class FakeChannel:
            server = object()
            port = 1

            def queue_command(self, cmd):
                return True

            def wait_for_observation(self, pass_id=None, timeout=30.0):
                return {"observation_pass_id": pass_id, "tabId": 7,
                        "observations": [
                            {"url": "https://ads.example/frame",
                             "frame_id": 3, "frames": [{"depth": 0}]},
                            {"url": "https://example.com/page",
                             "frame_id": 0, "frames": [{"depth": 0}]},
                        ]}

            def hosts_connected(self):
                return 1

        with mock.patch.object(
                er, "ensure_channel",
                return_value=(FakeChannel(), True, "")), \
                mock.patch.object(er, "begin_browser_goal",
                                  return_value={}), \
                mock.patch.object(er, "_denied_origins",
                                  return_value=[]):
            observation, error = er.request_observation(timeout=1)
        self.assertIsNone(error)
        self.assertIsNotNone(observation)
        self.assertEqual(
            er.get_pinned_tab_origin(), "https://example.com")


class ChannelIdentityTests(unittest.TestCase):
    def test_disconnect_needs_named_host_and_queue_copies(self):
        channel = BrowserHostChannel()
        channel._note_handshake("h1")
        channel._note_handshake("h2")
        self.assertEqual(channel.note_disconnect(None), 2)
        self.assertEqual(channel.note_disconnect("h1"), 1)
        cmd = {"v": 1, "kind": "act", "command_id": "c1",
               "denied_origins": ["bank.example"]}
        self.assertEqual(channel.queue_act_command(cmd), "c1")
        cmd["denied_origins"].clear()
        queued = channel._take_command(timeout=0.1)
        self.assertEqual(queued["denied_origins"], ["bank.example"])


class BridgeHonestyTests(unittest.TestCase):
    def test_convert_without_observation_refused(self):
        host = bh.BridgeHost()
        result = host.handle_convert(
            {"observation_pass_id": "pass-1",
             "latest_pass_id": "pass-1"})
        self.assertFalse(result["ok"])

    def test_rendezvous_shapes_and_dead_pid_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"APPDATA": tmp}):
                path = bh.rendezvous_path()
                base = {"port": 49152, "token": "a" * 64,
                        "pid": os.getpid(), "started": time.time()}
                path.write_text(json.dumps(base), encoding="utf-8")
                self.assertEqual(bh.read_rendezvous()["port"], 49152)
                for change in ({"pid": 99999999},
                               {"token": "a b"},
                               {"started": time.time() + 100000},
                               {"pid": True}):
                    bad = dict(base)
                    bad.update(change)
                    path.write_text(json.dumps(bad), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        bh.read_rendezvous()
                path.write_text(
                    '{"port": 1, "port": 49152, "token": "%s",'
                    ' "pid": %d, "started": %f}'
                    % ("a" * 64, os.getpid(), time.time()),
                    encoding="utf-8")
                with self.assertRaises(ValueError):
                    bh.read_rendezvous()

    def test_main_passes_origin_extension_id(self):
        seen = {}

        class FakeHost:
            def __init__(self, extension_id=None):
                seen["extension_id"] = extension_id

            def run(self):
                return {"ok": True}

        with mock.patch.object(bh, "BridgeHost", FakeHost):
            code = bh.main(["chrome-extension://" + "a" * 32 + "/"])
        self.assertEqual(code, 0)
        self.assertEqual(seen["extension_id"], "a" * 32)


class ExtensionJsTests(unittest.TestCase):
    def test_trailing_dot_host_still_denied_in_js(self):
        root = Path(__file__).resolve().parent.parent
        background = (root / "browser_extension"
                      / "background.js").read_text(encoding="utf-8")
        observe = (root / "browser_extension"
                   / "observe.js").read_text(encoding="utf-8")
        self.assertIn(r".replace(/\.+$/, '')", background)
        self.assertIn(r".replace(/\.+$/, '')", observe)
        self.assertIn("parsed.hostname.toLowerCase()", background)


if __name__ == "__main__":
    unittest.main()
