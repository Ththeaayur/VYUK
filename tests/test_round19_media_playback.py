import pathlib
import sys
import unittest
from types import SimpleNamespace
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import music_player_evidence as evidence
from core import music_player_rungs as rungs
from core import music_player_verdicts as verdicts
from core import skills_media_audio as sma
from core.companion_client import CompanionClient
from core.desktop import browser_playback
from core.desktop import volume_control as vc
from core.desktop.control_plus_volume_network import set_volume_level
from core.desktop.control_system import media_control


class _Session:
    def __init__(self, state=1, pid=1234, volume=True):
        self.State = state
        self.ProcessId = pid
        self.SimpleAudioVolume = object() if volume else None


def _evidence(sessions, fn):
    with mock.patch("core.skills_media._audio_sessions",
                    return_value=(sessions, None)):
        return fn()


class TestSoundingEvidence(unittest.TestCase):
    def test_system_sounds_only_is_not_playback(self):
        self.assertFalse(_evidence([_Session(pid=0)],
                                   evidence._playback_evidence))

    def test_inactive_and_expired_are_not_playback(self):
        for state in (0, 2):
            self.assertFalse(_evidence([_Session(state=state)],
                                       evidence._playback_evidence))

    def test_active_non_system_is_playback(self):
        self.assertTrue(_evidence([_Session()],
                                  evidence._playback_evidence))

    def test_unreadable_session_is_not_confirmation(self):
        class Bad:
            SimpleAudioVolume = object()
            ProcessId = 5

            @property
            def State(self):
                raise RuntimeError("gone")

        self.assertFalse(_evidence([Bad()],
                                   evidence._playback_evidence))
        self.assertTrue(_evidence([Bad()],
                                  evidence._other_playback_evidence))

    def test_bool_state_and_pid_do_not_count(self):
        self.assertFalse(_evidence([_Session(state=True)],
                                   evidence._playback_evidence))
        self.assertFalse(_evidence([_Session(pid=True)],
                                   evidence._playback_evidence))


class TestRungHonesty(unittest.TestCase):
    def test_spotify_search_never_claims_the_track(self):
        with mock.patch.object(rungs, "_spotify_installed",
                               return_value=True), \
                mock.patch.object(rungs, "_launch_spotify",
                                  return_value=True), \
                mock.patch.object(rungs, "_settle", lambda s=1.2: None), \
                mock.patch.object(rungs, "_playback_evidence",
                                  return_value=True):
            out = rungs._spotify_app_rung("believer", [])
        self.assertNotIn("Playing in the Spotify app", out)
        self.assertIn("couldn't confirm", out)
        self.assertEqual(rungs.playback_status(out), "unverified")

    def test_ytm_claim_names_first_result_not_track(self):
        with mock.patch.object(rungs, "_ytm_play", return_value="ytm"), \
                mock.patch.object(rungs, "_settle", lambda s=1.2: None), \
                mock.patch.object(rungs, "_browser_playback_confirmed",
                                  return_value=True):
            out = rungs._ytm_rung("believer", [])
        self.assertIn("first result for 'believer'", out)
        self.assertEqual(rungs.playback_status(out), "verified")

    def test_status_marker_in_query_echo_is_not_verified(self):
        text = ("Opened the search in Spotify for "
                "'x (audio confirmed)'; couldn't confirm playback.")
        self.assertEqual(rungs.playback_status(text), "unverified")
        failed = ("I couldn't start any music, sir - I tried: "
                  "no local track matches 'x (playback confirmed)'.")
        self.assertEqual(rungs.playback_status(failed), "failed")

    def test_local_word_match_beats_substring(self):
        import tempfile
        folder = pathlib.Path(tempfile.mkdtemp())
        tracks = [folder / "glove.mp3", folder / "love song.mp3"]
        for track in tracks:
            track.write_bytes(b"ID3x")
        with mock.patch.object(rungs, "_local_tracks", return_value=tracks), \
                mock.patch.object(rungs, "_open_local", return_value=True), \
                mock.patch.object(rungs, "_settle", lambda s=1.2: None), \
                mock.patch.object(rungs, "_playback_evidence",
                                  return_value=True):
            out = rungs._local_rung("love", [])
        self.assertIn("love song.mp3", out)


class TestVerdicts(unittest.TestCase):
    def test_paused_element_outranks_other_votes(self):
        self.assertEqual(
            verdicts.triangulate_playback(True, True, True,
                                          media_state="paused"),
            "paused")
        self.assertEqual(
            verdicts.triangulate_playback(True, True, True,
                                          media_state="ended"),
            "ended")

    def test_mpv_broken_shapes_are_unknown(self):
        for ipc in ({"time-pos": float("inf")},
                    {"time-pos": float("nan")},
                    {"time-pos": True},
                    {"time-pos": 3, "pause": "false"},
                    {"time-pos": 3, "eof-reached": "yes"}):
            self.assertEqual(verdicts.mpv_ipc_verdict(ipc), "unknown", ipc)
        self.assertEqual(
            verdicts.mpv_ipc_verdict({"time-pos": 3, "pause": False}),
            "playing")


class TestBrowserProbeShapes(unittest.TestCase):
    def _votes(self, raw):
        with mock.patch.object(browser_playback, "_need_connection",
                               return_value=None), \
                mock.patch.object(browser_playback, "_active_page",
                                  return_value=SimpleNamespace(
                                      evaluate=lambda js: raw)):
            return browser_playback._impl_playback_votes()

    def test_truthy_non_bool_shapes_do_not_vote(self):
        votes = self._votes({"hasMedia": "yes", "playerError": "yes",
                             "mediaSession": "loud",
                             "mediaState": "playing"})
        self.assertIsNone(votes["media_playing"])
        self.assertFalse(votes["player_error"])
        self.assertIsNone(votes["media_session_playing"])

    def test_audio_elements_are_probed(self):
        self.assertIn("video, audio", browser_playback._PLAYBACK_PROBE_JS)


class _Backend:
    def __init__(self, volume=0.5, muted=False):
        self.volume = volume
        self.muted = muted

    def master(self):
        return {"volume": self.volume, "muted": self.muted}

    def set_master_volume(self, fraction):
        self.volume = fraction

    def set_master_mute(self, muted):
        self.muted = muted

    def sessions(self):
        return [{"key": "k", "pid": 5, "name": "chrome.exe",
                 "volume": self.volume, "muted": self.muted,
                 "state": "active"}]

    def session_volume(self, key):
        return self.volume

    def session_muted(self, key):
        return self.muted

    def set_session_volume(self, key, fraction):
        self.volume = fraction

    def set_session_mute(self, key, muted):
        self.muted = muted


class TestVolumeBrokenValues(unittest.TestCase):
    def test_master_broken_readings_refuse(self):
        for volume in (float("nan"), float("inf"), 1.5, -0.2, "0.5",
                       None, True):
            out = vc.master_volume(backend=_Backend(volume=volume))
            self.assertFalse(out["ok"], volume)
        out = vc.master_volume(backend=_Backend(muted="false"))
        self.assertFalse(out["ok"])

    def test_list_broken_session_refuses(self):
        out = vc.list_sessions(backend=_Backend(volume=float("nan")))
        self.assertFalse(out["ok"])
        self.assertIn("unreadable", out["reason"])

    def test_set_readback_broken_is_not_confirmed(self):
        backend = _Backend()
        backend.set_master_volume = lambda fraction: None
        backend.volume = float("nan")
        out = vc.set_master_volume(40, backend=backend)
        self.assertFalse(out["ok"])

    def test_set_volume_level_shapes(self):
        for percent in (float("inf"), float("nan"), True, 40.9, None):
            out = set_volume_level(percent)
            self.assertIn("whole number", out, percent)

    def test_set_volume_level_muted_disclosed(self):
        fake = SimpleNamespace(
            SetMasterVolumeLevelScalar=lambda scalar, ctx: None,
            GetMasterVolumeLevelScalar=lambda: 0.5,
            GetMute=lambda: 1)
        with mock.patch(
                "core.desktop.control_plus_volume_network._is_windows",
                return_value=True), \
                mock.patch(
                    "core.desktop.control_plus_volume_network._pycaw_volume",
                    return_value=fake):
            out = set_volume_level(50)
        self.assertIn("exactly 50%", out)
        self.assertIn("muted", out)

    def test_app_volume_level_shapes_and_duplicate_pids(self):
        sma.set_volume_backend(_Backend())
        try:
            for level in (True, 40.9, float("inf")):
                self.assertIn("whole number",
                              sma.app_volume("chrome", level=level))
        finally:
            sma.set_volume_backend(None)

        class Dup(_Backend):
            def sessions(self):
                return [
                    {"key": "a", "pid": 5, "name": "chrome.exe",
                     "volume": 0.5, "muted": False, "state": "active"},
                    {"key": "b", "pid": 6, "name": "chrome.exe",
                     "volume": 0.2, "muted": False, "state": "active"}]

        sma.set_volume_backend(Dup())
        try:
            out = sma.app_volume()
        finally:
            sma.set_volume_backend(None)
        self.assertIn("pid 5", out)
        self.assertIn("pid 6", out)


class TestAdjustVolume(unittest.TestCase):
    def _handler(self):
        from core.funnel.tools_handlers_command_url import (
            ToolHandlersCommandUrlMixin)
        return ToolHandlersCommandUrlMixin()

    def test_steps_shapes_refuse(self):
        handler = self._handler()
        for steps in (2.5, True, float("nan"), float("inf"), "loud"):
            out = handler._tool_adjust_volume("up", steps)
            self.assertIn("whole number", out, steps)

    def test_unknown_action_before_platform(self):
        out = self._handler()._tool_adjust_volume("sideways", 3)
        self.assertIn("Unknown volume action", out)
        out = self._handler()._tool_adjust_volume(None, 3)
        self.assertIn("Unknown volume action", out)

    def test_refused_key_is_not_claimed(self):
        from core.funnel import tools_handlers_command_url as cmd
        handler = self._handler()
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(cmd, "_send_key_event",
                                  return_value=False), \
                mock.patch(
                    "core.desktop.control_plus_volume_network._pycaw_volume",
                    side_effect=RuntimeError("none")):
            out = handler._tool_adjust_volume("up", 3)
        self.assertIn("not sent", out)
        self.assertNotIn("Increased", out)

    def test_partial_keys_and_clamp_disclosed(self):
        from core.funnel import tools_handlers_command_url as cmd
        handler = self._handler()
        keys = iter([True, True, False])
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(cmd, "_send_key_event",
                                  side_effect=lambda key: next(keys)), \
                mock.patch(
                    "core.desktop.control_plus_volume_network._pycaw_volume",
                    side_effect=RuntimeError("none")):
            out = handler._tool_adjust_volume("up", 25)
        self.assertIn("Increased volume by 2 steps", out)
        self.assertIn("Only 2 of 10", out)
        self.assertIn("asked for 25 steps; using 10", out)

    def test_mute_unchanged_readback_is_failure_wording(self):
        from core.funnel import tools_handlers_command_url as cmd
        handler = self._handler()
        fake = SimpleNamespace(
            GetMasterVolumeLevelScalar=lambda: 0.5,
            GetMute=lambda: 0)
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(cmd, "_send_key_event",
                                  return_value=True), \
                mock.patch(
                    "core.desktop.control_plus_volume_network._pycaw_volume",
                    return_value=fake):
            out = handler._tool_adjust_volume("mute", 3)
        self.assertIn("did not change", out)
        self.assertNotIn("Toggled master audio mute.", out)


class TestMediaControlShapes(unittest.TestCase):
    def test_non_string_action_refuses_plainly(self):
        for action in (None, 123, b"next"):
            self.assertIn("Unknown media action", media_control(action))


class TestCompanionMedia(unittest.TestCase):
    def _client(self):
        client = CompanionClient.__new__(CompanionClient)
        client._call = lambda method, path, body: (
            True, {"result": "ok " + str(body)})
        return client

    def test_client_percent_shapes(self):
        client = self._client()
        for percent in (150, -5, 40.9, float("nan"), True, "loud"):
            ok, _ = client.media(percent=percent)
            self.assertFalse(ok, percent)
        ok, out = client.media(percent=50)
        self.assertTrue(ok)
        self.assertIn("50", out)

    def test_client_both_or_neither_refuses(self):
        client = self._client()
        self.assertFalse(client.media(action="next", percent=50)[0])
        self.assertFalse(client.media()[0])
        self.assertFalse(client.media(action="loud")[0])


if __name__ == "__main__":
    unittest.main()
