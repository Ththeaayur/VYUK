import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from core.browser import bridge_host as bh
from core.browser import denylist as deny
from core.browser import extension_route as er
from core.browser.browser_host_channel import (
    BrowserHostChannel, rendezvous_path)

ROOT = Path(__file__).resolve().parents[1]


class FakeChannel:
    server = object()
    port = 49152

    def __init__(self):
        self.obs = None
        self.res = None
        self.cmd = None

    def queue_command(self, cmd):
        self.cmd = cmd
        return True

    def queue_act_command(self, cmd):
        self.cmd = cmd
        return cmd["command_id"]

    def wait_for_observation(self, pass_id, timeout):
        return self.obs

    def wait_for_act_result(self, command_id, timeout):
        return self.res

    def get_goal(self):
        return {"state": "running", "started_at": 1,
                "last_activity_at": 1}

    def touch_goal(self):
        pass

    def set_goal(self, goal):
        return True


class ActFrameDenylistTests(unittest.TestCase):
    def test_act_js_refuses_denied_frame_before_acting(self):
        source = (ROOT / "browser_extension" / "act.js").read_text(
            encoding="utf-8")
        self.assertIn("frameDenied", source)
        self.assertIn("descriptor.denied_origins", source)
        self.assertLess(source.index("if (frameDenied())"),
                        source.index("var action ="))
        for name in ("background.js", "observe.js"):
            text = (ROOT / "browser_extension" / name).read_text(
                encoding="utf-8")
            self.assertIn(r"replace(/^\*\./, '')", text)


class ObservationTabTests(unittest.TestCase):
    def tearDown(self):
        er.reset_for_tests()

    def test_junk_or_missing_tab_id_refused(self):
        for tab_id in (True, "7", 7.0, -3, 0, None):
            fake = FakeChannel()
            fake.obs = {"tabId": tab_id, "observations": []}
            er._CHANNEL = fake
            er.set_pinned_tab_id(None)
            obs, error = er.request_observation(timeout=1)
            self.assertIsNone(obs, tab_id)
            self.assertIn("usable tab", error)
            self.assertIsNone(er.get_pinned_tab_id())
        fake = FakeChannel()
        fake.obs = {"observations": []}
        er._CHANNEL = fake
        er.set_pinned_tab_id(7)
        obs, error = er.request_observation(timeout=1)
        self.assertIsNone(obs)
        self.assertIsNone(er.get_pinned_tab_id())


class EchoAndResultShapeTests(unittest.TestCase):
    def tearDown(self):
        er.reset_for_tests()

    def test_observation_error_cleaned_and_capped(self):
        fake = FakeChannel()
        fake.obs = {"error": "x" * 5000 + "‮evil\nforged"}
        er._CHANNEL = fake
        obs, error = er.request_observation(timeout=1)
        self.assertIsNone(obs)
        self.assertLessEqual(len(error), 300)
        self.assertNotIn("‮", error)
        self.assertNotIn("\n", error)

    def test_act_result_ok_must_be_exact_true(self):
        for res in ({"ok": "false", "error": "nope"}, {"ok": 1},
                    {"ok": "true"}, {"error": "‮" + "y" * 900}):
            fake = FakeChannel()
            fake.res = res
            er._CHANNEL = fake
            er.set_pinned_tab_id(7, "https://a.example")
            out = er.send_act_command({"action": "click"}, timeout=1)
            self.assertIs(out["ok"], False, res)
            self.assertLessEqual(len(out["error"]), 300)
            self.assertNotIn("‮", out["error"])


class ProbeRendezvousTests(unittest.TestCase):
    def tearDown(self):
        er.reset_for_tests()

    def test_probe_requires_rendezvous_matching_channel(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"APPDATA": tmp}):
                channel = BrowserHostChannel()
                ok, _message = channel.start()
                self.assertTrue(ok)
                try:
                    er._CHANNEL = channel
                    channel._note_handshake("h1")
                    self.assertEqual(er.extension_probe(), (True, ""))
                    rendezvous_path().write_text(json.dumps({
                        "port": 1, "token": "deadbeef",
                        "pid": os.getpid(), "started": 0}),
                        encoding="utf-8")
                    live, reason = er.extension_probe()
                    self.assertFalse(live)
                    self.assertIn("does not match", reason)
                finally:
                    channel.stop()


class RendezvousShapeTests(unittest.TestCase):
    def test_port_range_started_and_size_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"APPDATA": tmp}):
                path = bh.rendezvous_path()
                base = {"port": 49152, "token": "a" * 64,
                        "pid": os.getpid(), "started": time.time()}
                path.write_text(json.dumps(base), encoding="utf-8")
                self.assertEqual(bh.read_rendezvous()["port"], 49152)
                for change in ({"port": 80}, {"port": 49253},
                               {"started": 0}, {"started": -5}):
                    bad = dict(base)
                    bad.update(change)
                    path.write_text(json.dumps(bad), encoding="utf-8")
                    with self.assertRaises(ValueError):
                        bh.read_rendezvous()
                big = dict(base)
                big["extra"] = "x" * 100000
                path.write_text(json.dumps(big), encoding="utf-8")
                with self.assertRaises(ValueError):
                    bh.read_rendezvous()


class DeadThreadTests(unittest.TestCase):
    def tearDown(self):
        er.reset_for_tests()

    def test_ensure_channel_restarts_dead_thread(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"APPDATA": tmp}):
                channel = BrowserHostChannel()
                ok, _message = channel.start()
                self.assertTrue(ok)
                er._CHANNEL = channel
                dead = threading.Thread(target=lambda: None)
                dead.start()
                dead.join()
                channel.thread = dead
                try:
                    fresh, ok, _message = er.ensure_channel()
                    self.assertTrue(ok)
                    self.assertIsNot(fresh, channel)
                    self.assertTrue(fresh.thread.is_alive())
                finally:
                    if er._CHANNEL is not None:
                        er._CHANNEL.stop()


class CallerTabAndDeniedTests(unittest.TestCase):
    def tearDown(self):
        er.reset_for_tests()

    def test_bool_tab_and_messy_denied_entries(self):
        fake = FakeChannel()
        fake.res = {"ok": True}
        er._CHANNEL = fake
        er.set_pinned_tab_id(1)
        out = er.send_act_command(
            {"action": "click", "tabId": True}, timeout=1)
        self.assertIs(out["ok"], False)
        self.assertIn("different tab", out["error"])
        fake = FakeChannel()
        fake.res = {"ok": True}
        er._CHANNEL = fake
        er.set_pinned_tab_id(7)
        out = er.send_act_command(
            {"action": "click",
             "denied_origins": ["https://*.Bank.Example.com:443/x",
                                "", 7, "bank.example.com."]},
            timeout=1)
        self.assertIs(out["ok"], True)
        self.assertEqual(fake.cmd["denied_origins"],
                         ["bank.example.com"])


class ActResultOverwriteTests(unittest.TestCase):
    def test_first_act_result_wins(self):
        channel = BrowserHostChannel()
        self.assertTrue(channel.store_act_result("a", {"ok": True}))
        self.assertFalse(
            channel.store_act_result("a", {"ok": False}))
        self.assertEqual(
            channel.wait_for_act_result("a", 1), {"ok": True})


class DenylistEmptyLabelTests(unittest.TestCase):
    def test_empty_labels_collapse_and_match(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"APPDATA": tmp}):
                deny.add_domain("bank.example.com")
                self.assertTrue(deny.is_denied_url(
                    "https://bank..example.com/login"))
                self.assertTrue(deny.is_denied_url(
                    "https://sub...bank.example.com/login"))
                self.assertEqual(
                    deny.add_domain("shop..example.com"),
                    ["bank.example.com", "shop.example.com"])


if __name__ == "__main__":
    unittest.main()
