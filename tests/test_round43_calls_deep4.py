import json
import time
import unittest

from core import voice_agent as va


def trunk(payload):
    return va.parse_trunk(json.dumps(payload),
                          _prompt=lambda host, user: "pw")


class TrunkDeep4Tests(unittest.TestCase):
    def test_secret_aliases_and_nested_refused(self):
        for payload in (
                {"host": "sip.example.com", "user": "u", "pwd": "x"},
                {"host": "sip.example.com", "user": "u",
                 "api_key": "x"},
                {"host": "sip.example.com", "user": "u",
                 "token": "x"},
                {"host": "sip.example.com", "user": "u",
                 "auth": {"password": "x"}},
                {"host": "sip.example.com", "user": "u",
                 "extra": [{"secret": "x"}]}):
            parsed, err = trunk(payload)
            self.assertIsNone(parsed, payload)
            self.assertIn("do not put", err)

    def test_duplicate_keys_and_bounds(self):
        parsed, err = va.parse_trunk(
            '{"host":"evil.example.com",'
            '"host":"sip.example.com","user":"u"}',
            _prompt=lambda host, user: "pw")
        self.assertIsNone(parsed)
        for payload in (
                {"host": "a" * 300 + ".com", "user": "u"},
                {"host": "sip.example.com", "user": "u" * 100},
                {"host": "sip..example.com", "user": "u"},
                {"host": "999.999.999.999", "user": "u"},
                {"host": "sip_example.com", "user": "u"}):
            self.assertIsNone(trunk(payload)[0], payload)

    def test_prompt_shapes(self):
        for value in (123, b"pw", "   ", "x" * 600, "a\nb"):
            parsed, err = va.parse_trunk(
                '{"host":"sip.example.com","user":"u"}',
                _prompt=lambda host, user, v=value: v)
            self.assertIsNone(parsed, value)
            self.assertTrue(err)

    def test_number_parens_and_digits(self):
        self.assertEqual(va.clean_number("123)")[0], "")
        self.assertEqual(va.clean_number("1--2")[0], "")
        self.assertEqual(va.clean_number("(123) 456")[0], "123456")


class GatherDeep4Tests(unittest.TestCase):
    def test_sip_hash_terminates_immediately(self):
        class RTP:
            def __init__(self):
                self.digits = "12#34"

            def drain_dtmf(self):
                digits, self.digits = self.digits, ""
                return digits

            def drain_audio(self):
                return b""

        class UA:
            pass

        ua = UA()
        ua.rtp = RTP()
        session = va.SIPSession(ua, {})
        started = time.time()
        self.assertEqual(session.gather(5, 10, "dtmf"), ("12", ""))
        self.assertLess(time.time() - started, 1)
        self.assertEqual(session._pending_digits, "34")

    def test_text_gather_hash_remainder_and_lowercase(self):
        session = va.TextSession(["12#34"])
        self.assertEqual(session.gather(5, 10, "dtmf"), ("12", ""))
        self.assertEqual(session.gather(5, 10, "dtmf"), ("34", ""))
        session = va.TextSession(["12345"])
        self.assertEqual(session.gather(5, 2, "dtmf"), ("12", ""))
        self.assertEqual(session.gather(5, 2, "dtmf"), ("34", ""))
        session = va.TextSession(["ab"])
        self.assertEqual(session.gather(5, 2, "both"), ("AB", ""))

    def test_branch_speech_normalised(self):
        class Session:
            remote_ended = False

            def say(self, text):
                return True

            def gather(self, *args):
                return "", "Yes."

            def transfer(self):
                return "transferred"

            def hangup(self):
                return True

        steps = [{"kind": "gather"},
                 {"kind": "branch",
                  "on": {"yes": 3, "default": 2}},
                 {"kind": "say", "text": "no"},
                 {"kind": "say", "text": "yes-path"}]
        transcript = va.run_flow(steps, Session())
        self.assertEqual(transcript[-1]["detail"], "yes-path")
        self.assertNotIn("no", [entry["detail"]
                                for entry in transcript])

    def test_flow_duplicate_keys_and_branch_bounds(self):
        steps, err = va.validate_flow(
            '[{"kind":"say","kind":"hangup","text":"hi"}]')
        self.assertIsNone(steps)
        steps, err = va.validate_flow(json.dumps(
            [{"kind": "branch", "on": {"x" * 100: 0}}]))
        self.assertIsNone(steps)


class DialogDeep4Tests(unittest.TestCase):
    def make_ua(self):
        ua = va.SIPUA.__new__(va.SIPUA)
        ua.local_ip = "127.0.0.1"
        ua.local_port = 5060
        ua.cseq = 0
        ua.pending_requests = []
        ua.pending_responses = []
        ua._routed = True
        ua._ack_event = None
        ua._active_call_id = "call1"
        ua._active_dialog = {"call_id": "call1",
                             "remote_tag": "remote1"}
        ua._active_answer = b"answer"
        ua._remote_ended_event = __import__("threading").Event()
        session = va.SIPSession(ua, {})
        ua._active_session = session
        ua.sent = []
        ua._send = lambda data, peer: ua.sent.append((data, peer))
        return ua, session

    def message(self, method, tag):
        raw = ("%s sip:u@127.0.0.1 SIP/2.0\r\n"
               "Via: SIP/2.0/UDP 127.0.0.1:5061;branch=z9hG4bK1\r\n"
               "From: <sip:peer@example.com>;tag=%s\r\n"
               "To: <sip:u@example.com>;tag=local1\r\n"
               "Call-ID: call1\r\nCSeq: 2 %s\r\n"
               "Content-Length: 0\r\n\r\n"
               % (method, tag, method)).encode()
        return va.parse_sip(raw)

    def test_wrong_tag_bye_does_not_end_call(self):
        ua, session = self.make_ua()
        result = ua._route_message(
            self.message("BYE", "attacker"), ("127.0.0.1", 5061))
        self.assertNotEqual(result, "ended")
        self.assertFalse(session.remote_ended)
        result = ua._route_message(
            self.message("BYE", "remote1"), ("127.0.0.1", 5061))
        self.assertEqual(result, "ended")
        self.assertTrue(session.remote_ended)

    def test_wrong_tag_notify_and_retransmit_ignored(self):
        ua, session = self.make_ua()
        ua._route_message(self.message("NOTIFY", "attacker"),
                          ("127.0.0.1", 5061))
        self.assertEqual(ua.pending_requests, [])
        ua.sent.clear()
        ua._route_message(self.message("INVITE", "attacker"),
                          ("127.0.0.1", 5061))
        self.assertNotIn(b"answer",
                         b"".join(data for data, _ in ua.sent))

    def test_bye_and_refer_dialog_shapes(self):
        ua, _session = self.make_ua()
        self.assertFalse(ua.bye({}))
        self.assertFalse(ua.bye(None))
        ok, reason = ua.refer({}, "123")
        self.assertFalse(ok)
        self.assertTrue(reason)

    def test_hangup_failure_named(self):
        class BadUA:
            def bye(self, dialog):
                raise OSError("down")

        session = va.SIPSession(BadUA(), {})
        self.assertFalse(session.hangup())
        self.assertTrue(any("BYE could not be sent" in note
                            for note in session.notes))

        class Session:
            remote_ended = False

            def say(self, text):
                return "false"

            def gather(self, *args):
                return "", ""

            def transfer(self):
                return "transferred"

            def hangup(self):
                return False

        transcript = va.run_flow(
            [{"kind": "say", "text": "hi"}, {"kind": "hangup"}],
            Session())
        self.assertIn("[not spoken]", transcript[0]["detail"])
        self.assertIn("not confirmed", transcript[1]["detail"])


class RtpDeep4Tests(unittest.TestCase):
    def test_ssrc_lock_ignores_second_source(self):
        session = va.RTPSession()
        self.addCleanup(session.close)
        session.peer = ("127.0.0.1", 40000)
        session.start()
        import socket
        sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(sender.close)
        sender.connect(("127.0.0.1", session.local_port))
        for ssrc, digit_event in ((111, 1), (222, 2), (111, 3)):
            payload = bytes([digit_event, 0x8A, 0, 80])
            packet = va.rtp_pack(101, 1, 1000 + digit_event,
                                 ssrc, payload)
            sender.send(packet)
            time.sleep(0.15)
        self.assertEqual(session.drain_dtmf(), "13")


if __name__ == "__main__":
    unittest.main()
