import json
import os
import pathlib
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core import abuse_guard
from core import companion as comp
from core import record_family as rf
from core import social_send as ss
from core import state_bus
from core import voice_agent as va

RECT = (0, 0, 1600, 1000)


def _word(text, left, top):
    return {"text": text, "left": left, "top": top,
            "right": left + 60, "bottom": top + 20}


def _screen_words(header_name):
    return [
        _word("Mum", 120, 300),
        _word("hello", 120, 330),
        _word("wa.me/919876543210", 700, 55),
        _word(header_name, 700, 130),
        _word("online", 700, 158),
        _word("hello", 700, 900),
        _word("Mum,", 770, 900),
        _word("test", 840, 900),
    ]


class WhatsAppHeaderGeometryTests(unittest.TestCase):
    def test_chat_list_name_does_not_prove_open_conversation(self):
        words = _screen_words("Alice")
        header = ss.extract_header_text(words, RECT)
        self.assertEqual(header, "Alice\nonline")
        probe = {"text": " ".join(w["text"] for w in words),
                 "header_text": header,
                 "pane_text": ss.extract_pane_text(words, RECT)}
        ok, reason = ss.guard_check(
            probe, "Mum", "919876543210", "hello Mum, test")
        self.assertFalse(ok)
        self.assertEqual(reason, "header_mismatch")

    def test_open_header_name_passes(self):
        words = _screen_words("Mum")
        header = ss.extract_header_text(words, RECT)
        self.assertEqual(header, "Mum\nonline")
        probe = {"text": " ".join(w["text"] for w in words),
                 "header_text": header,
                 "pane_text": ss.extract_pane_text(words, RECT)}
        ok, reason = ss.guard_check(
            probe, "Mum", "919876543210", "hello Mum, test")
        self.assertTrue(ok, reason)

    def test_address_bar_number_is_not_header_evidence(self):
        words = [_word("wa.me/919876543210", 700, 130),
                 _word("Alice", 700, 170),
                 _word("hello", 700, 900)]
        header = ss.extract_header_text(words, RECT)
        self.assertNotIn("919876543210", header or "")

    def test_no_window_rect_means_unverifiable(self):
        self.assertIsNone(
            ss.extract_header_text(_screen_words("Mum"), None))
        self.assertIsNone(ss.extract_pane_text(
            _screen_words("Mum"), None))

    def test_message_below_header_is_not_header_evidence(self):
        words = [_word("Alice", 700, 130),
                 _word("online", 700, 158),
                 _word("Mum", 700, 420)]
        header = ss.extract_header_text(words, RECT)
        self.assertEqual(header, "Alice\nonline")


    def test_name_on_second_header_line_does_not_pass(self):
        words = [_word("Alice", 700, 130),
                 _word("Mum", 700, 158),
                 _word("hello", 700, 900)]
        header = ss.extract_header_text(words, RECT)
        probe = {"text": "Alice Mum hello",
                 "header_text": header,
                 "pane_text": "Alice Mum hello"}
        ok, reason = ss.guard_check(
            probe, "Mum", "919876543210", "hello")
        self.assertFalse(ok)
        self.assertEqual(reason, "header_mismatch")


class WhatsAppSendRefusalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp(prefix="f40_ss_"))
        self._orig_state_path = ss.state_path
        ss.state_path = lambda: str(self.tmp / "state.json")
        self._orig_counters = abuse_guard.counters_path
        abuse_guard.counters_path = lambda: self.tmp / "c.json"
        self.captured = []
        self._orig_append = rf.append_event
        self._orig_read = rf.read_events
        rf.append_event = self._append
        rf.read_events = self._read

    def tearDown(self):
        rf.append_event = self._orig_append
        rf.read_events = self._orig_read
        ss.state_path = self._orig_state_path
        abuse_guard.counters_path = self._orig_counters

    def _append(self, kind, data):
        self.captured.append((kind, dict(data)))
        return "evt-%d" % len(self.captured)

    def _read(self, kind, limit=50):
        found = [dict(d) for k, d in self.captured if k == kind]
        return [{"data": d} for d in reversed(found)][:limit]

    def _loader(self):
        return [("Mum", "phone: +91 98765 43210")]

    def _prepare(self):
        out = ss.social_send("prepare", recipient="Mum",
                             text="hello Mum, test",
                             _contacts_loader=self._loader)
        self.assertTrue(out.get("ok"), str(out))
        return out["draft_id"], out["text"]

    def test_send_refuses_wrong_conversation_and_presses_nothing(self):
        draft, approved = self._prepare()
        good = {"text": "Mum " + approved, "header_text": "Mum",
                "pane_text": "Mum " + approved}
        opened = ss.social_send(
            "open", text=approved, draft_id=draft,
            _reader=lambda: good, _opener=lambda url: True,
            _va_reader=lambda _k, _v: 3)
        self.assertTrue(opened.get("ok"), str(opened))
        wrong = {"text": "Mum Alice " + approved,
                 "header_text": "Alice online",
                 "pane_text": "Alice " + approved}
        presses = []
        out = ss.social_send(
            "send", text=approved, draft_id=draft,
            _reader=lambda: wrong,
            _presser=lambda: presses.append(1) or
            "Pressed hotkey: enter")
        self.assertFalse(out.get("ok"))
        self.assertEqual(out.get("guard"), "header_mismatch")
        self.assertEqual(presses, [])

    def test_open_refuses_when_header_cannot_be_isolated(self):
        draft, approved = self._prepare()
        out = ss.social_send(
            "open", text=approved, draft_id=draft,
            _reader=lambda: "Mum +91 98765 43210 " + approved,
            _opener=lambda url: True,
            _va_reader=lambda _k, _v: 3)
        self.assertFalse(out.get("ok"))
        self.assertEqual(out.get("guard"), "header_unverifiable")

    def test_read_refuses_wrong_conversation(self):
        probe = {"text": "Mum Alice secret plans",
                 "header_text": "Alice online",
                 "pane_text": "Alice secret plans"}
        out = ss.social_send(
            "read", recipient="Mum", _reader=lambda: probe,
            _opener=lambda url: True,
            _contacts_loader=self._loader)
        self.assertFalse(out.get("ok"))
        self.assertNotIn("secret plans", json.dumps(out))


class CompanionPinTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        data_dir = pathlib.Path(self.tmp.name) / "data"
        data_dir.mkdir()
        patchers = [
            mock.patch.object(comp, "_DATA_DIR", str(data_dir)),
            mock.patch("core.capture_guard.ensure_capture_allowed",
                       return_value=(True, "")),
            mock.patch("core.capture_guard.note_capture_started"),
            mock.patch("core.capture_guard.note_capture_ended"),
        ]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.session = comp._CompanionSession()
        self.addCleanup(self.session.stop)
        self.bus = state_bus.reset_state_bus()
        self.addCleanup(state_bus.reset_state_bus)
        self.events = []
        self.bus.subscribe(state_bus.CompanionPairingShown,
                           self.events.append)

    def test_pin_only_on_laptop_event_never_in_results(self):
        ok, message = self.session.start()
        self.assertTrue(ok, message)
        pin = self.session.pin
        self.assertRegex(pin or "", r"^\d{6}$")
        self.assertNotIn(pin, message)
        self.assertIn("pairing dialog on this laptop screen",
                      message)
        self.bus.drain()
        self.assertEqual(len(self.events), 1)
        self.assertEqual(self.events[0].pin, pin)
        self.assertEqual(self.events[0].url, self.session.url)
        ok, info = self.session.pairing_info()
        self.assertTrue(ok)
        self.assertNotIn("pin", info)
        self.assertNotIn(pin, json.dumps(info))
        self.assertTrue(info["pin_shown_on_laptop"])
        self.bus.drain()
        self.assertEqual(self.events[-1].pin, pin)
        ok, stopped = self.session.stop()
        self.assertTrue(ok, stopped)
        self.assertNotIn(pin, stopped)
        self.bus.drain()
        self.assertEqual(self.events[-1].pin, "")

    def test_no_window_means_no_pin_anywhere_in_result(self):
        state_bus.reset_state_bus()
        ok, message = self.session.start()
        self.assertTrue(ok, message)
        self.assertNotIn(self.session.pin, message)
        self.assertIn("no VYUK window is listening", message)
        ok, info = self.session.pairing_info()
        self.assertTrue(ok)
        self.assertFalse(info["pin_shown_on_laptop"])
        self.assertNotIn(self.session.pin, json.dumps(info))


class _RegisterPeer:
    def __init__(self, granted_expires=120):
        self.sock = socket.socket(socket.AF_INET,
                                  socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.sock.settimeout(0.5)
        self.granted = granted_expires
        self.registers = []
        self.stop = threading.Event()
        self._conn = None
        self.thread = threading.Thread(target=self._loop,
                                       daemon=True)

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join(timeout=2.0)
        self.sock.close()

    def _send(self, target, data):
        if self._conn != target:
            self.sock.connect(target)
            self._conn = target
        self.sock.send(data)

    def _loop(self):
        while not self.stop.is_set():
            try:
                data, addr = self.sock.recvfrom(65535)
            except (socket.timeout, OSError):
                continue
            msg = va.parse_sip(data)
            if msg is None or msg.is_response:
                continue
            if msg.method != "REGISTER":
                continue
            self.registers.append({
                "expires": msg.header("expires"),
                "contact": msg.header("contact"),
                "call_id": msg.header("call-id"),
                "auth": bool(msg.header("authorization")),
            })
            if not msg.header("authorization"):
                self._send(addr, va.build_sip_response(
                    401, "Unauthorized", msg,
                    [("WWW-Authenticate",
                      'Digest realm="test", nonce="abc123", '
                      'qop="auth", algorithm=MD5')]))
            else:
                echoed = (msg.header("contact") or "").split(";")[0]
                contact = "%s;expires=%d" % (echoed, self.granted)
                self._send(addr, va.build_sip_response(
                    200, "OK", msg, [("Contact", contact)]))


class SipRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.peer = _RegisterPeer()
        self.peer.start()
        self.addCleanup(self.peer.close)
        self.trunk = {"host": "127.0.0.1", "port": self.peer.port,
                      "user": "alice", "pass": "secret"}
        self.ua = va.SIPUA()
        self.addCleanup(self.ua.close)

    def test_granted_expiry_drives_refresh_schedule(self):
        ok, reason = self.ua.register(self.trunk)
        self.assertTrue(ok, reason)
        self.assertEqual(self.ua.registered_expires_s, 120)
        due = self.ua.refresh_due_at()
        self.assertAlmostEqual(
            due - self.ua.registered_at, 60.0, delta=1.0)
        state, left = self.ua.registration_state()
        self.assertEqual(state, "registered")
        self.assertGreater(left, 100)

    def test_refresh_reregisters_with_same_call_id(self):
        ok, _reason = self.ua.register(self.trunk)
        self.assertTrue(ok)
        va._LISTENER["next_refresh_at"] = time.monotonic() - 1
        self.assertTrue(
            va._refresh_registration_if_due(self.ua, self.trunk))
        authed = [r for r in self.peer.registers if r["auth"]]
        self.assertEqual(len(authed), 2)
        self.assertEqual(authed[0]["call_id"],
                         authed[1]["call_id"])
        self.assertEqual(va._LISTENER["last_refresh_error"], "")
        self.assertGreater(va._LISTENER["next_refresh_at"],
                           time.monotonic())

    def test_deregister_sends_expires_zero(self):
        ok, _reason = self.ua.register(self.trunk)
        self.assertTrue(ok)
        ok, reason = self.ua.deregister(self.trunk)
        self.assertTrue(ok, reason)
        authed = [r for r in self.peer.registers if r["auth"]]
        self.assertEqual(authed[-1]["expires"], "0")
        self.assertIn("expires=0", authed[-1]["contact"])
        state, _left = self.ua.registration_state()
        self.assertEqual(state, "unregistered")

    def test_lapsed_registration_is_reported_lapsed(self):
        ok, _reason = self.ua.register(self.trunk)
        self.assertTrue(ok)
        self.ua.registered_at = time.monotonic() - 1000
        state, left = self.ua.registration_state()
        self.assertEqual(state, "lapsed")
        self.assertLess(left, 0)
        saved = dict(va._LISTENER)
        try:
            va._LISTENER.update({
                "thread": threading.current_thread(),
                "ua": self.ua, "agent_id": 7, "calls": 2,
                "busy": False,
                "last_refresh_error": "no answer from the trunk"})
            info = va.listener_status()
            self.assertTrue(info["running"])
            self.assertEqual(info["registration"], "lapsed")
        finally:
            va._LISTENER.update(saved)

    def test_failed_refresh_schedules_retry_and_records_error(self):
        class _FailingUA:
            def refresh_due_at(self):
                return time.monotonic() - 1

            def register(self, trunk):
                return False, "no answer from the trunk (timeout)"

            def registration_state(self, now=None):
                return "registered", 40.0

        saved = dict(va._LISTENER)
        try:
            va._LISTENER["next_refresh_at"] = time.monotonic() - 1
            va._LISTENER["last_refresh_error"] = ""
            before = time.monotonic()
            self.assertTrue(va._refresh_registration_if_due(
                _FailingUA(), self.trunk))
            self.assertIn("no answer",
                          va._LISTENER["last_refresh_error"])
            retry_at = va._LISTENER["next_refresh_at"]
            self.assertGreater(retry_at, before)
            self.assertLessEqual(
                retry_at - before, va._REGISTER_RETRY_MAX_S)
        finally:
            va._LISTENER.update(saved)


class TrunkPasswordTests(unittest.TestCase):
    def test_password_in_tool_argument_is_refused(self):
        trunk, err = va.parse_trunk(json.dumps({
            "host": "sip.example.com", "user": "alice",
            "pass": "secret"}), _prompt=lambda h, u: "secret")
        self.assertIsNone(trunk)
        self.assertIn("do not put the trunk password", err)
        self.assertNotIn("secret", err)

    def test_password_alias_keys_are_refused(self):
        for key in ("password", "passwd", "secret", "Password",
                    "PASS", " Secret "):
            with self.subTest(key=key):
                trunk, err = va.parse_trunk(json.dumps({
                    "host": "sip.example.com", "user": "alice",
                    key: "hunter2"}), _prompt=lambda h, u: "hunter2")
                self.assertIsNone(trunk)
                self.assertIn("do not put the trunk password", err)
                self.assertNotIn("hunter2", err)

    def test_password_comes_from_operator_dialog(self):
        seen = []

        def prompt(host, user):
            seen.append((host, user))
            return "secret"

        trunk, err = va.parse_trunk(json.dumps({
            "host": "sip.example.com", "port": 5060,
            "user": "alice"}), _prompt=prompt)
        self.assertEqual(err, "")
        self.assertEqual(seen, [("sip.example.com", "alice")])
        self.assertEqual(trunk["pass"], "secret")

    def test_no_dialog_or_cancel_refuses_plainly(self):
        previous = va.register_trunk_password_prompt(None)
        try:
            trunk, err = va.parse_trunk(json.dumps({
                "host": "sip.example.com", "user": "alice"}))
            self.assertIsNone(trunk)
            self.assertIn("no trunk password dialog", err)
        finally:
            va.register_trunk_password_prompt(previous)
        trunk, err = va.parse_trunk(
            json.dumps({"host": "sip.example.com",
                        "user": "alice"}),
            _prompt=lambda h, u: None)
        self.assertIsNone(trunk)
        self.assertIn("no trunk password was entered", err)


if __name__ == "__main__":
    unittest.main()
