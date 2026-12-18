import pathlib
import sys
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core import music_player_rungs as rungs


def _real_track(name):
    import tempfile
    path = pathlib.Path(tempfile.mkdtemp()) / name
    path.write_bytes(b"RIFFx")
    return path


class TestLocalRungNoMatch(unittest.TestCase):
    def test_no_match_plays_nothing(self):
        with mock.patch.object(
                rungs, "_local_tracks",
                return_value=[_real_track("alpha.wav"),
                              _real_track("beta.wav")]), \
                mock.patch.object(rungs, "_open_local") as opener:
            tried = []
            out = rungs._local_rung("believer", tried)
        self.assertIsNone(out)
        opener.assert_not_called()
        self.assertEqual(
            tried, ["no local track matches 'believer'"])

    def test_matching_track_still_plays(self):
        beta = _real_track("beta.wav")
        with mock.patch.object(
                rungs, "_local_tracks",
                return_value=[_real_track("alpha.wav"), beta]), \
                mock.patch.object(
                    rungs, "_open_local",
                    return_value=True) as opener, \
                mock.patch.object(rungs, "_playback_evidence",
                                  return_value=False), \
                mock.patch.object(rungs, "_settle"):
            tried = []
            out = rungs._local_rung("beta", tried)
        opener.assert_called_once_with(beta)
        self.assertIn("beta.wav", out)
        self.assertEqual(tried, [])

    def test_bare_request_still_plays_first_track(self):
        alpha = _real_track("alpha.wav")
        with mock.patch.object(
                rungs, "_local_tracks",
                return_value=[alpha, _real_track("beta.wav")]), \
                mock.patch.object(
                    rungs, "_open_local",
                    return_value=True) as opener, \
                mock.patch.object(rungs, "_playback_evidence",
                                  return_value=False), \
                mock.patch.object(rungs, "_settle"):
            out = rungs._local_rung("", [])
        opener.assert_called_once_with(alpha)
        self.assertIn("alpha.wav", out)

    def test_play_music_reports_no_match_and_plays_nothing(self):
        with mock.patch.object(rungs, "_ytm_rung",
                               return_value=None), \
                mock.patch.object(rungs, "_spotify_app_rung",
                                  return_value=None), \
                mock.patch.object(rungs, "_web_rung",
                                  return_value=None), \
                mock.patch.object(
                    rungs, "_local_tracks",
                    return_value=[_real_track("alpha.wav")]), \
                mock.patch.object(rungs, "_open_local") as opener, \
                mock.patch.object(rungs, "_stop_current_playback",
                                  return_value=False), \
                mock.patch.object(rungs, "_cancel_continuity"):
            out = rungs.play_music("believer")
        opener.assert_not_called()
        self.assertIn("couldn't start any music", out)
        self.assertIn("no local track matches 'believer'", out)


if __name__ == "__main__":
    unittest.main()
