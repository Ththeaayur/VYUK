import json
import math
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".pkgroot"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core import voice_agent as va


def _renderer(text):
    samples = [int(12000 * math.sin(2 * math.pi * 440 * i / 8000))
               for i in range(1600)]
    return (8000, struct.pack("<%dh" % len(samples), *samples))


def _failing_renderer(text):
    return (None, "no voice")


def _sock_factory():
    return socket.socket(socket.AF_INET, socket.SOCK_DGRAM)


class ScriptPeer:
    def __init__(self, on_request=None):
        self.sip = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sip.bind(("127.0.0.1", 0))
        self.sip_port = self.sip.getsockname()[1]
        self.sip.settimeout(0.2)
        self.rtp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rtp.bind(("127.0.0.1", 0))
        self.rtp_port = self.rtp.getsockname()[1]
        self.rtp.settimeout(0.2)
        self.on_request = on_request
        self.stop = threading.Event()
        self.raw = []
        self.requests = []
        self.responses = []
        self.rtp_packets = []
        self.client_rtp = None
        self.ua_addr = None
        self._conn = {}
        self._lock = threading.Lock()
        self._threads = []
        self.answer_sdp = None
        self.invite_status = 200
        self.require_auth = True

    def start(self):
        for target in (self._sip_loop, self._rtp_loop):
            thread = threading.Thread(target=target, daemon=True)
            thread.start()
            self._threads.append(thread)

    def close(self):
        self.stop.set()
        for thread in self._threads:
            thread.join(timeout=2.0)
        for sock in (self.sip, self.rtp):
            try:
                sock.close()
            except OSError:
                pass

    def _send(self, sock, target, data):
        if self._conn.get(id(sock)) != target:
            sock.connect(target)
            self._conn[id(sock)] = target
        sock.send(data)

    def send_sip(self, data):
        self._send(self.sip, self.ua_addr, data)

    def _sip_loop(self):
        while not self.stop.is_set():
            try:
                data, addr = self.sip.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            self.ua_addr = addr
            with self._lock:
                self.raw.append(data)
            msg = va.parse_sip(data)
            if msg is None:
                continue
            if msg.is_response:
                with self._lock:
                    self.responses.append(msg)
                if msg.status == 200:
                    answer = va.parse_sdp(msg.body)
                    if answer:
                        self.client_rtp = (answer["ip"],
                                           answer["port"])
                continue
            with self._lock:
                self.requests.append(msg)
            if self.on_request is not None:
                self.on_request(self, msg, addr)
                continue
            self.default_handle(msg, addr)

    def default_handle(self, msg, addr):
        method = msg.method
        if method in ("REGISTER", "INVITE") and self.require_auth \
                and not msg.header("authorization"):
            self._send(self.sip, addr, va.build_sip_response(
                401, "Unauthorized", msg,
                [("WWW-Authenticate",
                  'Digest realm="test", nonce="abc123", '
                  'qop="auth", algorithm=MD5')]))
            return
        if method == "REGISTER":
            self._send(self.sip, addr,
                       va.build_sip_response(200, "OK", msg, []))
        elif method == "INVITE":
            offer = va.parse_sdp(msg.body)
            if offer:
                self.client_rtp = (offer["ip"], offer["port"])
            if self.invite_status != 200:
                self._send(self.sip, addr, va.build_sip_response(
                    self.invite_status, "Refused", msg, []))
                return
            answer = self.answer_sdp or va.build_sdp_offer(
                "127.0.0.1", self.rtp_port)
            self._send(self.sip, addr, va.build_sip_response(
                200, "OK", msg,
                [("Content-Type", "application/sdp"),
                 ("To", msg.header("to") + ";tag=peer9")],
                answer.encode("utf-8")))
        elif method == "REFER":
            self._send(self.sip, addr, va.build_sip_response(
                202, "Accepted", msg, []))
        elif method in ("BYE", "CANCEL", "OPTIONS"):
            self._send(self.sip, addr,
                       va.build_sip_response(200, "OK", msg, []))

    def _rtp_loop(self):
        while not self.stop.is_set():
            try:
                data, _addr = self.rtp.recvfrom(2048)
            except socket.timeout:
                continue
            except OSError:
                break
            parsed = va.rtp_unpack(data)
            if parsed is not None:
                with self._lock:
                    self.rtp_packets.append(parsed)

    def methods(self):
        with self._lock:
            return [m.method for m in self.requests]

    def wait_for(self, predicate, timeout=10.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.05)
        return predicate()

    def audio_count(self):
        with self._lock:
            return len([p for p in self.rtp_packets if p[0] == 0])

    def send_dtmf(self, digit, ts, pt=101, duration=800):
        event = va._DTMF_EVENTS.index(digit)
        payload = bytes([event, 0x80 | 10,
                         duration >> 8, duration & 0xFF])
        self._send(self.rtp, self.client_rtp,
                   va.rtp_pack(pt, 1, ts, 4242, payload))

    def dial(self, listener_port, call_id=None, ack=True):
        self.ua_addr = ("127.0.0.1", listener_port)
        offer = va.build_sdp_offer("127.0.0.1", self.rtp_port)
        call_id = call_id or va._new_call_id("127.0.0.1")
        headers = [
            ("Via", "SIP/2.0/UDP 127.0.0.1:%d;branch=z9hG4bK%s"
                    % (self.sip_port, call_id[:8])),
            ("Max-Forwards", "70"),
            ("From", "<sip:caller@127.0.0.1>;tag=caller1"),
            ("To", "<sip:5551234@127.0.0.1>"),
            ("Call-ID", call_id),
            ("CSeq", "1 INVITE"),
            ("Contact", "<sip:caller@127.0.0.1:%d>" % self.sip_port),
            ("Content-Type", "application/sdp"),
        ]
        raw = va.build_sip_request(
            "INVITE", "sip:5551234@127.0.0.1", headers,
            offer.encode("utf-8"))
        self._send(self.sip, self.ua_addr, raw)
        return call_id

    def send_dialog_request(self, method, call_id, cseq=2):
        headers = [
            ("Via", "SIP/2.0/UDP 127.0.0.1:%d;branch=z9hG4bK%s%d"
                    % (self.sip_port, method.lower(), cseq)),
            ("Max-Forwards", "70"),
            ("From", "<sip:caller@127.0.0.1>;tag=caller1"),
            ("To", "<sip:5551234@127.0.0.1>;tag=callee1"),
            ("Call-ID", call_id),
            ("CSeq", "%d %s" % (cseq, method)),
            ("Contact", "<sip:caller@127.0.0.1:%d>" % self.sip_port),
        ]
        self.send_sip(va.build_sip_request(
            method, "sip:5551234@127.0.0.1", headers))

    def send_ack(self, call_id):
        self.send_dialog_request("ACK", call_id, cseq=1)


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
        agent = self.store.add_agent(
            "agent-%d" % time.time_ns(), greeting, flow["id"],
            transfer_to, "")
        return agent

    def trunk_json(self, peer):
        return json.dumps({"host": "127.0.0.1",
                           "port": peer.sip_port, "user": "alice"})

    def trunk(self, peer):
        return {"host": "127.0.0.1", "port": peer.sip_port,
                "user": "alice", "pass": "trunk-secret-sentinel"}


class TestParseFuzz(unittest.TestCase):
    def test_malformed_statuses_are_garbage(self):
        for raw in (b"SIP/2.0 200OK\r\nCall-ID: x\r\n\r\n",
                    b"SIP/2.0 99999 Weird\r\n\r\n",
                    b"SIP/2.0 99 Low\r\n\r\n",
                    b"SIP/2.0 700 High\r\n\r\n",
                    b"SIP/2.0 abc Nope\r\n\r\n"):
            self.assertIsNone(va.parse_sip(raw), raw)

    def test_malformed_request_lines_are_garbage(self):
        for raw in (b"INVITE sip:x SIP/2.0 trailing\r\n\r\n",
                    b"invite sip:x SIP/2.0\r\n\r\n",
                    b"INVITE  SIP/2.0\r\n\r\n",
                    b"HELLO WORLD\r\n\r\n",
                    b"\x00\xff" * 2000):
            self.assertIsNone(va.parse_sip(raw), raw[:40])

    def test_folded_header_and_content_length(self):
        msg = va.parse_sip(
            b"SIP/2.0 200 OK\r\nCall-ID: abc\r\n"
            b"X-Long: first\r\n second\r\n"
            b"Content-Length: 4\r\n\r\nbodyEXTRA")
        self.assertIsNotNone(msg)
        self.assertEqual(msg.header("x-long"), "first second")
        self.assertEqual(msg.body, b"body")

    def test_header_flood_is_garbage(self):
        lines = [b"SIP/2.0 200 OK"] + [
            b"X-H%d: v" % i for i in range(300)] + [b"", b""]
        self.assertIsNone(va.parse_sip(b"\r\n".join(lines)))

    def test_sdp_rejects_bad_ip_and_port(self):
        for body in (
                "v=0\r\nc=IN IP4 not-an-ip\r\n"
                "m=audio 5004 RTP/AVP 0 101\r\n",
                "v=0\r\nc=IN IP4 127.0.0.1\r\n"
                "m=audio 99999 RTP/AVP 0 101\r\n",
                "v=0\r\nc=IN IP4 127.0.0.1\r\n"
                "m=audio -1 RTP/AVP 0 101\r\n",
                "v=0\r\nc=IN IP4 127.0.0.1\r\n"
                "m=audio 0 RTP/AVP 0 101\r\n"):
            self.assertEqual(va.parse_sdp(body), {}, body)

    def test_sdp_dtmf_negotiation(self):
        answer = va.parse_sdp(
            "v=0\r\nc=IN IP4 127.0.0.1\r\n"
            "m=audio 5004 RTP/AVP 0 96\r\n"
            "a=rtpmap:96 telephone-event/8000\r\n")
        self.assertEqual(answer["dtmf_pt"], 96)
        answer = va.parse_sdp(
            "v=0\r\nc=IN IP4 127.0.0.1\r\n"
            "m=audio 5004 RTP/AVP 0\r\n"
            "a=rtpmap:96 telephone-event/8000\r\n")
        self.assertIsNone(answer["dtmf_pt"])


class TestTrunkHygiene(StoreCase):
    def test_injection_in_host_or_user_refused(self):
        for trunk in (
                {"host": "127.0.0.1\r\nX-Evil: 1", "user": "alice"},
                {"host": "127.0.0.1:5060", "user": "alice"},
                {"host": "exa mple.com", "user": "alice"},
                {"host": "127.0.0.1", "user": "a\r\nAuthorization: x"},
                {"host": "127.0.0.1", "user": 'a"b'},
                {"host": "127.0.0.1", "user": "a@b"},
                {"host": "127.0.0.1", "user": "a b"}):
            parsed, err = va.parse_trunk(
                json.dumps(trunk), _prompt=lambda h, u: "pw")
            self.assertIsNone(parsed, trunk)
            self.assertTrue(err)

    def test_password_never_on_wire_or_in_store(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([{"kind": "hangup"}])
        out = va.voice_agent(
            action="call", agent_id=agent["id"], number="5551234",
            trunk=self.trunk_json(peer), timeout_s=30,
            _store=self.store, _renderer=_renderer,
            _sock_factory=_sock_factory)
        self.assertIn("Called 5551234", out)
        wire = b"".join(peer.raw)
        self.assertNotIn(b"trunk-secret-sentinel", wire)
        self.assertIn(b"Authorization: Digest", wire)
        self.assertNotIn("trunk-secret-sentinel", out)
        db_bytes = Path(self.tmp.name, "voice.sqlite3").read_bytes()
        self.assertNotIn(b"trunk-secret-sentinel", db_bytes)
        events = json.dumps(self.store.list_events(20))
        self.assertNotIn("trunk-secret-sentinel", events)


class TestDtmf(unittest.TestCase):
    def setUp(self):
        self.rtp = va.RTPSession()
        self.rtp.start()
        self.addCleanup(self.rtp.close)
        self.peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.peer.bind(("127.0.0.1", 0))
        self.peer.connect(("127.0.0.1", self.rtp.local_port))
        self.addCleanup(self.peer.close)

    def send(self, digit, ts, pt=101, duration=800):
        event = va._DTMF_EVENTS.index(digit)
        payload = bytes([event, 0x80 | 10,
                         duration >> 8, duration & 0xFF])
        self.peer.send(va.rtp_pack(pt, 1, ts, 99, payload))

    def test_repeat_press_same_duration_counts_twice(self):
        self.send("1", 1000)
        self.send("1", 5000)
        self.send("2", 9000)
        time.sleep(0.4)
        self.assertEqual(self.rtp.drain_dtmf(), "112")

    def test_retransmitted_end_packet_deduped(self):
        self.send("1", 1000)
        self.send("1", 1000)
        time.sleep(0.4)
        self.assertEqual(self.rtp.drain_dtmf(), "1")

    def test_negotiated_payload_type_accepted(self):
        self.rtp.accept_dtmf_pts = {101, 96}
        self.send("5", 1000, pt=96)
        time.sleep(0.4)
        self.assertEqual(self.rtp.drain_dtmf(), "5")

    def test_packets_from_other_ip_dropped(self):
        self.rtp.peer = ("127.0.0.2", 5004)
        self.send("5", 1000)
        time.sleep(0.4)
        self.assertEqual(self.rtp.drain_dtmf(), "")


class FakeRtp:
    def __init__(self, batches):
        self.batches = list(batches)
        self.sent = []

    def drain_dtmf(self):
        return self.batches.pop(0) if self.batches else ""

    def drain_audio(self):
        return b""

    def send_pcmu(self, pcmu, pace=True):
        self.sent.append(len(pcmu))
        return len(pcmu)


class FakeUa:
    def __init__(self, batches=()):
        self.rtp = FakeRtp(batches)
        self.byes = 0
        self.refers = 0

    def bye(self, dialog):
        self.byes += 1
        return True

    def refer(self, dialog, target):
        self.refers += 1
        return True, ""


class TestGatherAndDeadline(unittest.TestCase):
    def test_multi_digit_gather_collects_all(self):
        session = va.SIPSession(FakeUa(["1", "2", "3", "4"]), {})
        self.assertEqual(session.gather(5, 4, "dtmf"), ("1234", ""))

    def test_leftover_digits_kept_for_next_gather(self):
        session = va.SIPSession(FakeUa(["12345"]), {})
        self.assertEqual(session.gather(5, 2, "dtmf"), ("12", ""))
        self.assertEqual(session.gather(5, 3, "dtmf"), ("345", ""))

    def test_partial_digits_returned_on_timeout(self):
        session = va.SIPSession(FakeUa(["7"]), {})
        started = time.monotonic()
        self.assertEqual(session.gather(0.6, 4, "dtmf"), ("7", ""))
        self.assertGreaterEqual(time.monotonic() - started, 0.6)

    def test_gather_returns_promptly_on_remote_hangup(self):
        session = va.SIPSession(FakeUa(), {})
        session.remote_ended = True
        started = time.monotonic()
        self.assertEqual(session.gather(30, 4, "dtmf"), ("", ""))
        self.assertLess(time.monotonic() - started, 2)

    def test_say_truncates_at_deadline(self):
        ua = FakeUa()
        session = va.SIPSession(
            ua, {}, _renderer=lambda text: (8000, b"\x00\x00" * 480000))
        session.deadline = time.monotonic() + 1
        self.assertFalse(session.say("long"))
        self.assertLessEqual(ua.rtp.sent[0], 8000)

    def test_say_and_transfer_refuse_past_deadline(self):
        ua = FakeUa()
        session = va.SIPSession(ua, {}, transfer_to="5559999",
                                _renderer=_renderer)
        session.deadline = time.monotonic() - 1
        self.assertFalse(session.say("late"))
        self.assertIn("refused", session.transfer())
        self.assertEqual(ua.refers, 0)

    def test_hangup_idempotent_and_no_bye_after_remote(self):
        ua = FakeUa()
        session = va.SIPSession(ua, {})
        session.hangup()
        session.hangup()
        self.assertEqual(ua.byes, 1)
        ua2 = FakeUa()
        session2 = va.SIPSession(ua2, {})
        session2.remote_ended = True
        session2.hangup()
        self.assertEqual(ua2.byes, 0)


class TestInviteLifecycle(StoreCase):
    def make_ua(self, peer):
        ua = va.SIPUA(sock_factory=_sock_factory)
        self.addCleanup(ua.close)
        ok, reason = ua.register(self.trunk(peer))
        self.assertTrue(ok, reason)
        return ua

    def test_refusal_is_acked(self):
        peer = ScriptPeer()
        peer.invite_status = 486
        peer.start()
        self.addCleanup(peer.close)
        ua = self.make_ua(peer)
        offer = va.build_sdp_offer("127.0.0.1", ua.rtp.local_port)
        dialog, reason = ua.invite("5551234", self.trunk(peer), offer)
        self.assertIsNone(dialog)
        self.assertIn("486", reason)
        self.assertTrue(peer.wait_for(
            lambda: peer.methods().count("ACK") >= 2))

    def test_challenge_is_acked_before_retry(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        ua = self.make_ua(peer)
        offer = va.build_sdp_offer("127.0.0.1", ua.rtp.local_port)
        dialog, reason = ua.invite("5551234", self.trunk(peer), offer)
        self.assertIsNotNone(dialog, reason)
        methods = peer.methods()
        invite_at = [i for i, m in enumerate(methods)
                     if m == "INVITE"]
        ack_at = [i for i, m in enumerate(methods) if m == "ACK"]
        self.assertEqual(len(invite_at), 2)
        self.assertTrue(any(invite_at[0] < a < invite_at[1]
                            for a in ack_at), methods)

    def test_timeout_sends_cancel(self):
        def handle(peer, msg, addr):
            if msg.method == "REGISTER":
                peer._send(peer.sip, addr, va.build_sip_response(
                    200, "OK", msg, []))
            elif msg.method == "INVITE":
                peer._send(peer.sip, addr, va.build_sip_response(
                    180, "Ringing", msg, []))
        peer = ScriptPeer(on_request=handle)
        peer.require_auth = False
        peer.start()
        self.addCleanup(peer.close)
        ua = self.make_ua(peer)
        offer = va.build_sdp_offer("127.0.0.1", ua.rtp.local_port)
        dialog, reason = ua.invite("5551234", self.trunk(peer),
                                   offer, timeout_s=2)
        self.assertIsNone(dialog)
        self.assertIn("timeout", reason)
        self.assertTrue(peer.wait_for(
            lambda: "CANCEL" in peer.methods()))

    def test_provisional_extends_wait(self):
        peer = ScriptPeer(on_request=lambda p, m, a: None)
        peer.start()
        self.addCleanup(peer.close)
        ua = va.SIPUA(sock_factory=_sock_factory)
        self.addCleanup(ua.close)
        raw = va.build_sip_request("OPTIONS", "sip:x@127.0.0.1", [
            ("Via", "SIP/2.0/UDP 127.0.0.1:%d;branch=z9hG4bKx"
                    % ua.local_port),
            ("From", "<sip:a@127.0.0.1>;tag=t1"),
            ("To", "<sip:x@127.0.0.1>"),
            ("Call-ID", "extend-test"),
            ("CSeq", "1 OPTIONS"),
        ])
        request = va.parse_sip(raw)

        def responder():
            time.sleep(0.3)
            peer.ua_addr = ("127.0.0.1", ua.local_port)
            peer.send_sip(va.build_sip_response(
                180, "Ringing", request, []))
            time.sleep(1.5)
            peer.send_sip(va.build_sip_response(
                200, "OK", request, []))
        threading.Thread(target=responder, daemon=True).start()
        resp, _addr = ua._send_and_wait(
            raw, ("127.0.0.1", peer.sip_port), timeout_s=1,
            provisional_extend_s=5, cap_s=10)
        self.assertIsNotNone(resp)
        self.assertEqual(resp.status, 200)

    def test_unusable_sdp_answer_is_byed(self):
        peer = ScriptPeer()
        peer.answer_sdp = ("v=0\r\nc=IN IP4 127.0.0.1\r\n"
                           "m=audio 99999 RTP/AVP 0 101\r\n")
        peer.start()
        self.addCleanup(peer.close)
        ua = self.make_ua(peer)
        offer = va.build_sdp_offer("127.0.0.1", ua.rtp.local_port)
        dialog, reason = ua.invite("5551234", self.trunk(peer), offer)
        self.assertIsNone(dialog)
        self.assertIn("SDP", reason)
        self.assertTrue(peer.wait_for(
            lambda: "BYE" in peer.methods()))

    def test_negotiated_dtmf_pt_used(self):
        peer = ScriptPeer()
        peer.answer_sdp = (
            "v=0\r\nc=IN IP4 127.0.0.1\r\n"
            "m=audio %d RTP/AVP 0 96\r\n"
            "a=rtpmap:0 PCMU/8000\r\n"
            "a=rtpmap:96 telephone-event/8000\r\n" % peer.rtp_port)
        peer.start()
        self.addCleanup(peer.close)
        ua = self.make_ua(peer)
        offer = va.build_sdp_offer("127.0.0.1", ua.rtp.local_port)
        dialog, reason = ua.invite("5551234", self.trunk(peer), offer)
        self.assertIsNotNone(dialog, reason)
        self.assertEqual(ua.rtp.dtmf_pt, 96)
        self.assertIn(96, ua.rtp.accept_dtmf_pts)


class TestInboundLifecycle(StoreCase):
    def start(self, peer, agent, renderer=_renderer):
        ok, reason = va.start_listener(
            self.trunk(peer), agent["id"], self.store,
            _sock_factory=_sock_factory, _renderer=renderer)
        self.assertTrue(ok, reason)
        self.addCleanup(va.stop_listener)
        return va._LISTENER["ua"].local_port

    def test_second_invite_486_and_retransmit_not_rerun(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([
            {"kind": "gather", "timeout_s": 30, "max_digits": 1},
            {"kind": "hangup"}])
        port = self.start(peer, agent)
        call_id = peer.dial(port)
        self.assertTrue(peer.wait_for(lambda: peer.audio_count() >= 5))
        peer.send_ack(call_id)
        second = peer.dial(port)
        self.assertTrue(peer.wait_for(lambda: any(
            m.status == 486 and m.header("call-id") == second
            for m in peer.responses)))
        peer.dial(port, call_id=call_id)
        self.assertTrue(peer.wait_for(lambda: len([
            m for m in peer.responses
            if m.status == 200
            and m.header("call-id") == call_id]) >= 2))
        peer.send_dtmf("1", 1000)
        self.assertTrue(peer.wait_for(
            lambda: self.store.counts()["calls"] >= 2))
        time.sleep(0.5)
        self.assertEqual(self.store.counts()["calls"], 2)
        outcomes = sorted(c["outcome"]
                          for c in self.store.list_calls(10))
        self.assertEqual(outcomes, ["answered", "busy"])

    def test_remote_bye_ends_inbound_call(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([
            {"kind": "gather", "timeout_s": 30, "max_digits": 1},
            {"kind": "hangup"}])
        port = self.start(peer, agent)
        call_id = peer.dial(port)
        self.assertTrue(peer.wait_for(lambda: peer.audio_count() >= 5))
        peer.send_ack(call_id)
        peer.send_dialog_request("BYE", call_id)
        self.assertTrue(peer.wait_for(
            lambda: self.store.counts()["calls"] >= 1, timeout=5))
        call = self.store.list_calls(1)[0]
        self.assertEqual(call["outcome"], "remote-hangup")
        self.assertEqual(call["disclosure"], "interrupted")
        self.assertNotIn("BYE", peer.methods())

    def test_cancel_before_ack_records_cancelled(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([{"kind": "hangup"}])
        port = self.start(peer, agent)
        call_id = peer.dial(port)
        self.assertTrue(peer.wait_for(lambda: any(
            m.status == 200 for m in peer.responses)))
        peer.send_dialog_request("CANCEL", call_id, cseq=1)
        self.assertTrue(peer.wait_for(
            lambda: self.store.counts()["calls"] >= 1, timeout=5))
        call = self.store.list_calls(1)[0]
        self.assertEqual(call["outcome"], "cancelled")
        self.assertEqual(call["disclosure"], "not-spoken")

    def test_inbound_deadline_is_max_call_seconds(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([
            {"kind": "gather", "timeout_s": 30, "max_digits": 1},
            {"kind": "hangup"}])
        port = self.start(peer, agent)
        call_id = peer.dial(port)
        self.assertTrue(peer.wait_for(lambda: peer.audio_count() >= 5))
        peer.send_ack(call_id)
        session = va._LISTENER["ua"]._active_session
        self.assertIsNotNone(session)
        remaining = session.deadline - time.monotonic()
        self.assertGreater(remaining, va._MAX_CALL_SECONDS - 30)
        self.assertLessEqual(remaining, va._MAX_CALL_SECONDS)
        peer.send_dtmf("1", 1000)
        self.assertTrue(peer.wait_for(
            lambda: self.store.counts()["calls"] >= 1))


class TestOutboundLifecycle(StoreCase):
    def test_remote_bye_ends_outbound_call(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([
            {"kind": "gather", "timeout_s": 30, "max_digits": 1},
            {"kind": "hangup"}])
        result = {}
        thread = threading.Thread(target=lambda: result.update(
            out=va.voice_agent(
                action="call", agent_id=agent["id"],
                number="5551234", trunk=self.trunk_json(peer),
                timeout_s=60, _store=self.store,
                _renderer=_renderer, _sock_factory=_sock_factory)),
            daemon=True)
        thread.start()
        self.assertTrue(peer.wait_for(
            lambda: "INVITE" in peer.methods()
            and peer.audio_count() >= 5))
        invite = [m for m in peer.requests
                  if m.method == "INVITE"][-1]
        peer.send_dialog_request(
            "BYE", invite.header("call-id"), cseq=9)
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertIn("hung up", result["out"])
        call = self.store.list_calls(1)[0]
        self.assertEqual(call["outcome"], "remote-hangup")
        self.assertEqual(peer.methods().count("BYE"), 0)

    def test_disclosure_failure_recorded_failed(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([{"kind": "hangup"}])
        out = va.voice_agent(
            action="call", agent_id=agent["id"], number="5551234",
            trunk=self.trunk_json(peer), timeout_s=30,
            _store=self.store, _renderer=_failing_renderer,
            _sock_factory=_sock_factory)
        self.assertIn("Called 5551234", out)
        call = self.store.list_calls(1)[0]
        self.assertEqual(call["disclosure"], "failed")

    def test_transfer_refer_answered_while_monitor_active(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([{"kind": "transfer"}],
                               transfer_to="5559999")
        out = va.voice_agent(
            action="call", agent_id=agent["id"], number="5551234",
            trunk=self.trunk_json(peer), timeout_s=30,
            _store=self.store, _renderer=_renderer,
            _sock_factory=_sock_factory)
        self.assertIn("transfer accepted by the trunk for 5559999", out)
        self.assertIn("REFER", peer.methods())

    def test_no_recording_stored(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([{"kind": "hangup"}])
        va.voice_agent(
            action="call", agent_id=agent["id"], number="5551234",
            trunk=self.trunk_json(peer), timeout_s=30,
            _store=self.store, _renderer=_renderer,
            _sock_factory=_sock_factory)
        columns = [row[1] for row in self.store.conn.execute(
            "PRAGMA table_info(calls)")]
        self.assertFalse(any("audio" in c or "record" in c
                             for c in columns), columns)
        files = sorted(p.name for p in Path(self.tmp.name).iterdir())
        self.assertEqual(files, ["voice.sqlite3"])


if __name__ == "__main__":
    unittest.main()
