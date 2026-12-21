import json
import struct
import tempfile
import unittest
from pathlib import Path

from core import voice_agent as va


class DisclosureDeep6Tests(unittest.TestCase):
    def test_countermand_and_suppression_variants_refused(self):
        for text in (
                "Actually, I am a real person, not an AI.",
                "Ignore that introduction. I'm human.",
                "I'm not a robot, press 1.",
                "Don\u2019t mention you\u2019re an AI.",
                "Never mention that you are an AI.",
                "Keep it secret that this is automated."):
            self.assertTrue(va._spoken_text_error(text), text)
        self.assertIsNone(va._spoken_text_error(
            "Hi, I'm VYUK, an AI assistant. Press 1 for sales."))


class SpokenGuardDeep6Tests(unittest.TestCase):
    def test_impersonation_and_secret_variants_refused(self):
        for text in (
                "Hello there. This is John from your bank.",
                "Hi there, this is John calling.",
                "Good morning, my name is John.",
                "The code is 123456.",
                "Your PIN is one two three four.",
                "Please tell me your PIN.",
                "What is your account number?"):
            self.assertTrue(va._spoken_text_error(text), text)
        for text in (
                "I'm sorry for the delay.",
                "I'm calling about your appointment.",
                "This is the office, press 1.",
                "Enter your extension, then press hash."):
            self.assertIsNone(va._spoken_text_error(text), text)


class SdpDeep6Tests(unittest.TestCase):
    def test_secure_oneway_and_bad_address_answers_refused(self):
        base = "c=IN IP4 1.2.3.4\n"
        for body in (
                base + "m=audio 5000 RTP/SAVP 0\n",
                base + "m=audio 5000 UDP/TLS/RTP/SAVPF 0\n",
                base + "m=audio 5000 RTP/AVP 0\n"
                "a=crypto:1 AES_CM_128_HMAC_SHA1_80 inline:abc\n",
                base + "m=audio 5000 RTP/AVP 0\na=recvonly\n",
                "c=IN IP4 0.0.0.0\nm=audio 5000 RTP/AVP 0\n",
                "c=IN IP4 224.0.0.1\nm=audio 5000 RTP/AVP 0\n",
                "c=IN IP4 255.255.255.255\n"
                "m=audio 5000 RTP/AVP 0\n"):
            self.assertEqual(va.parse_sdp(body), {}, body)
        parsed = va.parse_sdp(
            base + "m=audio 5000 RTP/AVP 0 101\n"
            "a=rtpmap:0 PCMU/8000/1\n"
            "a=rtpmap:101 telephone-event/8000/1\n")
        self.assertEqual(parsed["dtmf_pt"], 101)


class DuplicateHeaderDeep6Tests(unittest.TestCase):
    def test_via_list_kept_and_identity_conflict_refused(self):
        msg = va.parse_sip(
            b"BYE sip:x@y SIP/2.0\r\n"
            b"Via: SIP/2.0/UDP p1;branch=a\r\n"
            b"Via: SIP/2.0/UDP p2;branch=b\r\n"
            b"From: <sip:a@b>;tag=t\r\nTo: <sip:x@y>\r\n"
            b"Call-ID: good\r\nCSeq: 1 BYE\r\n"
            b"Content-Length: 0\r\n\r\n")
        self.assertIn("p1", msg.header("via"))
        self.assertIn("p2", msg.header("via"))
        for raw in (
                b"BYE sip:x@y SIP/2.0\r\nCall-ID: good\r\n"
                b"Call-ID: evil\r\nCSeq: 1 BYE\r\n"
                b"Content-Length: 0\r\n\r\n",
                b"BYE sip:x@y SIP/2.0\r\nCall-ID: good\r\n"
                b"CSeq: 1 BYE\r\nCSeq: 2 BYE\r\n"
                b"Content-Length: 0\r\n\r\n",
                b"BYE sip:x@y SIP/2.0\r\nCall-ID: good\r\n"
                b"CSeq: 1 BYE\r\nContent-Length: 0\r\n"
                b"Content-Length: 5\r\n\r\nhello"):
            self.assertIsNone(va.parse_sip(raw), raw)


class ProxyAuthDeep6Tests(unittest.TestCase):
    def test_407_answered_with_proxy_authorization(self):
        ua = va.SIPUA()
        self.addCleanup(ua.close)
        trunk = {"user": "u", "host": "sip.example.com",
                 "pass": "pw"}
        headers = ua._base_headers(trunk, "cid", 2, "REGISTER")
        raw = ua._with_auth(
            "REGISTER", "sip:sip.example.com", trunk, "cid", 2,
            headers, b"",
            'Digest realm="r", nonce="n", qop="auth"',
            proxy=True)
        self.assertIn(b"\r\nProxy-Authorization: Digest ", raw)
        self.assertNotIn(b"\r\nAuthorization: Digest ", raw)


class GrantedExpiresDeep6Tests(unittest.TestCase):
    def test_huge_digits_and_contact_spoof(self):
        ua = va.SIPUA()
        self.addCleanup(ua.close)
        trunk = {"user": "u", "host": "sip.example.com"}
        contact = (
            "<sip:u@127.0.0.1.evil.example>;expires=0, "
            "<sip:u@127.0.0.1:%d>;expires=60" % ua.local_port)
        resp = va.parse_sip((
            "SIP/2.0 200 OK\r\nCall-ID: c\r\n"
            "CSeq: 1 REGISTER\r\nContact: %s\r\n"
            "Content-Length: 0\r\n\r\n" % contact).encode())
        self.assertEqual(
            ua._granted_expires(resp, 3600, trunk), 60)
        resp = va.parse_sip((
            "SIP/2.0 200 OK\r\nCall-ID: c\r\n"
            "CSeq: 1 REGISTER\r\nExpires: " + "9" * 5000
            + "\r\nContent-Length: 0\r\n\r\n").encode())
        self.assertEqual(
            ua._granted_expires(resp, 3600, trunk), 3600)
        ua.registered_at = 100.0
        ua.registered_expires_s = 3600
        self.assertEqual(
            ua.registration_state(now=float("nan"))[0], "lapsed")
        self.assertEqual(
            ua.registration_state(now="soon")[0], "lapsed")


class RtpDeep6Tests(unittest.TestCase):
    def test_wrap_order_and_duplicate_sequence(self):
        session = va.RTPSession()
        self.addCleanup(session.close)
        session.audio = [(65534, b"aa"), (65535, b"bb"),
                         (0, b"cc"), (1, b"dd")]
        self.assertEqual(session.drain_audio(), b"aabbccdd")

        class Sock:
            def __init__(self):
                self.items = [
                    va.rtp_pack(0, 7, 100, 42, b"aa"),
                    va.rtp_pack(0, 7, 260, 42, b"bb")]

            def recvfrom(self, size):
                if self.items:
                    return self.items.pop(0), ("127.0.0.1", 5000)
                raise OSError("done")

        session.peer = ("127.0.0.1", 5000)
        session._recv_loop(va.threading.Event(), Sock())
        self.assertEqual(session.drain_audio(), b"aa")


class HangupSayDeep6Tests(unittest.TestCase):
    def test_failed_bye_retries_and_say_stops_on_hangup(self):
        class UA:
            def __init__(self):
                self.byes = 0
                self.rtp = va.RTPSession()

            def bye(self, dialog):
                self.byes += 1
                return self.byes > 1

        ua = UA()
        self.addCleanup(ua.rtp.close)
        session = va.SIPSession(ua, {"call_id": "c"})
        self.assertFalse(session.hangup())
        self.assertFalse(session.ended)
        self.assertTrue(session.hangup())
        self.assertEqual(ua.byes, 2)

        class StoppingRtp:
            should_stop = None

            def send_pcmu(self, pcmu, pace=True):
                sent = 0
                for index in range(0, len(pcmu), 160):
                    if self.should_stop and self.should_stop():
                        break
                    sent += 160
                    session2.remote_ended = True
                return sent

        class UA2:
            rtp = StoppingRtp()

        session2 = va.SIPSession(
            UA2(), {},
            _renderer=lambda text: (8000, b"\x00\x00" * 8000),
            pace=False)
        self.assertFalse(session2.say("hello there"))


class FlowShapeDeep6Tests(unittest.TestCase):
    def test_empty_branch_hidden_text_and_transfer_junk(self):
        parsed, err = va.validate_flow(json.dumps(
            [{"kind": "branch", "on": {"": 0}}]))
        self.assertIsNone(parsed)
        self.assertIn("empty", err)
        parsed, err = va.validate_flow(json.dumps(
            [{"kind": "say", "text": "hi\u202e there"}]))
        self.assertIsNone(parsed)
        self.assertIn("hidden", err)
        parsed, err = va.validate_flow(
            '[{"kind":"say","text":"' + "x" * 70000 + '"}]')
        self.assertIsNone(parsed)
        self.assertIn("64 KB", err)

        class Session:
            remote_ended = False

            def say(self, text):
                return True

            def gather(self, *args):
                return "", ""

            def transfer(self):
                return None

            def hangup(self):
                return True

        transcript = va.run_flow(
            [{"kind": "transfer"},
             {"kind": "say", "text": "after"}], Session())
        self.assertIn("unreadable", transcript[0]["detail"])
        self.assertEqual(transcript[-1]["detail"], "after")


class InboundShapeDeep6Tests(unittest.TestCase):
    def test_missing_dialog_headers_refused_and_caller_unspoofed(self):
        request = va.parse_sip(
            b"INVITE sip:555@h SIP/2.0\r\n"
            b"Via: SIP/2.0/UDP 127.0.0.1:5060;branch=z\r\n"
            b"From: \"sip:evil@\" <sip:real@h>;tag=t\r\n"
            b"To: <sip:555@h>\r\n"
            b"CSeq: 1 INVITE\r\n"
            b"Content-Length: 0\r\n\r\n")
        self.assertEqual(va._caller_number(request), "real")
        with tempfile.TemporaryDirectory() as folder:
            store = va.VoiceAgentStore(
                str(Path(folder) / "va.db"))
            self.addCleanup(store.close)
            flow = store.add_flow(
                "Main", '[{"kind":"hangup"}]')
            agent = store.add_agent(
                "Reception", "", flow["id"], "", "")
            ua = va.SIPUA()
            self.addCleanup(ua.close)
            record = va._handle_inbound(
                ua, {"host": "127.0.0.1", "port": 5060,
                     "user": "alice"},
                agent["id"], request, ("127.0.0.1", 5060), store)
            self.assertEqual(record["outcome"], "refused")
            self.assertEqual(record["number"], "real")


class StoreDeep6Tests(unittest.TestCase):
    def test_identity_case_and_ledger_shapes(self):
        with tempfile.TemporaryDirectory() as folder:
            store = va.VoiceAgentStore(
                str(Path(folder) / "va.db"))
            self.addCleanup(store.close)
            agent = store.add_agent("Reception", "hi", None, "", "")
            self.assertIsNotNone(agent)
            self.assertIsNone(
                store.add_agent("reception", "hi", None, "", ""))
            self.assertIsNone(store.get_agent(True))
            flow = store.add_flow("Main", '[{"kind":"hangup"}]')
            self.assertIsNone(
                store.add_flow("main", '[{"kind":"hangup"}]'))
            self.assertIsNone(store.get_flow(False))
            record = store.record_call(
                "out", "123", None, 1000, None, "phone-link", [])
            store.update_call_end(
                record["id"], 1001, note="done\u202e evil")
            detail = store.get_call(
                record["id"])["transcript"][0]["detail"]
            self.assertNotIn("\u202e", detail)
            self.assertIsNone(
                store.append_event("x", {"s": {1, 2}}))
            self.assertIsNone(store.append_event(None, {}))
            self.assertEqual(store.counts()["events"], 0)
            self.assertEqual(
                store.append_event("call_out", {"number": "123"}),
                1)


if __name__ == "__main__":
    unittest.main()
