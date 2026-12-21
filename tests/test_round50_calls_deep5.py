import json
import struct
import tempfile
import unittest
from pathlib import Path

from core import voice_agent as va


class ParseBoundsDeep5Tests(unittest.TestCase):
    def test_huge_digit_fields_do_not_crash(self):
        self.assertIsNone(va.parse_sip(
            ("SIP/2.0 200 OK\r\nContent-Length: " + "9" * 5000
             + "\r\n\r\n").encode()))
        self.assertEqual(va.parse_sdp(
            "c=IN IP4 1.2.3.4\nm=audio " + "9" * 5000
            + " RTP/AVP 0\n"), {})
        answer = va.parse_sdp(
            "c=IN IP4 1.2.3.4\nm=audio 5000 RTP/AVP 0 "
            + "9" * 5000 + "\n")
        self.assertEqual(answer["payloads"], [0])


class HeaderInjectionDeep5Tests(unittest.TestCase):
    def test_build_strips_control_characters(self):
        raw = va.build_sip_request(
            "BYE", "sip:x@y", [("From", "a\r\nEvil: 1")])
        self.assertNotIn(b"\r\nEvil:", raw)
        with self.assertRaises(ValueError):
            va.build_sip_request("BYE\r\nEvil: 1", "sip:x@y", [])
        request = va.parse_sip(
            b"INVITE sip:x@y SIP/2.0\r\nFrom: <sip:a@b>\r\n"
            b"To: <sip:x@y>\r\nCall-ID: c\r\nCSeq: 1 INVITE\r\n"
            b"Content-Length: 0\r\n\r\n")
        raw = va.build_sip_response(
            200, "OK\r\nEvil: 1", request, [])
        self.assertNotIn(b"\r\nEvil:", raw)

    def test_digest_refuses_quote_and_control_parts(self):
        self.assertEqual(va.digest_authorization(
            'u"', "p", "INVITE", "sip:x",
            {"realm": "r", "nonce": "n"}), "")
        self.assertEqual(va.digest_authorization(
            "u", "p", "INVITE", "sip:x",
            {"realm": 'r"\r\nEvil: 1', "nonce": "n"}), "")
        self.assertTrue(va.digest_authorization(
            "u", "p", "INVITE", "sip:x",
            {"realm": "r", "nonce": "n"}))


class FlowShapeDeep5Tests(unittest.TestCase):
    def test_unknown_step_fields_refused(self):
        for steps in (
                [{"kind": "transfer", "target": "+1999"}],
                [{"kind": "say", "text": "hi", "password": "x"}],
                [{"kind": "hangup", "force": True}]):
            parsed, err = va.validate_flow(json.dumps(steps))
            self.assertIsNone(parsed, steps)
            self.assertIn("unknown field", err)

    def test_branch_hidden_and_folded_duplicate_keys(self):
        for on in ({"yes\u202e": 0}, {"Yes": 0, "yes.": 0}):
            parsed, err = va.validate_flow(json.dumps(
                [{"kind": "branch", "on": on}]))
            self.assertIsNone(parsed, on)
            self.assertTrue(err)

    def test_run_flow_junk_gather_and_transfer_spoof(self):
        class Session:
            remote_ended = False

            def say(self, text):
                return True

            def gather(self, *args):
                return "12"

            def transfer(self):
                return "transferred-ish failure"

            def hangup(self):
                return True

        transcript = va.run_flow(
            [{"kind": "gather"}, {"kind": "transfer"},
             {"kind": "say", "text": "after"}], Session())
        self.assertEqual(transcript[0]["detail"], "")
        self.assertEqual(transcript[-1]["detail"], "after")


class DisclosureDeep5Tests(unittest.TestCase):
    def test_remote_ended_disclosure_failure_runs_no_flow(self):
        source = Path(va.__file__).read_text(encoding="utf-8")
        self.assertNotIn(
            "not disclosure_spoken and not session.remote_ended",
            source)
        self.assertEqual(
            source.count("if not disclosure_spoken:"), 2)


class TrunkDeep5Tests(unittest.TestCase):
    def test_unknown_trunk_fields_refused_not_ignored(self):
        for payload in (
                {"host": "sip.example.com", "user": "u",
                 "transport": "tls"},
                {"host": "sip.example.com", "user": "u",
                 "from": "+1999"}):
            parsed, err = va.parse_trunk(
                json.dumps(payload),
                _prompt=lambda host, user: "pw")
            self.assertIsNone(parsed, payload)
            self.assertIn("not honoured", err)


class RtpDeep5Tests(unittest.TestCase):
    def _session(self):
        session = va.RTPSession()
        self.addCleanup(session.close)
        session.peer = ("127.0.0.1", 5000)
        return session

    def _feed(self, session, packets, addr=("127.0.0.1", 5000)):
        class Sock:
            def __init__(self):
                self.items = list(packets)

            def recvfrom(self, size):
                if self.items:
                    return self.items.pop(0), addr
                raise OSError('done')

        stop = va.threading.Event()
        original = session._stop
        session._recv_loop(stop, Sock())
        session._stop = original

    def test_junk_pt_does_not_lock_ssrc(self):
        session = self._session()
        junk = va.rtp_pack(96, 1, 0, 111, b"junk")
        dtmf = va.rtp_pack(
            va._RTP_PAYLOAD_DTMF, 2, 0, 222,
            struct.pack(">BBH", 1, 0x80, 800))
        self._feed(session, [junk, dtmf])
        self.assertEqual(session.drain_dtmf(), "1")

    def test_audio_drains_in_sequence_order(self):
        session = self._session()
        packets = [
            va.rtp_pack(0, 2, 320, 7, b"bb"),
            va.rtp_pack(0, 1, 160, 7, b"aa"),
            va.rtp_pack(0, 3, 480, 7, b"cc"),
        ]
        self._feed(session, packets)
        self.assertEqual(session.drain_audio(), b"aabbcc")


class ReferNotifyDeep5Tests(unittest.TestCase):
    def test_wrong_tag_or_event_notify_ignored(self):
        ua = va.SIPUA()
        self.addCleanup(ua.close)
        dialog = {"call_id": "c1", "remote_tag": "good"}
        for from_tag, event in (("evil", "refer"),
                                ("good", "presence")):
            msg = va.parse_sip((
                "NOTIFY sip:x@y SIP/2.0\r\n"
                "From: <sip:a@b>;tag=%s\r\n"
                "To: <sip:x@y>;tag=local\r\n"
                "Call-ID: c1\r\nCSeq: 9 NOTIFY\r\n"
                "Event: %s\r\nContent-Length: 13\r\n\r\n"
                "SIP/2.0 200 OK" % (from_tag, event)).encode())
            ua.pending_requests = [(msg, ("127.0.0.1", 5060))]
            self.assertIsNone(
                ua._wait_refer_notify(dialog, timeout_s=0.1))


class RecordDeep5Tests(unittest.TestCase):
    def test_detail_hidden_chars_cleaned_and_truncation_named(self):
        with tempfile.TemporaryDirectory() as folder:
            store = va.VoiceAgentStore(str(Path(folder) / "va.db"))
            self.addCleanup(store.close)
            transcript = [
                {"step": i, "kind": "say",
                 "detail": "hi\u202e there"} for i in range(205)]
            record = store.record_call(
                "out", "5551234", None, 1000.0, 1001.0,
                "completed", transcript, disclosure="spoken")
            call = store.get_call(record["id"])
            self.assertNotIn("\u202e", call["transcript"][0]["detail"])
            self.assertIn("truncated at 200",
                          call["transcript"][-1]["detail"])


if __name__ == "__main__":
    unittest.main()
