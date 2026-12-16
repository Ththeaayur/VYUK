"""Phase 15 fix-up — the voice-path proofs (plan §9, one per item).

Every test drives the real funnel (tools.execute), the way a voice
command does: no handler is called directly, no injectable is
passed at the funnel boundary. The only fakes are the seams the
production code already owns (the transcribe engine, the caption
fetch, a ladder rung) — the voice path itself is real, including
the confirm gate: a gated tool with no approval runs nothing.
"""

import json
import os
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from PIL import Image

import core.config as config
import core.confirm_gate as confirm_gate
from core import disk_index as di
from core import injection
from core import meeting
from core import pc_fixer as pf
from core import scheduled_agents as sa
from core import tool_receipts
from core import youtube_captions as yc
from core.brain.task_ledger import TaskLedger
from core.funnel.tool_classification import classify, classify_call
from core.funnel.tools_gate import _confirmation_args, _needs_confirmation
from core.funnel.tools_registry import tools
from core.memory import memory_files


def _call(name, args, approve=False):
    """One funnel call, the way a voice command makes it."""
    confirm_gate.clear_handler()
    if approve:
        confirm_gate.register_handler(lambda n, s: True)
    try:
        return tools.execute(name, dict(args))
    finally:
        confirm_gate.clear_handler()


def _result(payload):
    assert payload.get("status") == "success", payload
    return payload.get("result")


def _make_photo(path, exif_date=None):
    img = Image.new("RGB", (8, 8), color="red")
    if exif_date:
        exif = Image.Exif()
        exif[36867] = exif_date  # DateTimeOriginal
        img.save(path, exif=exif)
    else:
        img.save(path)


def _make_wav(path):
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x00" * 16000)


class TestVoiceMeetingSummary(unittest.TestCase):
    """15.3a — \"what happened in that meeting recording?\""""

    SEGMENTS = [
        {"start": 0.0, "end": 30.0,
         "text": "We agreed the quarterly roadmap ships in March."},
        {"start": 30.0, "end": 60.0,
         "text": "Priya will send the launch date by Friday."},
    ]

    def setUp(self):
        injection.clear_taint(force=True)
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir()
        self._orig_data_dir = meeting._DATA_DIR
        meeting._DATA_DIR = self.data_dir
        _make_wav(meeting._meeting_dir() / "standup.wav")
        self._transcribe = mock.patch.object(
            meeting, "_transcribe_wav_segments",
            return_value={"segments": list(self.SEGMENTS),
                          "text": "\n".join(s["text"] for s in self.SEGMENTS),
                          "engine": "faster-whisper", "error": None})
        self._transcribe.start()

    def tearDown(self):
        self._transcribe.stop()
        meeting._DATA_DIR = self._orig_data_dir
        self._tmp.cleanup()

    def test_voice_summarises_the_recording(self):
        self.assertFalse(_needs_confirmation(
            "summarise_meeting_recording", {"filename": "standup.wav"}))
        speech = _result(_call("summarise_meeting_recording",
                               {"filename": "standup.wav"}))
        self.assertIn("quarterly roadmap", speech)
        self.assertIn("From: ", speech)

    def test_voice_refuses_a_missing_recording(self):
        speech = _result(_call("summarise_meeting_recording",
                               {"filename": "nope.wav"}))
        self.assertIn("I couldn't summarise that", speech)
        self.assertIn("No recording named nope.wav", speech)


class TestVoiceYouTubeSummary(unittest.TestCase):
    """15.3b — \"summarize this YouTube video\" (captions leg)."""

    def setUp(self):
        injection.clear_taint(force=True)

    SEGMENTS = [
        {"start": 0.0, "end": 12.0,
         "text": "The quarterly roadmap ships in March and the launch date is set."},
    ]

    def _fake_fetch(self, video_ref, *, languages=("en",),
                    info_fn=None, download_fn=None):
        return {"ok": True, "video_id": "dQw4w9WgXcQ",
                "title": "Test video", "segments": list(self.SEGMENTS),
                "caption_kind": "manual", "language": "en"}

    def test_voice_summarises_from_captions(self):
        self.assertFalse(_needs_confirmation(
            "summarise_youtube_video",
            {"video_ref": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}))
        with mock.patch.object(yc, "fetch_youtube_captions",
                               side_effect=self._fake_fetch):
            speech = _result(_call(
                "summarise_youtube_video",
                {"video_ref": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}))
        self.assertIn("quarterly roadmap", speech)
        self.assertIn("From: ", speech)

    def test_voice_refuses_a_video_with_no_captions(self):
        with mock.patch.object(
                yc, "fetch_youtube_captions",
                return_value={"ok": False,
                              "reason": "this video has no captions I can read, and I can't download its audio yet — open it and I'll summarise what you play, or wait for the audio leg"}):
            speech = _result(_call(
                "summarise_youtube_video",
                {"video_ref": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"}))
        self.assertIn("I couldn't summarise that", speech)
        self.assertIn("no captions", speech)


class TestVoiceFixPc(unittest.TestCase):
    """15.2 — \"my WiFi isn't working\"."""

    def setUp(self):
        injection.clear_taint(force=True)
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir()
        self._orig_data_dir = config.DATA_DIR
        config.DATA_DIR = self.data_dir
        # The funnel's receipt store is one lazy global per process,
        # its path resolved at creation: reset it so this test's
        # turns write receipts under tmp, not the real data dir.
        tool_receipts.reset_default()
        self.calls = 0

        def fake_check():
            self.calls += 1
            if self.calls == 1:
                return {"ok": False, "measured": "no Wi-Fi signal"}
            return {"ok": True, "measured": "Wi-Fi connected"}

        self._rungs = mock.patch.object(
            pf, "default_wifi_rungs",
            return_value=[{"name": "fake wifi", "check": fake_check,
                           "fix": {"name": "fake wifi fix",
                                   "confirm_prompt": "Do the fake fix?",
                                   "run": lambda: {"ok": True,
                                                   "measured": "fake fix ran"}}}])
        self._rungs.start()

    def tearDown(self):
        self._rungs.stop()
        config.DATA_DIR = self._orig_data_dir
        tool_receipts.reset_default()
        self._tmp.cleanup()

    def test_gate_names_the_exact_fix(self):
        self.assertTrue(_needs_confirmation(
            "fix_pc", {"symptom": "wifi"}))
        view = _confirmation_args("fix_pc", {"symptom": "wifi"})
        self.assertEqual(view["fixes"], ["Do the fake fix?"])

    def test_voice_fix_runs_with_approval(self):
        speech = _result(_call("fix_pc", {"symptom": "wifi"},
                               approve=True))
        self.assertIn("Fixed: fake wifi fix", speech)
        self.assertIn("no Wi-Fi signal", speech)
        self.assertIn("Wi-Fi connected", speech)
        self.assertEqual(self.calls, 2)  # check, then re-check

    def test_voice_fix_runs_nothing_without_approval(self):
        payload = _call("fix_pc", {"symptom": "wifi"})
        self.assertEqual(payload.get("kind"), "not_confirmed")
        self.assertEqual(self.calls, 0)

    def test_voice_refuses_an_unknown_symptom(self):
        speech = _result(_call("fix_pc", {"symptom": "teleport"},
                               approve=True))
        self.assertIn("don't know that symptom", speech)


class TestVoiceAwayJob(unittest.TestCase):
    """15.1 — \"while I'm away, tidy my Downloads...\" (one step here:
    the voice path is the creation + the report read-back)."""

    STEPS = [{"tool": "speak_text", "args": {"text": "tidy done"}}]

    def setUp(self):
        injection.clear_taint(force=True)
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir()
        self._orig_data_dir = config.DATA_DIR
        self._orig_sa_data_dir = sa._DATA_DIR
        config.DATA_DIR = self.data_dir
        sa._DATA_DIR = self.data_dir
        # As in TestVoiceFixPc: the funnel's receipt store is one
        # lazy global per process — reset it so this test's turns
        # write receipts under tmp, not the real data dir.
        tool_receipts.reset_default()

    def tearDown(self):
        sa._DATA_DIR = self._orig_sa_data_dir
        config.DATA_DIR = self._orig_data_dir
        tool_receipts.reset_default()
        self._tmp.cleanup()

    def _create_args(self):
        return {"action": "create_away_job", "job_id": "tidy-downloads",
                "name": "Tidy downloads", "steps": list(self.STEPS)}

    def test_create_gates_and_shows_the_full_step_list(self):
        self.assertTrue(_needs_confirmation(
            "scheduled_agents", self._create_args()))
        view = _confirmation_args("scheduled_agents", self._create_args())
        self.assertEqual(view["job"], "tidy-downloads")
        self.assertIn("speak_text", view["steps"])

    def test_voice_creates_the_job(self):
        result = _result(_call("scheduled_agents", self._create_args(),
                               approve=True))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["job_id"], "tidy-downloads")
        self.assertIsNotNone(TaskLedger().get(result["task_id"]))

    def test_voice_create_runs_nothing_without_approval(self):
        payload = _call("scheduled_agents", self._create_args())
        self.assertEqual(payload.get("kind"), "not_confirmed")
        self.assertEqual(TaskLedger().all_records(), [])

    def test_voice_reads_the_report_back(self):
        result = _result(_call("scheduled_agents", self._create_args(),
                               approve=True))
        report = sa.build_away_report_for_steps(
            "tidy-downloads", list(self.STEPS),
            [{"step": 0, "tool": "speak_text", "label": "speak_text",
              "status": "success", "verified_how": "the tool reported success",
              "kind": "speak", "reason": "", "what": "tidy done",
              "what_to_say": "tidy done"}],
            status="done", started_at="2026-12-05T00:00:00",
            finished_at="2026-12-05T00:01:00",
            ledger_task_id=result["task_id"])
        sa.save_away_report(report, data_dir=self.data_dir)
        self.assertFalse(_needs_confirmation(
            "scheduled_agents",
            {"action": "away_report", "job_id": "tidy-downloads"}))
        out = _result(_call("scheduled_agents",
                            {"action": "away_report",
                             "job_id": "tidy-downloads"}))
        self.assertTrue(out["ok"], out)
        self.assertIn("tidy-downloads", out["speech"])
        self.assertIn("finished the job", out["speech"])

    def test_voice_report_with_no_report_yet_says_so(self):
        out = _result(_call("scheduled_agents",
                            {"action": "away_report",
                             "job_id": "tidy-downloads"}))
        self.assertFalse(out["ok"])
        self.assertIn("no away report", out["reason"])


class TestVoicePhotoBirthday(unittest.TestCase):
    """15.4 — \"find the photo from dad's birthday\" (no injectables:
    real photos indexed, real facts in the file store)."""

    def setUp(self):
        injection.clear_taint(force=True)
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir()
        self.photos_dir = Path(self._tmp.name) / "photos"
        self.photos_dir.mkdir()
        self.memories_dir = Path(self._tmp.name) / "memories"
        self.memories_dir.mkdir()
        self._orig_di_data_dir = di.DATA_DIR
        di.DATA_DIR = self.data_dir
        self._orig_memories_env = os.environ.get("VYUK_MEMORIES_DIR")
        os.environ["VYUK_MEMORIES_DIR"] = str(self.memories_dir)
        _make_photo(self.photos_dir / "IMG_2041.jpg",
                    "2025:03:12 19:04:00")
        _make_photo(self.photos_dir / "birthday_cake.jpg",
                    "2025:03:14 12:00:00")
        _make_photo(self.photos_dir / "IMG_3000.jpg")
        di.index_photos(str(self.photos_dir))
        di._save_roots([str(self.photos_dir)])
        memory_files.write_fact(
            {"category": "people", "key": "Dad", "kind": "person",
             "value": "Dad — father\nLoves cricket"})
        memory_files.write_fact(
            {"category": "people", "key": "Dad birthday",
             "value": "Dad's birthday is 12 March"})

    def tearDown(self):
        if self._orig_memories_env is None:
            os.environ.pop("VYUK_MEMORIES_DIR", None)
        else:
            os.environ["VYUK_MEMORIES_DIR"] = self._orig_memories_env
        di.DATA_DIR = self._orig_di_data_dir
        self._tmp.cleanup()

    def test_voice_finds_dads_birthday_photo(self):
        self.assertFalse(_needs_confirmation(
            "ask_about_file",
            {"question": "find the photo from dad's birthday"}))
        answer = _result(_call(
            "ask_about_file",
            {"question": "find the photo from dad's birthday"}))
        self.assertIn("IMG_2041.jpg", answer)
        self.assertIn("12 March 2025", answer)
        self.assertIn("Why it matched", answer)
        self.assertIn("EXIF date", answer)


class TestVoiceIndexPhotos(unittest.TestCase):
    """15.4 (audit 2) — the index itself must be buildable by voice.

    The first audit's photo-find PASS was search-only: the test
    pre-built the index by calling di.index_photos directly, but
    index_photos had zero production callers and no funnel tool —
    on a fresh machine 'find the photo from dad's birthday'
    answered 'No photos are indexed yet' with no voice way to fix
    it. These tests drive the index_photos funnel tool, then the
    find, end to end.
    """

    def setUp(self):
        injection.clear_taint(force=True)
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name) / "data"
        self.data_dir.mkdir()
        self.photos_dir = Path(self._tmp.name) / "photos"
        self.photos_dir.mkdir()
        self.memories_dir = Path(self._tmp.name) / "memories"
        self.memories_dir.mkdir()
        self._orig_di_data_dir = di.DATA_DIR
        di.DATA_DIR = self.data_dir
        self._orig_memories_env = os.environ.get("VYUK_MEMORIES_DIR")
        os.environ["VYUK_MEMORIES_DIR"] = str(self.memories_dir)
        # Same receipt-store reset as the other DATA_DIR-patching
        # voice classes: the funnel's receipt store is one lazy
        # global per process, its path resolved at creation.
        tool_receipts.reset_default()
        _make_photo(self.photos_dir / "IMG_2041.jpg",
                    "2025:03:12 19:04:00")
        _make_photo(self.photos_dir / "birthday_cake.jpg",
                    "2025:03:14 12:00:00")
        _make_photo(self.photos_dir / "IMG_3000.jpg")
        memory_files.write_fact(
            {"category": "people", "key": "Dad", "kind": "person",
             "value": "Dad — father\nLoves cricket"})
        memory_files.write_fact(
            {"category": "people", "key": "Dad birthday",
             "value": "Dad's birthday is 12 March"})

    def tearDown(self):
        if self._orig_memories_env is None:
            os.environ.pop("VYUK_MEMORIES_DIR", None)
        else:
            os.environ["VYUK_MEMORIES_DIR"] = self._orig_memories_env
        di.DATA_DIR = self._orig_di_data_dir
        tool_receipts.reset_default()
        self._tmp.cleanup()

    def test_voice_builds_index_then_finds_photo(self):
        # The tool itself is free by design (no static gate) — the
        # same class as index_files. In this test process the
        # session-provenance lock gates every state-changing tool
        # (no user-started session), so the funnel call runs with
        # approve=True — the stand-in for a real user-started voice
        # session, where the lock is off and the tool runs unasked.
        # Parity: it gates exactly where index_files gates, no more.
        self.assertEqual(classify("index_photos"), "free")
        self.assertFalse(classify_call(
            "index_photos",
            {"folders": str(self.photos_dir)}).needs_confirmation)
        self.assertEqual(
            _needs_confirmation("index_photos",
                                {"folders": str(self.photos_dir)}),
            _needs_confirmation("index_files",
                                {"folders": str(self.photos_dir)}))
        report = _result(_call(
            "index_photos", {"folders": str(self.photos_dir)},
            approve=True))
        self.assertIn("Photo index: 3 photo(s)", report)
        self.assertIn("3 new", report)
        answer = _result(_call(
            "ask_about_file",
            {"question": "find the photo from dad's birthday"}))
        self.assertIn("IMG_2041.jpg", answer)
        self.assertIn("12 March 2025", answer)

    def test_voice_refresh_without_folders_reuses_roots(self):
        _result(_call("index_photos",
                      {"folders": str(self.photos_dir)}, approve=True))
        # The bare 'index my photos' — the phrase forget_photos
        # promises — refreshes the remembered roots, no folders.
        report = _result(_call("index_photos", {}, approve=True))
        self.assertIn("Photo index: 3 photo(s)", report)
        self.assertIn("3 unchanged", report)

    def test_voice_index_with_no_folders_and_no_roots_asks(self):
        report = _result(_call("index_photos", {}, approve=True))
        self.assertIn("which folder holds your photos", report)


if __name__ == "__main__":
    unittest.main()
