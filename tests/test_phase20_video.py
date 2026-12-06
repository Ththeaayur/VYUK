"""Phase 20 Part 2 — video: silence-cutting without FFmpeg, OTIO cut
timelines, SRT captions, job records, OpenCV probe (build plan §2).

Headless tests for the new library in
core/creative_subtitle_edit.py (silence_cut_list, cut_ranges_to_otio,
segments_to_srt, save_job_json, probe_video, grab_video_frame). No
Resolve, no ffmpeg binary, no network: the probe tests write a clip
with OpenCV itself when cv2 is importable and skip otherwise (the
refusal path — cv2 absent — is tested explicitly, since that is the
shape the tool reports on a machine without OpenCV).
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from core import creative_subtitle_edit as cse  # noqa: E402

try:
    import cv2  # noqa: F401
    import numpy as _np  # noqa: F401
    _CV2 = True
except ImportError:
    _CV2 = False


def _segs(*spans):
    return [{"start": s, "end": e, "text": "words %d" % i}
            for i, (s, e) in enumerate(spans)]


# ---------------------------------------------------------------------------
# silence_cut_list
# ---------------------------------------------------------------------------
class TestSilenceCutList(unittest.TestCase):
    def test_gaps_become_cuts_keep_ranges_are_complement(self):
        # Speech 0-10, 13-20, 25-30 in a 30 s clip; gaps 10-13 (3 s)
        # and 20-25 (5 s) are both >= 2.0 s, so both are cut.
        out = cse.silence_cut_list(_segs((0, 10), (13, 20), (25, 30)),
                                   threshold_s=2.0, pad_s=0.25,
                                   clip_duration=30)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["removed_gaps"],
                         [{"start": 10.0, "end": 13.0, "duration": 3.0},
                          {"start": 20.0, "end": 25.0, "duration": 5.0}])
        # Each keep-range is padded 0.25 s into the neighbouring gap.
        self.assertEqual(out["keep_ranges"],
                         [{"start": 0.0, "end": 10.25},
                          {"start": 12.75, "end": 20.25},
                          {"start": 24.75, "end": 30.0}])
        self.assertAlmostEqual(out["removed_s"], 8.0)
        self.assertAlmostEqual(out["kept_s"], 23.0)

    def test_short_gaps_survive(self):
        out = cse.silence_cut_list(_segs((0, 10), (11, 20)),
                                   threshold_s=2.0, pad_s=0.25,
                                   clip_duration=20)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["removed_gaps"], [])
        self.assertEqual(out["keep_ranges"],
                         [{"start": 0.0, "end": 20.0}])
        self.assertIn("nothing cut", out["notes"][0])

    def test_leading_and_trailing_silence_cut(self):
        out = cse.silence_cut_list(_segs((5, 10)), threshold_s=2.0,
                                   pad_s=0.0, clip_duration=20)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["removed_gaps"],
                         [{"start": 0.0, "end": 5.0, "duration": 5.0},
                          {"start": 10.0, "end": 20.0, "duration": 10.0}])
        self.assertEqual(out["keep_ranges"],
                         [{"start": 5.0, "end": 10.0}])

    def test_threshold_is_adjustable_by_voice(self):
        segs = _segs((0, 10), (13, 20))
        out2 = cse.silence_cut_list(segs, threshold_s=2.0, pad_s=0.0,
                                    clip_duration=20)
        out5 = cse.silence_cut_list(segs, threshold_s=5.0, pad_s=0.0,
                                    clip_duration=20)
        self.assertEqual(len(out2["removed_gaps"]), 1)  # 3 s gap cut
        self.assertEqual(out5["removed_gaps"], [])  # 3 s < 5 s: kept

    def test_no_clip_duration_ends_at_last_segment(self):
        out = cse.silence_cut_list(_segs((0, 5), (8, 12)),
                                   threshold_s=2.0, pad_s=0.0)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["original_s"], 12.0)
        self.assertEqual(out["keep_ranges"],
                         [{"start": 0.0, "end": 5.0},
                          {"start": 8.0, "end": 12.0}])

    def test_overlapping_segments_merge(self):
        out = cse.silence_cut_list(_segs((0, 6), (5, 10)),
                                   threshold_s=2.0, pad_s=0.0,
                                   clip_duration=10)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["removed_gaps"], [])
        self.assertEqual(out["keep_ranges"],
                         [{"start": 0.0, "end": 10.0}])

    def test_bad_input_is_a_dict_not_a_raise(self):
        for bad in ([], [{"start": 5, "end": 2}],
                    [{"start": "x", "end": 2}], ["not-a-dict"]):
            out = cse.silence_cut_list(bad, clip_duration=10)
            self.assertFalse(out["ok"], bad)
            self.assertIn("reason", out)
        self.assertFalse(cse.silence_cut_list(
            _segs((0, 5)), threshold_s=0)["ok"])
        self.assertFalse(cse.silence_cut_list(
            _segs((0, 5)), pad_s=-1)["ok"])
        self.assertFalse(cse.silence_cut_list(
            _segs((0, 12)), clip_duration=10)["ok"])


# ---------------------------------------------------------------------------
# cut_ranges_to_otio
# ---------------------------------------------------------------------------
class TestCutRangesToOtio(unittest.TestCase):
    def test_otio_round_trips_with_right_clips_and_total(self):
        ranges = [{"source": "a.mp4", "start": 2.0, "end": 12.0},
                  {"source": "b.mp4", "start": 0.0, "end": 18.0}]
        out = cse.cut_ranges_to_otio("six-minute-cut", ranges, fps=30)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["clip_count"], 2)
        self.assertEqual(out["total_s"], 28.0)
        doc = json.loads(out["otio_json"])
        self.assertEqual(doc["OTIO_SCHEMA"], "Timeline.1")
        clips = doc["tracks"][0]["children"]
        self.assertEqual(len(clips), 2)
        # Source ranges are the keep-ranges inside the source clips.
        self.assertEqual(
            clips[0]["source_range"]["start_time"]["value"], 2 * 30)
        self.assertEqual(
            clips[0]["source_range"]["duration_time"]["value"], 10 * 30)
        self.assertEqual(
            clips[1]["source_range"]["duration_time"]["value"], 18 * 30)
        self.assertEqual(clips[0]["metadata"]["source"], "a.mp4")

    def test_bad_ranges_refuse(self):
        self.assertFalse(cse.cut_ranges_to_otio("", [{"source": "a",
                                                      "start": 0,
                                                      "end": 1}])["ok"])
        self.assertFalse(cse.cut_ranges_to_otio("x", [])["ok"])
        self.assertFalse(cse.cut_ranges_to_otio(
            "x", [{"source": "a", "start": 5, "end": 5}])["ok"])
        self.assertFalse(cse.cut_ranges_to_otio(
            "x", [{"source": "", "start": 0, "end": 1}])["ok"])
        self.assertFalse(cse.cut_ranges_to_otio(
            "x", [{"source": "a", "start": -1, "end": 1}])["ok"])

    def test_silence_cut_feeds_otio(self):
        # The §2c -> §2b seam: silence-cut keep-ranges become the OTIO.
        cut = cse.silence_cut_list(_segs((0, 10), (13, 20), (25, 30)),
                                   threshold_s=2.0, pad_s=0.0,
                                   clip_duration=30)
        ranges = [{"source": "raw.mp4", "start": r["start"],
                   "end": r["end"]} for r in cut["keep_ranges"]]
        out = cse.cut_ranges_to_otio("silence-cut", ranges, fps=30)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["clip_count"], 3)
        self.assertEqual(out["total_s"], 22.0)


# ---------------------------------------------------------------------------
# segments_to_srt
# ---------------------------------------------------------------------------
class TestSegmentsToSrt(unittest.TestCase):
    def test_srt_round_trips_through_the_parser(self):
        out = cse.segments_to_srt(_segs((0, 2.5), (3, 5)))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["cue_count"], 2)
        self.assertEqual(out["skipped"], 0)
        cues = cse.parse_subtitles(out["srt"])
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0]["text"], "words 0")
        self.assertAlmostEqual(cues[1]["start"], 3.0)

    def test_empty_text_segments_skipped_and_counted(self):
        segs = [{"start": 0, "end": 1, "text": "hello"},
                {"start": 1, "end": 2, "text": "   "},
                {"start": 2, "end": 3, "text": ""}]
        out = cse.segments_to_srt(segs)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["cue_count"], 1)
        self.assertEqual(out["skipped"], 2)

    def test_vtt_round_trips_through_the_parser(self):
        out = cse.segments_to_vtt(_segs((0, 2.5), (3, 5)))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["cue_count"], 2)
        self.assertTrue(out["vtt"].startswith("WEBVTT"))
        self.assertIn("00:00:03.000 --> 00:00:05.000", out["vtt"])
        cues = cse.parse_subtitles(out["vtt"])
        self.assertEqual(len(cues), 2)
        self.assertEqual(cues[0]["text"], "words 0")

    def test_bad_segments_refuse(self):
        self.assertFalse(cse.segments_to_srt([])["ok"])
        self.assertFalse(cse.segments_to_srt(
            [{"start": 3, "end": 1, "text": "x"}])["ok"])


# ---------------------------------------------------------------------------
# save_job_json
# ---------------------------------------------------------------------------
class TestSaveJobJson(unittest.TestCase):
    def test_write_and_reread_and_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            job = Path(tmp) / "job-1"
            out = cse.save_job_json(str(job), "video-profile",
                                    {"editor": "resolve-free",
                                     "preset": "1080p-h264"})
            self.assertTrue(out["ok"], out)
            data = json.loads(Path(out["path"]).read_text())
            self.assertEqual(data["preset"], "1080p-h264")
            # Re-running the chain updates the same record file.
            out2 = cse.save_job_json(str(job), "video-profile",
                                     {"editor": "resolve-free",
                                      "preset": "4k-h264"})
            self.assertEqual(out2["path"], out["path"])
            data2 = json.loads(Path(out2["path"]).read_text())
            self.assertEqual(data2["preset"], "4k-h264")

    def test_bad_names_refuse(self):
        self.assertFalse(cse.save_job_json("", "x", {})["ok"])
        self.assertFalse(cse.save_job_json("/tmp", "", {})["ok"])
        self.assertFalse(cse.save_job_json("/tmp", "..", {})["ok"])


# ---------------------------------------------------------------------------
# probe_video / grab_video_frame
# ---------------------------------------------------------------------------
@unittest.skipUnless(_CV2, "OpenCV not installed in this interpreter")
class TestVideoProbe(unittest.TestCase):
    def _write_clip(self, path, frames=30, fps=10.0, size=(320, 240)):
        writer = cv2.VideoWriter(str(path),
                                 cv2.VideoWriter_fourcc(*"mp4v"),
                                 fps, size)
        for i in range(frames):
            writer.write(_np.full((size[1], size[0], 3),
                                  (i * 8 % 256, 100, 200),
                                  dtype=_np.uint8))
        writer.release()

    def test_probe_reads_duration_fps_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            self._write_clip(clip)
            out = cse.probe_video(str(clip))
            self.assertTrue(out["ok"], out)
            self.assertEqual(out["duration_s"], 3.0)
            self.assertEqual(out["fps"], 10.0)
            self.assertEqual((out["width"], out["height"]), (320, 240))
            self.assertEqual(out["frame_count"], 30)
            self.assertGreaterEqual(out["probe_s"], 0.0)
            self.assertIn("approximate", out["note"])

    def test_grab_frame_writes_a_readable_jpeg(self):
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            self._write_clip(clip)
            thumb = Path(tmp) / "thumb.jpg"
            out = cse.grab_video_frame(str(clip), 1.5, str(thumb))
            self.assertTrue(out["ok"], out)
            self.assertEqual((out["width"], out["height"]), (320, 240))
            self.assertTrue(thumb.exists())
            self.assertGreater(thumb.stat().st_size, 0)

    def test_probe_missing_file_and_past_end_refuse(self):
        out = cse.probe_video("/definitely/not/a/file.mp4")
        self.assertFalse(out["ok"])
        self.assertIn("not found", out["reason"].lower())
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            self._write_clip(clip)
            out = cse.grab_video_frame(str(clip), 99.0,
                                       str(Path(tmp) / "t.jpg"))
            self.assertFalse(out["ok"])
            self.assertIn("past the end", out["reason"])


class TestVideoProbeNoCv2(unittest.TestCase):
    """The refusal path: without OpenCV the probe says so honestly.

    Runs only when cv2 is genuinely absent (the Qt venv / this box's
    system python); skipped where cv2 exists so the two classes never
    fight over the same behaviour.
    """
    @unittest.skipIf(_CV2, "cv2 present — refusal path not observable")
    def test_probe_refuses_without_opencv(self):
        out = cse.probe_video("/tmp/whatever.mp4")
        # The file does not exist either — the missing-file refusal
        # comes first, so use a real file to reach the cv2 refusal.
        with tempfile.TemporaryDirectory() as tmp:
            clip = Path(tmp) / "clip.mp4"
            clip.write_bytes(b"not a video")
            out = cse.probe_video(str(clip))
            self.assertFalse(out["ok"])
            self.assertIn("OpenCV", out["reason"])


if __name__ == "__main__":
    unittest.main()
