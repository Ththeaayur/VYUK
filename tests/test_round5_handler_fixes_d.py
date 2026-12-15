import json
import unittest
from unittest import mock

from core import hands_free, phase17_tools, phase21_tools
from core import phone_link, wormhole
from core import scheduled_agents as scheduled
from core.brain import goal_client_supply as supply
from core import skills_network_wifi_net as wifi_net


class _PhoneDriver(phone_link.PhoneLinkDriver):
    def app_present(self):
        return False, "not found"


class TestRingMyPhoneWording(unittest.TestCase):
    def test_failed_check_is_not_stated_as_passing(self):
        result = phone_link.place_phone_link_call(
            "07700900001", driver=_PhoneDriver(),
            confirm=lambda: True)
        self.assertFalse(result["ok"])
        self.assertIn(
            "the check 'Phone Link app installed' did not pass",
            result["message"])
        self.assertIn("install Phone Link", result["message"])


class _FakeSocket:
    def connect(self, _peer):
        raise OSError("no route")

    def close(self):
        pass


class TestWifiInfoLoopback(unittest.TestCase):
    def test_loopback_fallback_is_not_presented_as_local_ip(self):
        with mock.patch.object(wifi_net.socket, "socket",
                               return_value=_FakeSocket()), \
                mock.patch.object(wifi_net.socket, "gethostbyname",
                                  return_value="127.0.0.1"), \
                mock.patch.object(wifi_net.socket, "gethostname",
                                  return_value="this-pc"), \
                mock.patch.object(wifi_net, "_is_windows",
                                  return_value=False):
            out = wifi_net.wifi_info()
        self.assertIn("could not determine this PC's local IP", out)
        self.assertNotIn("127.0.0.1", out)

    def test_real_local_ip_is_still_reported(self):
        class _Connected(_FakeSocket):
            def connect(self, _peer):
                pass

            def getsockname(self):
                return ("192.168.1.20", 12345)

        with mock.patch.object(wifi_net.socket, "socket",
                               return_value=_Connected()), \
                mock.patch.object(wifi_net, "_is_windows",
                                  return_value=False):
            out = wifi_net.wifi_info()
        self.assertIn("local IP is 192.168.1.20", out)


class TestWormholeSenderWording(unittest.TestCase):
    def test_sample_sender_names_example_as_example(self):
        out = wormhole.wormhole_receive(
            phrase="sample", sender="sample",
            destination="/tmp")
        self.assertIn("not in host:port form", out)
        self.assertIn("only an example, not your sender", out)

    def test_bad_port_and_host_are_refused_before_connecting(self):
        for sender in ("192.168.1.5:nope", "192.168.1.5:99999",
                       ":8766", "http://192.168.1.5:8766",
                       "two words:8766"):
            out = wormhole.wormhole_receive(
                phrase="sample", sender=sender,
                destination="/tmp")
            self.assertIn("not in host:port form", out, sender)


class TestStopGoalMatching(unittest.TestCase):
    def _run(self, goal, running):
        from core import failsafe

        with mock.patch.object(supply, "_running_goal_texts",
                               return_value=running), \
                mock.patch.object(failsafe, "tripped",
                                  return_value=False), \
                mock.patch.object(failsafe, "trip_now") as trip, \
                mock.patch.object(
                    supply, "stop_interruption_check",
                    return_value={"reason": "stopped",
                                  "resume": False}):
            out = json.loads(supply.stop_goal_handler(goal))
        trip.assert_called_once()
        return out

    def test_no_such_goal_is_not_claimed_stopped(self):
        out = self._run("sample", [])
        self.assertTrue(out["ok"])
        self.assertFalse(out["matched"])
        self.assertIn("no running goal matching 'sample'", out["message"])
        self.assertNotIn("Stopped 'sample'", out["message"])

    def test_matching_running_goal_is_named_stopped(self):
        out = self._run("book the flight",
                        ["book the flight to Delhi"])
        self.assertTrue(out["matched"])
        self.assertIn("Stopped 'book the flight'", out["message"])

    def test_unreadable_ledger_does_not_claim_a_match(self):
        out = self._run("sample", None)
        self.assertFalse(out["matched"])
        self.assertIn("could not check", out["message"])


class TestNextSlideHonesty(unittest.TestCase):
    def tearDown(self):
        phase21_tools._PHASE21_INJECT.pop("hotkey", None)

    def test_no_input_event_is_an_error_not_next_slide(self):
        phase21_tools._PHASE21_INJECT["hotkey"] = (
            lambda keys: "Hotkey control unavailable: no display")
        out = json.loads(phase21_tools.next_slide_handler())
        self.assertFalse(out["ok"])
        self.assertIn("could not send the next-slide key",
                      out["message"])
        self.assertIn("not advanced", out["message"])

    def test_sent_key_is_not_claimed_as_slide_change(self):
        phase21_tools._PHASE21_INJECT["hotkey"] = (
            lambda keys: "Pressed hotkey: Right")
        out = json.loads(phase21_tools.next_slide_handler())
        self.assertTrue(out["ok"])
        self.assertFalse(out["verified"])
        self.assertIn("cannot confirm a presentation received it",
                      out["message"])


class TestScheduledAgentsPlainReason(unittest.TestCase):
    def test_list_engine_unavailable_is_plain_with_next_step(self):
        fake = mock.Mock()
        fake.list_jobs.return_value = {
            "ok": False, "reason": "engine_unavailable",
            "detail": "apscheduler missing", "jobs": []}
        with mock.patch.object(scheduled, "_scheduler",
                               return_value=fake):
            out = scheduled.scheduled_agents("list")
        self.assertFalse(out["ok"])
        self.assertIn("scheduling engine is not available",
                      out["reason"])
        self.assertIn("restart VYUK", out["reason"])
        self.assertNotIn("engine_unavailable", out["reason"])


class TestHandsFreeWording(unittest.TestCase):
    def test_armed_line_does_not_claim_microphone_started(self):
        self.assertIn("does not by itself start the microphone",
                      hands_free.HANDS_FREE_ARMED_LINE)
        self.assertNotIn("I'll listen",
                         hands_free.HANDS_FREE_ARMED_LINE)
        self.assertNotIn("just talk",
                         hands_free.HANDS_FREE_ALREADY_ON_LINE.lower())


class TestVoiceAgentActionValidation(unittest.TestCase):
    def test_invalid_action_refused_before_confirm_or_network(self):
        import socket

        from core.funnel.tools_registry import tools

        with mock.patch.object(
                socket, "getaddrinfo",
                side_effect=AssertionError("DNS before validation")):
            out = tools.execute("voice_agent", {
                "action": "sample", "mode": "sample",
                "name": "sample", "trunk": "sample",
                "number": "sample"})
        self.assertEqual(out.get("kind"), "validation", out)
        self.assertIn("'action' must be one of", out.get("message", ""))

    def test_missing_action_refused_as_validation(self):
        from core.funnel.tools_registry import tools

        out = tools.execute("voice_agent", {})
        self.assertEqual(out.get("kind"), "validation", out)
        self.assertIn("'action' is required", out.get("message", ""))


class TestVisionDownloadFailureSurfacing(unittest.TestCase):
    def tearDown(self):
        phase17_tools._PHASE17_INJECT.pop("vision", None)

    def test_failed_background_download_surfaces_in_status(self):
        phase17_tools._PHASE17_INJECT["vision"] = {
            "vision_status": lambda: {
                "qwen3-vl-2b": {"ready": False, "missing": ["model"]},
                "granite-docling-258m": {"ready": False}},
            "qwen3_vlm_status": lambda: {},
            "request_vlm_download": lambda kind: {
                "started": True, "status": "downloading"},
            "vlm_download_status": lambda kind: (
                {"status": "failed", "error": "network unreachable"}
                if kind == "qwen3" else
                {"status": "idle", "error": ""}),
        }
        started = json.loads(
            phase17_tools.vision_download_handler("qwen3"))
        self.assertTrue(started["ok"])
        self.assertIn("Downloading", started["message"])
        status = json.loads(phase17_tools.vision_status_handler())
        self.assertIn("last qwen3 download failed", status["message"])
        self.assertIn("network unreachable", status["message"])


if __name__ == "__main__":
    unittest.main()
