"""Phase 20 voice tools — handler tests (video §2, photos §3,
YouTube §4).

Handlers are called directly with a fake describe seam injected
via core.phase20_tools._PHASE20_INJECT (the Phase 17 pattern);
photo ops run on real Pillow images in a temp dir; the YouTube
API leg is tested through the Studio plan (no service, no scope)
and the honest no-service refusal, since the live service needs
Google credentials.
"""

import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from PIL import Image  # noqa: E402

from core import phase20_tools as p20  # noqa: E402


def _image(path, size=(100, 80), colour=(200, 30, 40)):
    img = Image.new("RGB", size, colour)
    img.save(str(path))
    return str(path)


def _segs(*spans):
    return json.dumps([{"start": s, "end": e, "text": "words %d" % i}
                       for i, (s, e) in enumerate(spans)])


class _ToolsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        self._saved_inject = dict(p20._PHASE20_INJECT)
        p20._PHASE20_INJECT.clear()

    def tearDown(self):
        p20._PHASE20_INJECT.clear()
        p20._PHASE20_INJECT.update(self._saved_inject)
        self.tmp.cleanup()

    def _out(self, result):
        return json.loads(result)


class TestVideoProbeHandler(_ToolsBase):
    def test_missing_file_is_an_honest_refusal(self):
        out = self._out(p20.video_probe_handler(
            os.path.join(self.dir, "nope.mp4")))
        self.assertFalse(out["ok"])
        self.assertIn("File not found", out["message"])


class TestVideoSilenceCutHandler(_ToolsBase):
    def test_cut_list_written_and_reparsed(self):
        clip = os.path.join(self.dir, "talk.mp4")
        job = os.path.join(self.dir, "job")
        out = self._out(p20.video_silence_cut_handler(
            _segs((0, 5), (8, 12), (13, 20)), clip, job_dir=job))
        self.assertTrue(out["ok"], out)
        self.assertEqual(len(out["removed_gaps"]), 1)
        self.assertAlmostEqual(out["removed_s"], 3.0, places=1)
        otio = json.loads(open(out["otio_path"]).read())
        self.assertEqual(len(otio["tracks"][0]["children"]), 2)
        self.assertTrue(os.path.exists(out["job_record"]))
        record = json.loads(open(out["job_record"]).read())
        self.assertEqual(record["editor"], "resolve-free")

    def test_bad_segments_json_refused(self):
        out = self._out(p20.video_silence_cut_handler(
            "not json", os.path.join(self.dir, "x.mp4")))
        self.assertFalse(out["ok"])
        self.assertIn("must be JSON", out["message"])


class TestVideoCutTimelineHandler(_ToolsBase):
    def test_timeline_written_and_reparsed(self):
        job = os.path.join(self.dir, "job")
        ranges = json.dumps([{"source": os.path.join(self.dir, "a.mp4"),
                              "start": 0, "end": 4},
                             {"source": os.path.join(self.dir, "b.mp4"),
                              "start": 10, "end": 13}])
        out = self._out(p20.video_cut_timeline_handler(
            "my-cut", ranges, job_dir=job))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["clip_count"], 2)
        self.assertAlmostEqual(out["total_s"], 7.0)
        otio = json.loads(open(out["otio_path"]).read())
        self.assertEqual(len(otio["tracks"][0]["children"]), 2)

    def test_bad_range_refused(self):
        out = self._out(p20.video_cut_timeline_handler(
            "bad", json.dumps([{"source": "a.mp4", "start": 5, "end": 2}])))
        self.assertFalse(out["ok"])


class TestVideoCaptionsHandler(_ToolsBase):
    def test_srt_sidecar_verified_by_reread(self):
        video = os.path.join(self.dir, "talk.mp4")
        out = self._out(p20.video_captions_handler(
            _segs((0, 2.5), (3, 5)), video_path=video))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["cue_count"], 2)
        self.assertEqual(out["path"], os.path.join(self.dir, "talk.srt"))
        text = open(out["path"]).read()
        self.assertIn("00:00:00,000 --> 00:00:02,500", text)

    def test_vtt_sidecar(self):
        out = self._out(p20.video_captions_handler(
            _segs((0, 2.5), (3, 5)), format="vtt",
            output=os.path.join(self.dir, "caps.vtt")))
        self.assertTrue(out["ok"], out)
        self.assertTrue(open(out["path"]).read().startswith("WEBVTT"))

    def test_unknown_format_refused(self):
        out = self._out(p20.video_captions_handler(
            _segs((0, 1)), format="ass"))
        self.assertFalse(out["ok"])

    def test_no_output_destination_refused(self):
        out = self._out(p20.video_captions_handler(_segs((0, 1))))
        self.assertFalse(out["ok"])


class TestEnhancePhotoHandler(_ToolsBase):
    def test_manual_factors_write_and_verify(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        out = self._out(p20.enhance_photo_handler(
            src, brightness=1.2, contrast=1.1))
        self.assertTrue(out["ok"], out)
        self.assertTrue(os.path.exists(out["path"]))
        self.assertEqual(out["size"], [100, 80])
        self.assertFalse(os.path.exists(src.replace(".png", "")))

    def test_no_factor_is_a_question(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        out = self._out(p20.enhance_photo_handler(src))
        self.assertFalse(out["ok"])
        self.assertIn("Say what to change", out["message"])
        self.assertFalse(os.path.exists(
            os.path.join(self.dir, "pic_adjusted.png")))

    def test_auto_judge_too_dark_applies_brightness(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        p20._PHASE20_INJECT["describe"] = lambda b, q: {
            "ok": True, "text": "The photo is too dark.",
            "rung": "local-vlm"}
        out = self._out(p20.enhance_photo_handler(src, auto=True))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["factors"], {"brightness": 1.3})
        self.assertIn("second look", out["message"])

    def test_auto_judge_looks_fine_writes_nothing(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        p20._PHASE20_INJECT["describe"] = lambda b, q: {
            "ok": True, "text": "It already looks fine.",
            "rung": "local-vlm"}
        out = self._out(p20.enhance_photo_handler(src, auto=True))
        self.assertTrue(out["ok"])
        self.assertFalse(out["written"])
        self.assertFalse(os.path.exists(
            os.path.join(self.dir, "pic_adjusted.png")))

    def test_auto_no_vision_is_a_question_not_a_guess(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        p20._PHASE20_INJECT["describe"] = lambda b, q: {
            "ok": False, "reason": "vision model missing",
            "rung": "cannot-tell"}
        out = self._out(p20.enhance_photo_handler(src, auto=True))
        self.assertFalse(out["ok"])
        self.assertIn("brighter, or more contrast", out["message"])
        self.assertFalse(os.path.exists(
            os.path.join(self.dir, "pic_adjusted.png")))


class TestRedEyeFixHandler(_ToolsBase):
    def test_red_pixels_fixed_and_verified(self):
        src = os.path.join(self.dir, "eyes.png")
        img = Image.new("RGB", (50, 50), (20, 20, 20))
        for x in range(10, 20):
            for y in range(10, 20):
                img.putpixel((x, y), (220, 30, 25))
        img.save(src)
        out = self._out(p20.red_eye_fix_handler(src))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["size"], [50, 50])
        fixed = Image.open(out["path"])
        self.assertNotEqual(fixed.getpixel((15, 15)), (220, 30, 25))

    def test_no_red_eye_writes_nothing(self):
        src = _image(os.path.join(self.dir, "pic.png"),
                     colour=(30, 120, 200))
        out = self._out(p20.red_eye_fix_handler(src))
        self.assertFalse(out["ok"])
        self.assertIn("No red-eye", out["message"])
        self.assertFalse(os.path.exists(
            os.path.join(self.dir, "pic_redeye.png")))


class TestRemoveObjectHandler(_ToolsBase):
    def test_box_required(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        out = self._out(p20.remove_object_handler(src, box=""))
        self.assertFalse(out["ok"])
        self.assertIn("Give the box", out["message"])

    def test_bad_box_json_refused(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        out = self._out(p20.remove_object_handler(src, box="nope"))
        self.assertFalse(out["ok"])
        self.assertIn("must be JSON", out["message"])


class TestCropToSubjectHandler(_ToolsBase):
    def test_box_cropped_with_margin_and_verified(self):
        src = _image(os.path.join(self.dir, "pic.png"), size=(1000, 500))
        p20._PHASE20_INJECT["describe"] = lambda b, q: {
            "ok": True, "text": "[100, 100, 500, 400]",
            "rung": "local-vlm"}
        out = self._out(p20.crop_to_subject_handler(src, subject="dog"))
        self.assertTrue(out["ok"], out)
        # 1000x500 image, box [100,100,500,400] -> pixels (100,50,500,200)
        # +5% margin (50,25) -> (50,25,550,225) = 500x200.
        self.assertEqual(out["size"], [500, 200])
        self.assertTrue(os.path.exists(src))

    def test_hedged_answer_is_a_question(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        p20._PHASE20_INJECT["describe"] = lambda b, q: {
            "ok": True, "text": "It seems the dog is around [100, 100, 500, 400].",
            "rung": "local-vlm"}
        out = self._out(p20.crop_to_subject_handler(src, subject="dog"))
        self.assertFalse(out["ok"])
        self.assertIn("hedged", out["message"])
        self.assertFalse(os.path.exists(
            os.path.join(self.dir, "pic_cropped.png")))

    def test_no_box_is_a_question(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        p20._PHASE20_INJECT["describe"] = lambda b, q: {
            "ok": True, "text": "There is no dog in this photo.",
            "rung": "local-vlm"}
        out = self._out(p20.crop_to_subject_handler(src, subject="dog"))
        self.assertFalse(out["ok"])
        self.assertFalse(os.path.exists(
            os.path.join(self.dir, "pic_cropped.png")))

    def test_no_vision_is_a_question(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        p20._PHASE20_INJECT["describe"] = lambda b, q: {
            "ok": False, "reason": "no model", "rung": "cannot-tell"}
        out = self._out(p20.crop_to_subject_handler(src, subject="dog"))
        self.assertFalse(out["ok"])
        self.assertIn("crop it in words", out["message"])


class TestStraightenPhotoHandler(_ToolsBase):
    def test_angle_applied(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        p20._PHASE20_INJECT["describe"] = lambda b, q: {
            "ok": True, "text": "3.0", "rung": "local-vlm"}
        out = self._out(p20.straighten_photo_handler(src))
        self.assertTrue(out["ok"], out)
        self.assertAlmostEqual(out["angle_deg"], 3.0)
        self.assertTrue(os.path.exists(out["path"]))

    def test_level_photo_writes_nothing(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        p20._PHASE20_INJECT["describe"] = lambda b, q: {
            "ok": True, "text": "0.2", "rung": "local-vlm"}
        out = self._out(p20.straighten_photo_handler(src))
        self.assertTrue(out["ok"])
        self.assertFalse(out["written"])
        self.assertFalse(os.path.exists(
            os.path.join(self.dir, "pic_rotated.png")))

    def test_huge_angle_refused(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        p20._PHASE20_INJECT["describe"] = lambda b, q: {
            "ok": True, "text": "80", "rung": "local-vlm"}
        out = self._out(p20.straighten_photo_handler(src))
        self.assertFalse(out["ok"])
        self.assertIn("too large", out["message"])

    def test_no_number_is_a_question(self):
        src = _image(os.path.join(self.dir, "pic.png"))
        p20._PHASE20_INJECT["describe"] = lambda b, q: {
            "ok": True, "text": "The horizon looks tilted.",
            "rung": "local-vlm"}
        out = self._out(p20.straighten_photo_handler(src))
        self.assertFalse(out["ok"])
        self.assertIn("no number", out["message"])


class TestYoutubeStatusHandler(_ToolsBase):
    def test_status_reads(self):
        out = self._out(p20.youtube_upload_status_handler())
        self.assertTrue(out["ok"])
        self.assertEqual(out["quota_total"], 10000)
        self.assertEqual(out["insert_cost"], 1600)
        self.assertIn("Not signed in", out["message"])


class TestUploadYoutubeVideoHandler(_ToolsBase):
    def test_privacy_required(self):
        out = self._out(p20.upload_youtube_video_handler(
            file="x.mp4", title="T", privacy=""))
        self.assertFalse(out["ok"])
        self.assertIn("bare 'yes'", out["message"])

    def test_studio_method_returns_the_plan(self):
        video = os.path.join(self.dir, "clip.mp4")
        open(video, "wb").write(b"fake")
        # The show card is confirmed first by design (the Studio
        # Publish click is the confirm-gated act); the plan comes
        # after the yes.
        p20._PHASE20_INJECT["confirm"] = lambda card: True
        out = self._out(p20.upload_youtube_video_handler(
            file=video, title="T", privacy="unlisted",
            method="studio"))
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["method"], "studio")
        self.assertTrue(len(out["plan"]) >= 8)

    def test_api_without_service_is_an_honest_refusal(self):
        video = os.path.join(self.dir, "clip.mp4")
        open(video, "wb").write(b"fake")
        p20._PHASE20_INJECT["confirm"] = lambda card: True
        out = self._out(p20.upload_youtube_video_handler(
            file=video, title="T", privacy="unlisted"))
        self.assertFalse(out["ok"])
        self.assertIn("Not signed in", out["message"])


class TestRegisterAll(_ToolsBase):
    def test_eleven_tools_register(self):
        from core.funnel.tools_registry import tools

        before = {d["name"] for d in tools.get_declarations()}
        p20.register_all(tools)
        names = {d["name"] for d in tools.get_declarations()}
        expected = {"video_probe", "video_silence_cut",
                    "video_cut_timeline", "video_captions",
                    "enhance_photo", "red_eye_fix", "remove_object",
                    "crop_to_subject", "straighten_photo",
                    "youtube_upload_status", "upload_youtube_video"}
        self.assertTrue(expected <= names)
        # Restore the registry to its pre-test state.
        for name in expected:
            if name not in before:
                tools._tools.pop(name, None)


if __name__ == "__main__":
    unittest.main()
