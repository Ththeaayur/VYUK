import hashlib
import importlib.util
import json
import os
import socket
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".pkgroot"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from core import voice_agent as va

_spec = importlib.util.spec_from_file_location(
    "round13_sip36", os.path.join(os.path.dirname(__file__),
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


class TestDisclosureAbort(StoreCase):
    def test_outbound_disclosure_failure_skips_greeting_and_flow(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent(
            [{"kind": "say", "text": "Flow words."},
             {"kind": "hangup"}], greeting="Greeting words.")
        calls = []

        def renderer(text):
            calls.append(text)
            if len(calls) == 1:
                return None, "no voice"
            return _renderer(text)

        out = va.voice_agent(
            action="call", agent_id=agent["id"], number="5551234",
            trunk=self.trunk_json(peer), timeout_s=30,
            _store=self.store, _renderer=renderer,
            _sock_factory=_sock_factory)
        self.assertEqual(len(calls), 1)
        self.assertNotIn("Greeting words.", out)
        self.assertNotIn("Flow words.", out)
        self.assertIn("disclosure could not be spoken", out)
        call = self.store.list_calls(1)[0]
        self.assertEqual(call["outcome"], "disclosure-failed")
        self.assertEqual(call["disclosure"], "failed")
        self.assertEqual(peer.audio_count(), 0)

    def test_inbound_disclosure_failure_skips_flow(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent(
            [{"kind": "say", "text": "Flow words."},
             {"kind": "hangup"}])
        calls = []

        def renderer(text):
            calls.append(text)
            if len(calls) == 1:
                return None, "no voice"
            return _renderer(text)

        ok, reason = va.start_listener(
            self.trunk(peer), agent["id"], self.store,
            _sock_factory=_sock_factory, _renderer=renderer)
        self.assertTrue(ok, reason)
        self.addCleanup(va.stop_listener)
        peer.dial(va._LISTENER["ua"].local_port)
        self.assertTrue(peer.wait_for(
            lambda: self.store.counts()["calls"] >= 1, timeout=5))
        call = self.store.list_calls(1)[0]
        self.assertEqual(call["outcome"], "disclosure-failed")
        detail = self.store.get_call(call["id"])
        details = [e["detail"] for e in detail["transcript"]]
        self.assertFalse(any("Flow words." in d for d in details))
        self.assertEqual(len(calls), 1)


class TestSipParsingAndSdp(unittest.TestCase):
    def test_compact_headers_canonicalised(self):
        msg = va.parse_sip(
            b"INVITE sip:555@h SIP/2.0\r\n"
            b"v: SIP/2.0/UDP 127.0.0.1:5060;branch=z\r\n"
            b"f: <sip:caller@h>;tag=t1\r\n"
            b"t: <sip:555@h>\r\ni: abc@h\r\n"
            b"CSeq: 1 INVITE\r\nm: <sip:caller@127.0.0.1>\r\n"
            b"c: application/sdp\r\nl: 0\r\n\r\n")
        self.assertIsNotNone(msg)
        self.assertEqual(msg.header("call-id"), "abc@h")
        self.assertIn("caller@h", msg.header("from"))
        self.assertIn("caller@127.0.0.1", msg.header("contact"))
        response = va.build_sip_response(200, "OK", msg, [])
        self.assertIn(b"Call-Id: abc@h", response)

    def test_declared_body_longer_than_datagram_refused(self):
        self.assertIsNone(va.parse_sip(
            b"SIP/2.0 200 OK\r\nCall-ID: x\r\n"
            b"Content-Length: 100\r\n\r\nshort"))
        self.assertIsNone(va.parse_sip(
            b"SIP/2.0 200 OK\r\nCall-ID: x\r\n"
            b"Content-Length: nope\r\n\r\nbody"))

    def test_sdp_direction_codec_and_media_address(self):
        base = "v=0\r\nc=IN IP4 127.0.0.1\r\n"
        self.assertEqual(va.parse_sdp(
            base + "m=audio 5000 RTP/AVP 0\r\na=inactive\r\n"), {})
        self.assertEqual(va.parse_sdp(
            base + "m=audio 5000 RTP/AVP 0\r\na=sendonly\r\n"), {})
        self.assertEqual(va.parse_sdp(
            base + "m=audio 5000 RTP/AVP 0\r\n"
            "a=rtpmap:0 PCMA/8000\r\n"), {})
        parsed = va.parse_sdp(
            base + "m=audio 5000 RTP/AVP 0\r\n"
            "c=IN IP4 127.0.0.2\r\n"
            "m=video 6000 RTP/AVP 96\r\nc=IN IP4 127.0.0.3\r\n")
        self.assertEqual(parsed["ip"], "127.0.0.2")
        parsed = va.parse_sdp(
            base + "m=audio 0 RTP/AVP 0\r\n"
            "m=audio 5002 RTP/AVP 0 101\r\n"
            "a=rtpmap:101 telephone-event/8000\r\n")
        self.assertEqual(parsed["port"], 5002)
        self.assertEqual(parsed["dtmf_pt"], 101)


class TestDigestAndRegistration(StoreCase):
    def test_qop_choice_auth_int_and_sha256(self):
        auth = va.digest_authorization(
            "alice", "secret", "INVITE", "sip:555@h",
            {"realm": "test", "nonce": "abc",
             "qop": "auth-int,auth", "algorithm": "SHA-256"},
            cnonce="cn", body=b"sdp")
        self.assertIn("algorithm=SHA-256", auth)
        self.assertIn("qop=auth", auth)
        response = auth.split('response="')[1].split('"')[0]
        self.assertEqual(len(response), 64)
        auth = va.digest_authorization(
            "alice", "secret", "INVITE", "sip:555@h",
            {"realm": "test", "nonce": "abc", "qop": "auth-int"},
            cnonce="cn", body=b"sdp")
        self.assertIn("qop=auth-int", auth)
        self.assertEqual(va.digest_authorization(
            "alice", "secret", "INVITE", "sip:555@h",
            {"realm": "test", "nonce": "abc",
             "algorithm": "SHA-1"}), "")

    def test_stale_nonce_retried_once(self):
        state = {"register": 0}

        def handle(peer, msg, addr):
            if msg.method != "REGISTER":
                return
            state["register"] += 1
            if state["register"] == 1:
                peer._send(peer.sip, addr, va.build_sip_response(
                    401, "Unauthorized", msg,
                    [("WWW-Authenticate",
                      'Digest realm="test", nonce="one", '
                      'qop="auth", algorithm=MD5')]))
            elif state["register"] == 2:
                peer._send(peer.sip, addr, va.build_sip_response(
                    401, "Unauthorized", msg,
                    [("WWW-Authenticate",
                      'Digest realm="test", nonce="two", '
                      'qop="auth", algorithm=MD5, stale=true')]))
            else:
                peer._send(peer.sip, addr, va.build_sip_response(
                    200, "OK", msg, []))

        peer = ScriptPeer(on_request=handle)
        peer.start()
        self.addCleanup(peer.close)
        ua = va.SIPUA(sock_factory=_sock_factory)
        self.addCleanup(ua.close)
        ok, reason = ua.register(self.trunk(peer))
        self.assertTrue(ok, reason)
        self.assertEqual(state["register"], 3)

    def test_unsupported_algorithm_named(self):
        def handle(peer, msg, addr):
            peer._send(peer.sip, addr, va.build_sip_response(
                401, "Unauthorized", msg,
                [("WWW-Authenticate",
                  'Digest realm="test", nonce="abc", '
                  'algorithm=SHA-1')]))

        peer = ScriptPeer(on_request=handle)
        peer.start()
        self.addCleanup(peer.close)
        ua = va.SIPUA(sock_factory=_sock_factory)
        self.addCleanup(ua.close)
        ok, reason = ua.register(self.trunk(peer))
        self.assertFalse(ok)
        self.assertIn("unsupported Digest algorithm", reason)

    def test_granted_expiry_ours_capped_and_zero_refused(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        ua = va.SIPUA(sock_factory=_sock_factory)
        self.addCleanup(ua.close)

        class Resp:
            def __init__(self, contact):
                self.contact = contact

            def header(self, name):
                return self.contact if name == "contact" else ""

        trunk = self.trunk(peer)
        contact = ("<sip:other@127.0.0.1:9999>;expires=0, "
                   "<sip:alice@127.0.0.1:%d>;expires=\"999999\""
                   % ua.local_port)
        self.assertEqual(
            ua._granted_expires(Resp(contact), 3600, trunk), 3600)

        def handle(peer2, msg, addr):
            peer2._send(peer2.sip, addr, va.build_sip_response(
                200, "OK", msg,
                [("Contact",
                  "<sip:alice@127.0.0.1:%d>;expires=0"
                  % ua.local_port)]))

        peer.on_request = handle
        peer.require_auth = False
        ok, reason = ua.register(trunk)
        self.assertFalse(ok)
        self.assertIn("granted no registration time", reason)
        self.assertEqual(ua.registration_state()[0], "unregistered")


class FakeRtp:
    def __init__(self, digits="", audio=b""):
        self.digits = digits
        self.audio = audio

    def drain_dtmf(self):
        out, self.digits = self.digits, ""
        return out

    def drain_audio(self):
        out, self.audio = self.audio, b""
        return out

    def send_pcmu(self, pcmu, pace=True):
        return len(pcmu)


class FakeUa:
    def __init__(self, rtp=None):
        self.rtp = rtp or FakeRtp()

    def bye(self, dialog):
        pass


class TestGatherAndFlow(unittest.TestCase):
    def test_text_session_respects_mode(self):
        self.assertEqual(
            va.TextSession(["hello"]).gather(1, 5, "dtmf"), ("", ""))
        self.assertEqual(
            va.TextSession(["123"]).gather(1, 5, "speech"),
            ("", "123"))
        self.assertEqual(
            va.TextSession(["123"]).gather(1, 2, "dtmf"), ("12", ""))
        self.assertEqual(
            va.TextSession(["1"]).gather(1, 5, "banana"), ("", ""))

    def test_sip_gather_shapes_refuse_immediately(self):
        for args in [(0.3, 1, "banana"), ("x", 1, "dtmf"),
                     (float("inf"), 1, "dtmf"), (0.1, True, "dtmf"),
                     (0.1, 1.9, "dtmf"), (0.1, 0, "dtmf")]:
            session = va.SIPSession(FakeUa(), {})
            started = time.monotonic()
            self.assertEqual(session.gather(*args), ("", ""))
            self.assertLess(time.monotonic() - started, 0.2)
            self.assertTrue(session.notes)

    def test_flow_say_failure_cap_and_transfer_continue(self):
        class Session:
            remote_ended = False

            def say(self, text):
                return False

            def gather(self, *args):
                return "1", ""

            def transfer(self):
                return "transfer refused (no)"

            def hangup(self):
                pass

        transcript = va.run_flow(
            [{"kind": "transfer"},
             {"kind": "say", "text": "Still here."}], Session())
        self.assertEqual(transcript[1]["detail"],
                         "Still here. [not spoken]")
        transcript = va.run_flow(
            [{"kind": "branch", "on": {"default": 0}}], Session())
        self.assertEqual(len(transcript), 51)
        self.assertIn("50-step limit", transcript[-1]["detail"])


class TestRtpAndRenderer(unittest.TestCase):
    def test_rtp_csrc_extension_and_padding(self):
        payload = b"\xff" * 160
        pkt = bytes([0x91, 0, 0, 1]) + struct.pack(">II", 0, 99)
        pkt += struct.pack(">I", 1234)
        pkt += struct.pack(">HH", 0xBEDE, 1) + b"abcd" + payload
        self.assertEqual(va.rtp_unpack(pkt)[4], payload)
        padded = bytes([0xA0, 0, 0, 2]) + struct.pack(">II", 0, 99)
        padded += payload + b"\x00\x00\x00\x04"
        self.assertEqual(va.rtp_unpack(padded)[4], payload)
        self.assertIsNone(va.rtp_unpack(padded[:-1] + b"\xff"))

    def test_duplicate_audio_packet_counted_once(self):
        rtp = va.RTPSession()
        self.addCleanup(rtp.close)
        rtp.start()
        peer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(peer.close)
        peer.connect(("127.0.0.1", rtp.local_port))
        pkt = va.rtp_pack(0, 7, 1120, 4242, b"\xff" * 160)
        peer.send(pkt)
        peer.send(pkt)
        deadline = time.time() + 2
        while time.time() < deadline and not rtp.audio:
            time.sleep(0.02)
        time.sleep(0.2)
        self.assertEqual(len(rtp.drain_audio()), 160)

    def test_renderer_shapes_never_raise_or_claim_empty(self):
        def boom(text):
            raise RuntimeError("boom")

        for renderer in (boom, lambda text: "nope",
                         lambda text: (8000, "abc"),
                         lambda text: (True, b"\x00\x00"),
                         lambda text: (8000, b"")):
            rendered, reason = va.render_speech_to_ulaw(
                "hello", renderer)
            self.assertIsNone(rendered)
            self.assertTrue(reason)


class TestStoreShapes(StoreCase):
    def test_call_log_shapes_and_remove_truth(self):
        self.assertFalse(self.store.remove_agent(999))
        self.assertFalse(self.store.remove_flow(999))
        self.assertIsNone(self.store.record_call(
            "sideways", "123", None, 1, 2, "completed", []))
        self.assertIsNone(self.store.record_call(
            "out", "123", None, float("inf"), 2, "completed", []))
        self.assertIsNone(self.store.record_call(
            "out", "123", None, 1, 2, "completed", [],
            disclosure="spoken-ish"))
        row = self.store.record_call(
            "out", "123\n#forged", None, 10, 5, "completed now",
            [{"step": "x", "kind": "say now", "detail": "hi"},
             "junk", {"step": 2, "kind": "ended", "detail": None}],
            disclosure="spoken")
        self.assertEqual(row["number"], "123 #forged")
        self.assertEqual(row["ended"], 10)
        self.assertEqual(row["outcome"], "completed-now")
        detail = self.store.get_call(row["id"])
        self.assertEqual(len(detail["transcript"]), 2)
        self.assertEqual(detail["transcript"][0]["kind"], "say-now")
        self.assertIsNone(self.store.update_call_end(row["id"], "soon"))


class TestConcurrencyAndTransfer(StoreCase):
    def test_inbound_busy_while_outbound_lock_held(self):
        peer = ScriptPeer()
        peer.start()
        self.addCleanup(peer.close)
        agent = self.add_agent([{"kind": "hangup"}])
        ok, reason = va.start_listener(
            self.trunk(peer), agent["id"], self.store,
            _sock_factory=_sock_factory, _renderer=_renderer)
        self.assertTrue(ok, reason)
        self.addCleanup(va.stop_listener)
        self.assertTrue(va._OUTBOUND_CALL_LOCK.acquire(
            blocking=False))
        try:
            call_id = peer.dial(va._LISTENER["ua"].local_port)
            self.assertTrue(peer.wait_for(lambda: any(
                m.status == 486 and m.header("call-id") == call_id
                for m in peer.responses), timeout=5))
            self.assertTrue(peer.wait_for(
                lambda: self.store.counts()["calls"] >= 1, timeout=5))
        finally:
            va._OUTBOUND_CALL_LOCK.release()
        call = self.store.list_calls(1)[0]
        self.assertEqual(call["outcome"], "busy")
        self.assertEqual(call["disclosure"], "not-spoken")

    def test_inbound_handler_exception_recorded_and_lock_released(self):
        real_store = self.store

        class BadStore:
            def get_agent(self, agent_id):
                raise RuntimeError("store broke")

            def record_call(self, *args, **kwargs):
                return real_store.record_call(*args, **kwargs)

            def append_event(self, *args, **kwargs):
                return real_store.append_event(*args, **kwargs)

        request = va.parse_sip(
            b"INVITE sip:555@h SIP/2.0\r\n"
            b"Via: SIP/2.0/UDP 127.0.0.1:5060;branch=z\r\n"
            b"From: <sip:caller@h>;tag=t\r\nTo: <sip:555@h>\r\n"
            b"Call-ID: abc@h\r\nCSeq: 1 INVITE\r\n"
            b"Content-Length: 0\r\n\r\n")
        ua = va.SIPUA(sock_factory=_sock_factory)
        self.addCleanup(ua.close)
        self.assertTrue(va._OUTBOUND_CALL_LOCK.acquire(
            blocking=False))
        record = va._handle_inbound_guarded(
            ua, {"host": "127.0.0.1", "port": 5060, "user": "alice"},
            1, request, ("127.0.0.1", 5060), BadStore())
        self.assertFalse(va._OUTBOUND_CALL_LOCK.locked())
        self.assertEqual(record["outcome"], "failed")

    def _transfer_peer(self, notify_status):
        def handle(peer, msg, addr):
            if msg.method != "REFER":
                peer.default_handle(msg, addr)
                return
            peer._send(peer.sip, addr, va.build_sip_response(
                202, "Accepted", msg, []))
            if notify_status is None:
                return
            headers = [
                ("Via", "SIP/2.0/UDP 127.0.0.1:%d;branch=znotify"
                        % peer.sip_port),
                ("From", msg.header("to")),
                ("To", msg.header("from")),
                ("Call-ID", msg.header("call-id")),
                ("CSeq", "9 NOTIFY"),
                ("Event", "refer"),
                ("Subscription-State", "terminated;reason=noresource"),
                ("Content-Type", "message/sipfrag"),
            ]
            body = ("SIP/2.0 %d Final\r\n" % notify_status).encode()
            peer.send_sip(va.build_sip_request(
                "NOTIFY", "sip:alice@127.0.0.1", headers, body))

        peer = ScriptPeer(on_request=handle)
        peer.start()
        self.addCleanup(peer.close)
        return peer

    def test_transfer_notify_failure_continues_flow(self):
        peer = self._transfer_peer(603)
        agent = self.add_agent(
            [{"kind": "transfer"},
             {"kind": "say", "text": "Transfer did not work."},
             {"kind": "hangup"}], transfer_to="5559999")
        out = va.voice_agent(
            action="call", agent_id=agent["id"], number="5551234",
            trunk=self.trunk_json(peer), timeout_s=30,
            _store=self.store, _renderer=_renderer,
            _sock_factory=_sock_factory)
        self.assertIn("transfer failed after REFER was accepted", out)
        self.assertIn("Transfer did not work.", out)

    def test_transfer_notify_success_confirms(self):
        peer = self._transfer_peer(200)
        agent = self.add_agent(
            [{"kind": "transfer"}], transfer_to="5559999")
        out = va.voice_agent(
            action="call", agent_id=agent["id"], number="5551234",
            trunk=self.trunk_json(peer), timeout_s=30,
            _store=self.store, _renderer=_renderer,
            _sock_factory=_sock_factory)
        self.assertIn("transferred to 5559999", out)

    def test_duplicate_invite_200_reacked(self):
        ua = va.SIPUA(sock_factory=_sock_factory)
        self.addCleanup(ua.close)
        capture = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        capture.bind(("127.0.0.1", 0))
        capture.settimeout(2)
        self.addCleanup(capture.close)
        trunk = {"host": "127.0.0.1", "port": capture.getsockname()[1],
                 "user": "alice", "pass": "pw"}
        dialog = {
            "call_id": "abc@h", "local_tag": "local1",
            "remote_tag": "remote1", "uri": "sip:555@127.0.0.1",
            "peer": capture.getsockname(),
            "from": "<sip:alice@127.0.0.1>;tag=local1",
            "to": "<sip:555@127.0.0.1>;tag=remote1",
            "trunk": trunk,
        }
        ua._active_call_id = "abc@h"
        ua._active_dialog = dialog
        msg = va.parse_sip(
            b"SIP/2.0 200 OK\r\n"
            b"Via: SIP/2.0/UDP 127.0.0.1:5060;branch=z\r\n"
            b"From: <sip:alice@127.0.0.1>;tag=local1\r\n"
            b"To: <sip:555@127.0.0.1>;tag=remote1\r\n"
            b"Call-ID: abc@h\r\nCSeq: 3 INVITE\r\n"
            b"Content-Length: 0\r\n\r\n")
        self.assertEqual(
            ua._route_message(msg, capture.getsockname()),
            "ack-retransmit")
        data, _addr = capture.recvfrom(65535)
        self.assertTrue(data.startswith(b"ACK "))


if __name__ == "__main__":
    unittest.main()
