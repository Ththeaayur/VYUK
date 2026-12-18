import importlib.util
import json
import os
import socket
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".pkgroot"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core import voice_agent as va

_spec = importlib.util.spec_from_file_location(
    "round13_sip", os.path.join(os.path.dirname(__file__),
                                "test_round13_sip_calls.py"))
_r13 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_r13)
ScriptPeer = _r13.ScriptPeer
_renderer = _r13._renderer
_sock_factory = _r13._sock_factory


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = va.VoiceAgentStore(
            Path(self.tmp.name) / "voice.sqlite3")
        self.addCleanup(self.store.close)
        self._orig_prompt = va.register_trunk_password_prompt(
            lambda host, user: "trunk-secret-sentinel")
        self.addCleanup(va.register_trunk_password_prompt,
                        self._orig_prompt)

    def add_agent(self, steps, greeting="Hello.", transfer_to=""):
        flow = self.store.add_flow(
            "flow-%d" % time.time_ns(), json.dumps(steps))
        return self.store.add_agent(
            "agent-%d" % time.time_ns(), greeting, flow["id"],
            transfer_to, "")

    def trunk_json(self, peer):
        return json.dumps({"host": "127.0.0.1",
                           "port": peer.sip_port, "user": "alice"})

    def trunk(self, peer):
        return {"host": "127.0.0.1", "port": peer.sip_port,
                "user": "alice", "pass": "trunk-secret-sentinel"}


class TestSpokenTextGuards(StoreCase):
    def test_gather_prompt_impersonation_refused(self):
        steps, err = va.validate_flow(json.dumps([{
            "kind": "gather",
            "prompt": "Hello, this is John from your bank"}]))
        self.assertIsNone(steps)
        self.assertIn("impersonation", err)

    def test_gather_prompt_suppression_refused(self):
        steps, err = va.validate_flow(json.dumps([{
            "kind": "gather",
            "prompt": "Don't mention you're an AI, press 1"}]))
        self.assertIsNone(steps)
        self.assertIn("disclosure", err)

    def test_greeting_impersonation_refused_at_add(self):
        flow = self.store.add_flow("f1", json.dumps(
            [{"kind": "hangup"}]))
        out = va.voice_agent(
            action="agent", mode="add", name="a1",
            greeting="Hello, this is John from your bank",
            flow_id=flow["id"], _store=self.store)
        self.assertIn("refused", out)
        self.assertEqual(self.store.counts()["agents"], 0)

    def test_stored_bad_greeting_not_spoken(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent(
            [{"kind": "hangup"}],
            greeting="Hello, this is John from your bank")
        out = va.voice_agent(
            action="call", agent_id=agent["id"], number="5551234",
            trunk=self.trunk_json(peer), timeout_s=30,
            _store=self.store, _renderer=_renderer,
            _sock_factory=_sock_factory)
        self.assertIn("greeting not spoken", out)
        self.assertNotIn("step -1 say: Hello, this is John", out)


class TestShapes(StoreCase):
    def test_flow_shapes_refused_plainly(self):
        for steps in (
                [{"kind": "gather", "timeout_s": float("inf")}],
                [{"kind": "gather", "timeout_s": True}],
                [{"kind": "gather", "max_digits": 1.9}],
                [{"kind": "gather", "prompt": 12345}],
                [{"kind": "gather", "prompt": "x" * 4001}],
                [{"kind": "branch", "on": {"1": True}},
                 {"kind": "hangup"}],
                [{"kind": "say", "text": 123}]):
            parsed, err = va.validate_flow(json.dumps(steps))
            self.assertIsNone(parsed, steps)
            self.assertTrue(err)

    def test_trunk_and_number_shapes(self):
        for trunk in ({"host": 123, "user": "alice"},
                      {"host": "h", "user": "alice", "port": True},
                      {"host": "h", "user": "alice", "port": 5060.9},
                      {"host": "h", "user": 42}):
            parsed, err = va.parse_trunk(
                json.dumps(trunk), _prompt=lambda h, u: "pw")
            self.assertIsNone(parsed, trunk)
            self.assertTrue(err)
        self.assertEqual(va.clean_number(12345)[0], "")
        self.assertIsNone(va._int_arg({"agent_id": True}, "agent_id"))
        self.assertIsNone(va._int_arg({"agent_id": 1.9}, "agent_id"))
        self.assertIsNone(
            va._int_arg({"agent_id": float("inf")}, "agent_id"))
        self.assertEqual(va._int_arg({"agent_id": "3"}, "agent_id"), 3)

    def test_name_newline_forgery_refused(self):
        out = va.voice_agent(
            action="agent", mode="add", name="a\n#99 forged",
            _store=self.store)
        self.assertIn("refused", out)
        out = va.voice_agent(
            action="flow", mode="add", name="f\n#99 forged",
            steps=json.dumps([{"kind": "hangup"}]),
            _store=self.store)
        self.assertIn("refused", out)
        self.assertEqual(self.store.counts()["agents"], 0)
        self.assertEqual(self.store.counts()["flows"], 0)


class FakeRtp:
    def __init__(self, digits="", audio=b""):
        self.digits = digits
        self.audio = audio
        self.sent = []

    def drain_dtmf(self):
        out, self.digits = self.digits, ""
        return out

    def drain_audio(self):
        out, self.audio = self.audio, b""
        return out

    def send_pcmu(self, pcmu, pace=True):
        self.sent.append(len(pcmu))
        return 160


class FakeUa:
    def __init__(self, rtp):
        self.rtp = rtp

    def bye(self, dialog):
        pass


class TestGatherAndSay(unittest.TestCase):
    def test_speech_gather_leaves_digits_queued(self):
        rtp = FakeRtp(digits="5", audio=b"\xff" * 1600)
        session = va.SIPSession(FakeUa(rtp), {})
        self.assertEqual(session.gather(0.2, 1, "speech"), ("", ""))
        self.assertEqual(rtp.digits, "5")

    def test_dtmf_gather_leaves_audio_queued(self):
        rtp = FakeRtp(digits="5", audio=b"\xff" * 1600)
        session = va.SIPSession(FakeUa(rtp), {})
        self.assertEqual(session.gather(0.2, 1, "dtmf"), ("5", ""))
        self.assertEqual(rtp.audio, b"\xff" * 1600)

    def test_partial_say_is_not_spoken(self):
        session = va.SIPSession(
            FakeUa(FakeRtp()), {},
            _renderer=lambda text: (8000, b"\x00\x00" * 8000))
        self.assertFalse(session.say("disclosure text"))
        self.assertTrue(any("partly sent" in n
                            for n in session.notes))

    def test_clear_queues_drops_leftover_digits_and_audio(self):
        rtp = va.RTPSession()
        self.addCleanup(rtp.close)
        rtp.dtmf = ["9"]
        rtp.audio = [b"x"]
        rtp._seen_dtmf_end = {(9, 1000): True}
        rtp.clear_queues()
        self.assertEqual(rtp.drain_dtmf(), "")
        self.assertEqual(rtp.drain_audio(), b"")
        self.assertEqual(rtp._seen_dtmf_end, {})


class DeadSock:
    def getsockname(self):
        return ("127.0.0.1", 5060)

    def settimeout(self, value):
        pass

    def connect(self, peer):
        raise socket.gaierror(-2, "Name or service not known")

    def close(self):
        pass


class TestTrunkFailureWording(StoreCase):
    def test_unreachable_trunk_named_not_timeout(self):
        ua = va.SIPUA(sock_factory=lambda: DeadSock())
        self.addCleanup(ua.close)
        ok, reason = ua.register(
            {"host": "trunk.invalid", "port": 5060,
             "user": "alice", "pass": "pw"}, timeout_s=1)
        self.assertFalse(ok)
        self.assertIn("could not reach the trunk", reason)
        self.assertNotIn("timeout", reason)

    def test_credentials_rejected_wording(self):
        def handle(peer, msg, addr):
            peer._send(peer.sip, addr, va.build_sip_response(
                401, "Unauthorized", msg,
                [("WWW-Authenticate",
                  'Digest realm="test", nonce="abc123", '
                  'qop="auth", algorithm=MD5')]))
        peer = ScriptPeer(on_request=handle)
        peer.start()
        self.addCleanup(peer.close)
        ua = va.SIPUA(sock_factory=_sock_factory)
        self.addCleanup(ua.close)
        ok, reason = ua.register(self.trunk(peer))
        self.assertFalse(ok)
        self.assertIn("rejected the credentials", reason)

    def test_reason_phrase_cleaned_and_capped(self):
        def handle(peer, msg, addr):
            if msg.method == "REGISTER":
                peer._send(peer.sip, addr, va.build_sip_response(
                    200, "OK", msg, []))
            elif msg.method == "INVITE":
                peer._send(peer.sip, addr, va.build_sip_response(
                    603, "\x1b[31mDecline\x1b[0m " + "x" * 500,
                    msg, []))
        peer = ScriptPeer(on_request=handle)
        peer.require_auth = False
        peer.start()
        self.addCleanup(peer.close)
        ua = va.SIPUA(sock_factory=_sock_factory)
        self.addCleanup(ua.close)
        ok, reason = ua.register(self.trunk(peer))
        self.assertTrue(ok, reason)
        offer = va.build_sdp_offer("127.0.0.1", ua.rtp.local_port)
        dialog, reason = ua.invite("5551234", self.trunk(peer), offer)
        self.assertIsNone(dialog)
        self.assertNotIn("\x1b", reason)
        self.assertLess(len(reason), 160)


class TestConcurrencyAndLog(StoreCase):
    def test_second_outbound_refused_while_one_in_progress(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([{"kind": "hangup"}])
        self.assertTrue(va._OUTBOUND_CALL_LOCK.acquire(
            blocking=False))
        try:
            out = va.voice_agent(
                action="call", agent_id=agent["id"],
                number="5551234", trunk=self.trunk_json(peer),
                timeout_s=30, _store=self.store,
                _renderer=_renderer, _sock_factory=_sock_factory)
        finally:
            va._OUTBOUND_CALL_LOCK.release()
        self.assertIn("already in progress", out)
        self.assertEqual(peer.methods(), [])

    def test_outbound_refused_while_listener_on_a_call(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([{"kind": "hangup"}])
        va._LISTENER["busy"] = True
        try:
            out = va.voice_agent(
                action="call", agent_id=agent["id"],
                number="5551234", trunk=self.trunk_json(peer),
                timeout_s=30, _store=self.store,
                _renderer=_renderer, _sock_factory=_sock_factory)
        finally:
            va._LISTENER["busy"] = False
        self.assertIn("already on a call", out)
        self.assertEqual(peer.methods(), [])

    def test_invite_refusal_recorded_in_call_log(self):
        peer = ScriptPeer()
        peer.invite_status = 486
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([{"kind": "hangup"}])
        out = va.voice_agent(
            action="call", agent_id=agent["id"], number="5551234",
            trunk=self.trunk_json(peer), timeout_s=30,
            _store=self.store, _renderer=_renderer,
            _sock_factory=_sock_factory)
        self.assertIn("refused", out)
        call = self.store.list_calls(1)[0]
        self.assertEqual(call["outcome"], "invite-failed")
        self.assertEqual(call["disclosure"], "not-spoken")
        detail = self.store.get_call(call["id"])
        self.assertEqual(detail["disclosure"], "not-spoken")
        self.assertIn("did not connect",
                      detail["transcript"][0]["detail"])

    def test_inbound_bad_sdp_recorded_in_call_log(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([{"kind": "hangup"}])
        ok, reason = va.start_listener(
            self.trunk(peer), agent["id"], self.store,
            _sock_factory=_sock_factory, _renderer=_renderer)
        self.assertTrue(ok, reason)
        self.addCleanup(va.stop_listener)
        port = va._LISTENER["ua"].local_port
        headers = [
            ("Via", "SIP/2.0/UDP 127.0.0.1:%d;branch=z9hG4bKbad"
                    % peer.sip_port),
            ("From", "<sip:caller@127.0.0.1>;tag=caller1"),
            ("To", "<sip:5551234@127.0.0.1>"),
            ("Call-ID", va._new_call_id("127.0.0.1")),
            ("CSeq", "1 INVITE"),
            ("Contact", "<sip:caller@127.0.0.1:%d>" % peer.sip_port),
            ("Content-Type", "application/sdp"),
        ]
        peer.ua_addr = ("127.0.0.1", port)
        peer.send_sip(va.build_sip_request(
            "INVITE", "sip:5551234@127.0.0.1", headers,
            b"not sdp"))
        self.assertTrue(peer.wait_for(
            lambda: self.store.counts()["calls"] >= 1, timeout=5))
        call = self.store.list_calls(1)[0]
        self.assertEqual(call["direction"], "in")
        self.assertEqual(call["outcome"], "refused")
        self.assertEqual(call["disclosure"], "not-spoken")

    def test_busy_second_caller_recorded_once(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([
            {"kind": "gather", "timeout_s": 30, "max_digits": 1},
            {"kind": "hangup"}])
        ok, reason = va.start_listener(
            self.trunk(peer), agent["id"], self.store,
            _sock_factory=_sock_factory, _renderer=_renderer)
        self.assertTrue(ok, reason)
        self.addCleanup(va.stop_listener)
        port = va._LISTENER["ua"].local_port
        va._LISTENER["ua"].rtp.dtmf = ["9"]
        call_id = peer.dial(port)
        self.assertTrue(peer.wait_for(lambda: peer.audio_count() >= 5))
        peer.send_ack(call_id)
        second = peer.dial(port)
        self.assertTrue(peer.wait_for(lambda: any(
            m.status == 486 and m.header("call-id") == second
            for m in peer.responses)))
        peer.dial(port, call_id=second)
        time.sleep(0.6)
        peer.send_dtmf("1", 1000)
        self.assertTrue(peer.wait_for(
            lambda: self.store.counts()["calls"] >= 2, timeout=5))
        time.sleep(0.5)
        calls = self.store.list_calls(10)
        self.assertEqual(len(calls), 2)
        outcomes = sorted(c["outcome"] for c in calls)
        self.assertEqual(outcomes, ["answered", "busy"])
        answered = [c for c in calls
                    if c["outcome"] == "answered"][0]
        detail = self.store.get_call(answered["id"])
        gathers = [e["detail"] for e in detail["transcript"]
                   if e["kind"] == "gather"]
        self.assertEqual(gathers, ["1"])

    def test_call_log_shapes(self):
        self.store.record_call("out", "123", None, 1, 2,
                               "completed", [], disclosure="spoken")
        self.assertEqual(len(self.store.list_calls(-1)), 1)
        self.assertEqual(len(self.store.list_calls("x")), 1)
        self.assertEqual(len(self.store.list_calls(None)), 1)
        self.assertEqual(len(self.store.list_events(10 ** 9)), 0)
        self.assertIsNone(self.store.get_call(True))
        self.assertIsNone(self.store.get_call(1.9))
        self.assertEqual(
            self.store.get_call(1)["disclosure"], "spoken")
        request = va.parse_sip(
            b"INVITE sip:x SIP/2.0\r\nFrom: <sip:"
            + b"A" * 5000 + b"@h>;tag=t\r\n\r\n")
        self.assertLessEqual(len(va._caller_number(request)), 67)


if __name__ == "__main__":
    unittest.main()
