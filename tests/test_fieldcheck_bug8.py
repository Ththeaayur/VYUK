import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from core import music_player_rungs as rungs
from core import music_player_spotify as spotify


def _real_track(name):
    path = pathlib.Path(tempfile.mkdtemp()) / name
    path.write_bytes(b"RIFFx")
    return path


def _realistic_click(target, by="text", confirm=False, click="click"):
    if by == "text":
        return "No match here."
    if by == "css":
        return (
            "I couldn't find anything matching '" + target
            + "' (by=css) on the page.")
    if ">> nth=0" not in target:
        return (
            "'" + target + "' matches many elements and several "
            "are visible, I will not guess which one you mean.")
    return "Clicked first result."


def _fallback_click(target, by="text", confirm=False, click="click"):
    if by == "text":
        return "No match here."
    if by == "css":
        return (
            "I couldn't find anything matching '" + target
            + "' (by=css) on the page.")
    if "responsive-list-item" in target or \
            "tracklist-row" in target:
        return (
            "I couldn't find anything matching '" + target
            + "' (by=selector) on the page.")
    if ">> nth=0" in target:
        return "Clicked first result."
    return "No match here."


class TestYtmClickMode(unittest.TestCase):
    def _patch_browser(self, click_fn):
        c1 = mock.patch(
            "core.browser.browser_control",
            return_value="Opened https://music.youtube.com/")
        c2 = mock.patch(
            "core.browser.browser_click",
            side_effect=click_fn)
        for c in (c1, c2):
            c.start()
            self.addCleanup(c.stop)

    def test_ytm_play_clicks_by_selector(self):
        self._patch_browser(_realistic_click)
        calls = []

        def recording(target, by="text", confirm=False, click="click"):
            calls.append((target, by))
            return _realistic_click(target, by=by)

        with mock.patch(
                "core.browser.browser_click",
                side_effect=recording):
            self.assertEqual(spotify._ytm_play("believer"), "ytm")
        result_clicks = [c for c in calls if c[1] != "text"]
        self.assertTrue(result_clicks)
        for _target, by in result_clicks:
            self.assertEqual(by, "selector")
            self.assertNotEqual(by, "css")

    def test_ytm_selectors_match_one_result_only(self):
        selectors = spotify._YTM_RESULT_SELECTORS
        self.assertTrue(len(selectors) >= 1)
        for selector in selectors:
            self.assertIn(">> nth=0", selector)

    def test_ytm_first_candidate_miss_falls_to_next(self):
        self._patch_browser(_fallback_click)
        self.assertEqual(spotify._ytm_play("believer"), "ytm")


class TestSpotifyWebClickMode(unittest.TestCase):
    def _patch_browser(self, click_fn):
        c1 = mock.patch(
            "core.browser.browser_control",
            return_value="Opened https://open.spotify.com/")
        c2 = mock.patch(
            "core.browser.browser_click",
            side_effect=click_fn)
        for c in (c1, c2):
            c.start()
            self.addCleanup(c.stop)

    def test_spotify_web_clicks_by_selector(self):
        self._patch_browser(_realistic_click)
        calls = []

        def recording(target, by="text", confirm=False, click="click"):
            calls.append((target, by))
            return _realistic_click(target, by=by)

        with mock.patch(
                "core.browser.browser_click",
                side_effect=recording):
            self.assertEqual(
                spotify._spotify_web_play("believer"),
                "spotify-web")
        result_clicks = [c for c in calls if c[1] != "text"]
        self.assertTrue(result_clicks)
        for _target, by in result_clicks:
            self.assertEqual(by, "selector")

    def test_spotify_web_selectors_match_one_result_only(self):
        selectors = spotify._SPOTIFY_WEB_RESULT_SELECTORS
        self.assertTrue(len(selectors) >= 1)
        for selector in selectors:
            self.assertIn(">> nth=0", selector)

    def test_spotify_web_first_candidate_miss_falls_to_next(self):
        self._patch_browser(_fallback_click)
        self.assertEqual(
            spotify._spotify_web_play("believer"), "spotify-web")


class TestLocalTracksSearchRoots(unittest.TestCase):
    def _home_with(self, files):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = pathlib.Path(tmp.name)
        for rel in files:
            path = home / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fake audio")
        patcher = mock.patch.dict(
            os.environ, {"HOME": str(home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        return home

    def test_finds_onedrive_music(self):
        self._home_with(["OneDrive/Music/believer.mp3"])
        names = [p.name for p in spotify._local_tracks()]
        self.assertIn("believer.mp3", names)

    def test_finds_downloads_track(self):
        self._home_with(["Downloads/song.flac"])
        names = [p.name for p in spotify._local_tracks()]
        self.assertIn("song.flac", names)

    def test_finds_aiff(self):
        self._home_with(["Music/song.aiff"])
        names = [p.name for p in spotify._local_tracks()]
        self.assertIn("song.aiff", names)

    def test_music_folder_still_first(self):
        self._home_with([
            "Music/aaa.mp3",
            "Downloads/zzz.mp3",
        ])
        tracks = spotify._local_tracks()
        self.assertEqual(tracks[0].name, "aaa.mp3")


class TestConfirmPolling(unittest.TestCase):
    def setUp(self):
        rungs._cancel_continuity()

    def tearDown(self):
        rungs._cancel_continuity()

    def test_ytm_rung_confirms_when_playback_starts_late(self):
        with mock.patch.object(
                rungs, "_ytm_play", return_value="ytm"), \
                mock.patch.object(rungs, "_settle"), \
                mock.patch.object(
                    rungs, "_browser_playback_confirmed",
                    side_effect=[False, False, True]), \
                mock.patch.object(
                    rungs, "_schedule_continuity"):
            out = rungs._ytm_rung("believer", [], schedule=True)
        self.assertIn("Playing on YouTube Music", out)
        self.assertIn("(playback confirmed)", out)

    def test_ytm_rung_unconfirmed_only_after_retries(self):
        confirm = mock.Mock(return_value=False)
        with mock.patch.object(
                rungs, "_ytm_play", return_value="ytm"), \
                mock.patch.object(rungs, "_settle"), \
                mock.patch.object(
                    rungs, "_browser_playback_confirmed", confirm), \
                mock.patch.object(
                    rungs, "_schedule_continuity"):
            out = rungs._ytm_rung("believer", [], schedule=True)
        self.assertIn("couldn't confirm", out)
        self.assertGreaterEqual(confirm.call_count, 3)

    def test_local_rung_confirms_when_audio_starts_late(self):
        with mock.patch.object(
                rungs, "_local_tracks",
                return_value=[_real_track("alpha.wav")]), \
                mock.patch.object(
                    rungs, "_open_local", return_value=True), \
                mock.patch.object(
                    rungs, "_playback_evidence",
                    side_effect=[False, True]), \
                mock.patch.object(rungs, "_settle"):
            out = rungs._local_rung("", [])
        self.assertIn("(audio confirmed)", out)


class TestPlayMusicBeliever(unittest.TestCase):
    def setUp(self):
        rungs._cancel_continuity()

    def tearDown(self):
        rungs._cancel_continuity()

    def test_believer_plays_on_youtube_music(self):
        with mock.patch(
                "core.browser.browser_control",
                return_value="Opened https://music.youtube.com/"), \
                mock.patch(
                    "core.browser.browser_click",
                    side_effect=_realistic_click), \
                mock.patch.object(
                    rungs, "_browser_playback_confirmed",
                    return_value=True), \
                mock.patch.object(
                    rungs, "_stop_current_playback",
                    return_value=False), \
                mock.patch.object(rungs, "_settle"), \
                mock.patch.object(rungs, "_schedule_continuity"), \
                mock.patch.object(
                    rungs, "_local_tracks", return_value=[]):
            out = rungs.play_music("believer")
        self.assertIn(
            "Playing on YouTube Music (playback confirmed) - "
            "the first result for 'believer'.", out)


if __name__ == "__main__":
    unittest.main()
