"""Wave 3d voice-path proofs (wiring-fix plan §3, rows W-75–W-87).

Every test drives the real funnel (tools.execute), the way a voice
command does: no handler is called directly, no injectable is
passed at the funnel boundary. The only fakes are the seams the
production code already owns (the transcribe engine, the YouTube
service, the pc2pc client, the reflex capture/actuator, the
describe seam) — the voice path itself is real, including the
confirm gate: a gated tool with no approval runs nothing.

Row map:
  W-75  timeline compaction + retention answer   (ask_timeline)
  W-76  shutdown / day-boundary session flush    (ask_timeline)
  W-77  explored adapters graduate on task completion (explore_app
        + record_task_lesson)
  W-78  forget a preference by voice + B-17-8 one-prompt ask
        (forget_preference, ask_preference)
  W-79  offline_brain_race says plainly no race is possible
  W-80  transcribe a video + the video_edit proof chain
        (transcribe_video, run_proof_chain)
  W-81  enable YouTube upload by voice
  W-82  Studio edits / channel list by voice
        (edit_youtube_video, list_youtube_uploads,
        delete_youtube_video, enable_youtube_studio)
  W-84  describe the saved remote screen by voice
        (describe_remote_screen, remote_control screen)
  W-86  mastery round against a boss table + ledger survives
        restart (mastery_round, mastery_review)
  W-87  the shippable adapting clicker opens by voice
        (reflex_game clicker)
"""

import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import numpy as np

import core.config as config
import core.confirm_gate as confirm_gate
from core import senses_log as _sl
from core import injection
from core.funnel.tools_registry import tools
from core.memory import memory_files as _mf
from core.memory.playbook_store import PlaybookStore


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


def _json(payload):
    text = _result(payload)
    if isinstance(text, str):
        start = text.find("{")
        end = text.rfind("}")
        if start > 0 and end > start:
            text = text[start:end + 1]
    return json.loads(text)


class _TmpData(unittest.TestCase):
    """A temp DATA_DIR (core.config patch) shared by the rows
    whose handlers read the real data dir."""

    def setUp(self):
        injection.clear_taint(force=True)
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        # A Path, not a str: modules imported lazily after this
        # patch do DATA_DIR / "models" at import time, and a str
        # breaks them (a str patch is what test_phase16_timeline
        # uses, but only its already-imported modules read it).
        self._cfg = mock.patch("core.config.DATA_DIR",
                               self.data_dir)
        self._cfg.start()
        _sl.reset_session_state()

    def tearDown(self):
        _sl.reset_session_state()
        self._cfg.stop()
        self._tmp.cleanup()


# ---------------------------------------------------------------------------
# W-75 / W-76 — timeline compaction + the final session
# ---------------------------------------------------------------------------

class TimelineRowsTests(_TmpData):
    def _opt_in(self):
        _sl.set_timeline_opt_in(True, data_dir=self.data_dir)

    def test_w75_retention_answer(self):
        """'How much history do you keep?' -> '90 days'."""
        self._opt_in()
        result = _result(_call("ask_timeline", {
            "query": "How much history do you keep?"}))
        self.assertIn("90 days", result)

    def test_w75_compact_runs_once_a_day(self):
        old = datetime(2026, 8, 1, 10, 0)
        new = datetime(2026, 12, 1, 10, 0)
        _sl.append_timeline_event(
            "app_session", "old", ts=old, app="old.exe",
            duration_s=600, data_dir=self.data_dir)
        _sl.append_timeline_event(
            "app_session", "new", ts=new, app="new.exe",
            duration_s=600, data_dir=self.data_dir)
        first = _sl.maybe_compact_timeline(
            now=datetime(2026, 12, 5, 12, 0),
            data_dir=self.data_dir)
        self.assertTrue(first["compacted"])
        self.assertEqual(first["dropped"], 1)
        self.assertEqual(first["kept"], 1)
        # Same day again: the guard makes it a no-op.
        second = _sl.maybe_compact_timeline(
            now=datetime(2026, 12, 5, 18, 0),
            data_dir=self.data_dir)
        self.assertFalse(second["compacted"])
        # Next day: it runs again (nothing left to drop).
        third = _sl.maybe_compact_timeline(
            now=datetime(2026, 12, 6, 9, 0),
            data_dir=self.data_dir)
        self.assertTrue(third["compacted"])
        self.assertEqual(third["dropped"], 0)

    def test_w76_final_session_lands_via_flush(self):
        """Work until shutdown, flush, next start asks — the
        final session is there."""
        self._opt_in()
        now = datetime.now()
        _sl.record_foreground("notepad.exe", now=now,
                              data_dir=self.data_dir)
        # The shutdown path (MainWindow closeEvent).
        _sl.flush_session(now=now + timedelta(minutes=30),
                          data_dir=self.data_dir)
        result = _result(_call("ask_timeline", {
            "query": "What was I working on today?"}))
        self.assertIn("notepad", result.lower())

    def test_w76_day_boundary_closes_the_session(self):
        self._opt_in()
        yesterday = datetime.now() - timedelta(days=1)
        evening = yesterday.replace(hour=22, minute=0, second=0,
                                    microsecond=0)
        # Three sightings 4 minutes apart (inside the 20-minute
        # idle gap, so they are one session, 8 minutes long).
        for minutes in (0, 4, 8):
            _sl.record_foreground(
                "evening.exe", now=evening + timedelta(minutes=minutes),
                data_dir=self.data_dir)
        _sl.record_foreground(
            "morning.exe",
            now=datetime.now().replace(hour=0, minute=30, second=0,
                                       microsecond=0),
            data_dir=self.data_dir)
        rows = _sl.read_timeline(yesterday.date(), yesterday.date(),
                                 data_dir=self.data_dir)
        self.assertTrue(any(r.get("app") == "evening.exe"
                            for r in rows), rows)


# ---------------------------------------------------------------------------
# W-77 — explored adapters graduate on verified task completion
# ---------------------------------------------------------------------------

class AdapterGraduationTests(_TmpData):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        from core.desktop import app_adapters as _aa
        from core.brain import task_learning as _tl
        from core.phase17_tools import _PHASE17_INJECT

        self._aa = _aa
        self._tl = _tl
        self._inject = _PHASE17_INJECT
        self._saved_inject = dict(_PHASE17_INJECT)
        self._book = PlaybookStore(self.data_dir / "playbooks.json")
        _aa.reset_registry()

    def tearDown(self):
        from tests.test_phase17_newapp import (
            _restore_shipped_adapters)

        self._inject.clear()
        self._inject.update(self._saved_inject)
        self._aa.reset_registry()
        _restore_shipped_adapters()
        super().tearDown()

    def _register_notes(self):
        return self._aa.register_explored(
            app_id="wave3d-notes",
            identity_signatures=[{"proc": "wave3d-notes.exe"}],
            vocabulary={"new note": {"kind": "action",
                                     "name": "new note"}},
            safe_actions=["action:new note"], confirm_actions=[])

    def test_w77_two_verified_sessions_graduate(self):
        """Explore (session 1) + complete a task in the app
        (session 2) -> the adapter shows PROVEN."""
        self._register_notes()

        def _explore(foreground, task):
            # explore_app's session-1 count, in the fake.
            self._aa.note_adapter_session("wave3d-notes", True)
            return {"ok": True, "app_id": "wave3d-notes",
                    "vocabulary": ["new note"],
                    "verified_sessions": 1, "graduated": False,
                    "announcement": "Mapped wave3d-notes: "
                                    "1 verified control."}

        self._inject["explore"] = {
            "foreground_fn": lambda: {"proc": "wave3d-notes.exe"},
            "explore_fn": _explore}
        explored = _json(_call("explore_app", {
            "task": "open a new note",
            "app": "wave3d-notes"}, approve=True))
        self.assertTrue(explored["ok"], explored)
        self.assertEqual(explored["verified_sessions"], 1)
        self.assertFalse(explored["graduated"])
        # The task-completion path (the production caller):
        # a verified completed task notes the second session.
        result = self._tl.record_task_lesson(
            self._book, name="open a new note",
            steps=[{"tool": "open_app", "args": {"app": "wave3d-notes"},
                    "description": "open wave3d-notes"}],
            outcome="completed", goal_verdict={"verdict": "met"},
            proof_job_id="task:wave3d-notes-1",
            app_id="wave3d-notes")
        noted = result.get("adapter_noted") or {}
        self.assertTrue(noted.get("noted"), result)
        adapter = self._aa.get_adapter("wave3d-notes")
        self.assertEqual(adapter["verified_sessions"], 2)
        self.assertTrue(adapter["graduated"])


# ---------------------------------------------------------------------------
# W-78 + B-17-8 — forget a preference by voice; one prompt to ask
# ---------------------------------------------------------------------------

class ForgetPreferenceTests(_TmpData):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        from core.memory import learning as _learn

        self._learn = _learn
        self._orig_store = _learn.memory_store
        from core.memory.memory import MemoryStore

        _learn.memory_store = MemoryStore(
            self.data_dir / "assistant.db")
        _mf.set_memories_dir(self.data_dir / "memories")
        self._orig_feed = os.environ.get("VYUK_LEARNING_FEED_DIR")
        os.environ["VYUK_LEARNING_FEED_DIR"] = str(
            self.data_dir / "feed")

    def tearDown(self):
        self._learn.memory_store = self._orig_store
        _mf.set_memories_dir(None)
        if self._orig_feed is None:
            os.environ.pop("VYUK_LEARNING_FEED_DIR", None)
        else:
            os.environ["VYUK_LEARNING_FEED_DIR"] = self._orig_feed
        super().tearDown()

    def test_w78_forget_preference_by_voice(self):
        """'Forget how I like my morning notes' -> 'Forgotten.'"""
        recorded = self._learn.record_preference(
            "I prefer Word over Notepad for morning notes.")
        self.assertTrue(recorded["recorded"], recorded)
        result = _result(_call("forget_preference", {
            "task": "morning notes"}, approve=True))
        self.assertIn("Forgotten", result)
        prefs = self._learn.get_preferences()
        self.assertFalse(
            any("morning notes" in str(p.get("task") or "")
                for p in prefs), prefs)

    def test_w78_forget_nothing_to_forget(self):
        result = _result(_call("forget_preference", {
            "task": "morning notes"}, approve=True))
        self.assertIn("nothing", result.lower())

    def test_b178_ask_preference_is_one_prompt(self):
        """B-17-8: in a user-started voice session (the production
        state — the session-provenance lock is off there), with
        NO confirm handler registered, the funnel must NOT block
        ask_preference as 'run this tool?' — the question itself
        is the confirmation, so the call reaches the handler and
        the only prompt is the question."""
        from core.funnel.tools_gate import (
            _needs_confirmation, set_session_provenance)

        try:
            set_session_provenance("user")
            self.assertFalse(_needs_confirmation(
                "ask_preference", {"task": "which editor",
                                   "options": "Word, Notepad"}))
            payload = _call("ask_preference", {
                "task": "which editor for morning notes",
                "options": "Word, Notepad"})
            # Not not_confirmed: the funnel let it through.
            self.assertEqual(payload.get("status"), "success", payload)
            result = _result(payload)
            self.assertIn("The question was:", result)
        finally:
            set_session_provenance("unknown")

    def test_b178_lock_still_gates_without_a_user_session(self):
        """The exemption sits AFTER the provenance overlay: in
        a session that was not user-started, the lock still
        gates ask_preference — the collapse to one prompt does
        not punch through it."""
        from core.funnel.tools_gate import _needs_confirmation

        self.assertTrue(_needs_confirmation(
            "ask_preference", {"task": "which editor",
                               "options": "Word, Notepad"}))


# ---------------------------------------------------------------------------
# W-79 — the offline race says plainly no race is possible
# ---------------------------------------------------------------------------

class OfflineRaceTests(unittest.TestCase):
    def test_w79_race_is_honest_no_data(self):
        # The voice path: the funnel truncates long results by
        # design (~4k chars), so the spoken report is asserted
        # as text — it starts with the plain NO-DATA message.
        result = _result(_call("offline_brain_race", {},
                               approve=True))
        self.assertIn("No race is possible from this tool", result)
        # The full structured report (the table the funnel
        # truncates) parses and says NO-DATA with no engine
        # supplied — checked at the handler, since the funnel
        # never delivers the whole JSON to a caller.
        import json as _json_mod

        from core.phase17_tools import offline_brain_race_handler

        full = _json_mod.loads(offline_brain_race_handler())
        self.assertTrue(full["ok"], full)
        self.assertEqual(full.get("verdict"), "NO-DATA")
        self.assertEqual(full.get("engines_supplied"), [])


# ---------------------------------------------------------------------------
# W-80 — transcribe a video + the video_edit proof chain
# ---------------------------------------------------------------------------

class TranscribeVideoTests(_TmpData):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        from core import meeting as _meeting

        self._meeting = _meeting
        self._saved_fn = _meeting._VIDEO_TRANSCRIBE_FN
        _meeting._VIDEO_TRANSCRIBE_FN = lambda path: {
            "ok": True, "engine": "fake-whisper",
            "segments": [
                {"start": 0.0, "end": 10.0, "text": "hello"},
                {"start": 15.0, "end": 25.0, "text": "world"}]}

    def tearDown(self):
        self._meeting._VIDEO_TRANSCRIBE_FN = self._saved_fn
        super().tearDown()

    def test_w80_transcribe_video_by_voice(self):
        """The transcript VYUK made itself, from the video file."""
        clip = self.data_dir / "talk.mp4"
        clip.write_bytes(b"")
        result = _json(_call("transcribe_video", {
            "video_path": str(clip)}))
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["segments"]), 2)
        self.assertIn("Transcribed talk.mp4", result["message"])
        spoken = " ".join(s["text"] for s in result["segments"])
        self.assertIn("hello", spoken)
        self.assertIn("world", spoken)

    def test_w80_transcribe_rejects_non_video(self):
        # The file must exist first: a missing file refuses as
        # 'no file', the extension refusal needs a real .wav.
        (self.data_dir / "notes.wav").write_bytes(b"")
        result = _json(_call("transcribe_video", {
            "video_path": str(self.data_dir / "notes.wav")}))
        self.assertFalse(result["ok"])
        self.assertIn("video", result["message"].lower())

    def test_w80_video_chain_transcribes_first(self):
        """'Cut out the pauses in this video' — the cut list is
        built from a transcript VYUK made itself: the full
        10-step video_edit chain runs end to end."""
        wd = self.data_dir / "video"
        wd.mkdir()
        clip = wd / "talk.mp4"
        clip.write_bytes(b"")
        job = wd / "job"
        speech = _result(_call("run_proof_chain", {
            "chain": "video_edit",
            "inputs": {
                "work_dir": str(wd),
                "video_path": str(clip),
                "job_dir": str(job),
                "resolve_import_command":
                    "python3 -c 'import json,pathlib; "
                    "d=json.loads(pathlib.Path(\"job/silence-cut.otio\")"
                    ".read_text()); "
                    "assert len(d[\"tracks\"][0][\"children\"])==2' "
                    "> resolve_import.log 2>&1; "
                    "echo VYUK_EXIT:$? >> resolve_import.log",
                "resolve_export_command":
                    "python3 -c 'open(\"export.mp4\",\"wb\")"
                    ".write(b\"FAKE-VIDEO\"); "
                    "open(\"export_duration.txt\",\"w\").write(\"25.0\")' "
                    "> resolve_export.log 2>&1; "
                    "echo VYUK_EXIT:$? >> resolve_export.log",
                "export_path": str(wd / "export.mp4"),
                "export_duration_path": str(wd / "export_duration.txt"),
            }}, approve=True))
        self.assertIn("ran end to end", speech)
        self.assertIn("10 steps", speech)
        otio = json.loads((job / "silence-cut.otio").read_text(
            encoding="utf-8"))
        children = otio["tracks"][0]["children"]
        self.assertEqual(len(children), 2)
        # The 5-second pause (10–15 s) is cut; the two kept
        # ranges are the two spoken segments.
        self.assertTrue((wd / "export.mp4").exists())


# ---------------------------------------------------------------------------
# W-81 — enable YouTube upload by voice
# ---------------------------------------------------------------------------

class EnableYoutubeUploadTests(_TmpData):
    def test_w81_enable_youtube_upload_by_voice(self):
        """The scope grant has a voice caller: the call
        dispatches and the handler runs. In this lab there is
        no packaged client config, so it reports that honestly
        (the consent flow itself only runs in a packaged
        build) instead of scope-missing."""
        result = _result(_call("enable_youtube_upload", {},
                               approve=True))
        self.assertTrue(result, result)
        self.assertIn("not enabled yet", result)
        self.assertIn("verified Google scope set", result)

    def test_w81_preflight_names_the_voice_command(self):
        from core import youtube_upload as _yu

        clip = self.data_dir / "clip.mp4"
        clip.write_bytes(b"")
        outcome = _yu.upload_video(
            str(clip), "Test",
            scope_check=lambda: (True, False, ""))
        self.assertFalse(outcome["ok"])
        self.assertEqual(outcome["code"], "scope-missing")
        self.assertIn("not enabled yet", outcome["reason"])
        self.assertIn("verified Google scope set",
                      outcome["reason"])


# ---------------------------------------------------------------------------
# W-82 — Studio edits / channel list by voice
# ---------------------------------------------------------------------------

class _FakeYoutubeService:
    """The googleapiclient chain shape, backed by a dict."""

    def __init__(self, videos=None):
        self._videos = videos or {
            "vid1": {"id": "vid1", "title": "Morning vlog cut",
                     "description": "first", "categoryId": "22",
                     "privacyStatus": "unlisted"},
            "vid2": {"id": "vid2", "title": "Evening vlog cut",
                     "description": "second", "categoryId": "22",
                     "privacyStatus": "public"}}
        self.calls = []

    # -- videos() chain -------------------------------------------
    class _Call:
        def __init__(self, payload):
            self._payload = payload

        def execute(self):
            return self._payload

    def videos(self):
        return self._Videos(self)

    class _Videos:
        def __init__(self, outer):
            self._o = outer

        def list(self, **kw):
            ids = kw.get("id", "")
            items = []
            for vid in ids.split(","):
                rec = self._o._videos.get(vid)
                if rec:
                    items.append({
                        "id": rec["id"],
                        "snippet": {"title": rec["title"],
                                    "description": rec["description"],
                                    "categoryId": rec["categoryId"]},
                        "status": {"privacyStatus":
                                   rec["privacyStatus"]}})
            return _FakeYoutubeService._Call({"items": items})

        def update(self, **kw):
            body = kw.get("body") or {}
            vid = body.get("id")
            rec = self._o._videos.get(vid)
            if rec is None:
                return _FakeYoutubeService._Call({})
            snip = body.get("snippet") or {}
            rec["title"] = snip.get("title", rec["title"])
            rec["description"] = snip.get(
                "description", rec["description"])
            rec["categoryId"] = snip.get(
                "categoryId", rec["categoryId"])
            self._o.calls.append(("update", vid))
            return _FakeYoutubeService._Call({
                "id": vid,
                "snippet": {"title": rec["title"],
                            "description": rec["description"],
                            "categoryId": rec["categoryId"]}})

        def delete(self, **kw):
            vid = kw.get("id")
            self._o.calls.append(("delete", vid))
            self._o._videos.pop(vid, None)
            return _FakeYoutubeService._Call({})

    def channels(self):
        return self._Channels(self)

    class _Channels:
        def __init__(self, outer):
            self._o = outer

        def list(self, **kw):
            return _FakeYoutubeService._Call({"items": [{
                "id": "chan1",
                "contentDetails": {"relatedPlaylists": {
                    "uploads": "UUchan1"}}}]})
        # playlistItems() lives on the service root.

    def playlistItems(self):
        return self._PlaylistItems(self)

    class _PlaylistItems:
        def __init__(self, outer):
            self._o = outer

        def list(self, **kw):
            items = [{
                "snippet": {"title": rec["title"],
                            "resourceId": {"videoId": vid}},
                "contentDetails": {"videoId": vid}}
                for vid, rec in self._o._videos.items()]
            return _FakeYoutubeService._Call({"items": items})


class YoutubeStudioTests(_TmpData):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        from core.phase20_tools import _PHASE20_INJECT

        self._inject = _PHASE20_INJECT
        self._saved = dict(_PHASE20_INJECT)
        self._service = _FakeYoutubeService()
        self._inject["youtube_studio"] = {
            "client": self._service,
            "scope_check": lambda: (True, True, "")}

    def tearDown(self):
        self._inject.clear()
        self._inject.update(self._saved)
        super().tearDown()

    def test_w82_list_uploads_by_voice(self):
        result = _json(_call("list_youtube_uploads", {}))
        self.assertTrue(result["ok"], result)
        self.assertIn("Morning vlog cut", result["message"])
        self.assertIn("Evening vlog cut", result["message"])

    def test_w82_edit_title_by_voice(self):
        result = _json(_call("edit_youtube_video", {
            "video": "Morning vlog cut", "title": "Morning vlog (final)"},
            approve=True))
        self.assertTrue(result["ok"], result)
        self.assertIn("Morning vlog (final)", result["message"])
        self.assertEqual(
            self._service._videos["vid1"]["title"],
            "Morning vlog (final)")

    def test_w82_ambiguous_title_refuses(self):
        # "vlog cut" matches both uploads — never a guess.
        result = _json(_call("edit_youtube_video", {
            "video": "vlog cut", "title": "x"}, approve=True))
        self.assertFalse(result["ok"])
        self.assertIn("More than one upload matches",
                      result["message"])

    def test_w82_delete_by_voice_needs_separate_confirm(self):
        # The gate's own confirm is not the delete's confirm:
        # the video-level confirm refusing deletes nothing.
        self._inject["youtube_studio"]["confirm_fn"] = (
            lambda vid, title: False)
        result = _json(_call("delete_youtube_video", {
            "video": "Morning vlog cut"}, approve=True))
        self.assertFalse(result["ok"])
        self.assertIn("Not confirmed", result["message"])
        self.assertIn("vid1", self._service._videos)
        # With the video-level confirm, the video is gone
        # (verified by read-back).
        self._inject["youtube_studio"]["confirm_fn"] = (
            lambda vid, title: True)
        result = _json(_call("delete_youtube_video", {
            "video": "Morning vlog cut"}, approve=True))
        self.assertTrue(result["ok"], result)
        self.assertIn("Deleted", result["message"])
        self.assertNotIn("vid1", self._service._videos)

    def test_w82_delete_blocked_without_any_confirm(self):
        # No approving handler at all: the funnel's T3 gate
        # stops the call before it reaches the handler.
        payload = _call("delete_youtube_video", {
            "video": "Morning vlog"})
        self.assertNotEqual(payload.get("status"), "success", payload)

    def test_w82_enable_studio_by_voice(self):
        result = _result(_call("enable_youtube_studio", {},
                               approve=True))
        self.assertTrue(result, result)
        self.assertIn("not enabled yet", result)
        self.assertIn("verified Google scope set", result)


# ---------------------------------------------------------------------------
# W-84 — the saved remote screen, described by voice
# ---------------------------------------------------------------------------

class _FakePc2pcScreenClient:
    """The pc2pc client shape the connect + screen actions
    need (pair/notify/status for the connect, screen for the
    frame)."""

    def __init__(self):
        self.calls = []

    def pair(self, pin):
        self.calls.append(("pair", pin))
        return True, ""

    def notify(self, text):
        self.calls.append(("notify", text))
        return True, ""

    def status(self):
        return True, {"running": True, "uptime_s": 3600,
                      "paired_devices": 1, "screen_on": True,
                      "files_on": False}

    def screen(self):
        return True, b"\xff\xd8\xff fake-jpeg"


class RemoteScreenTests(_TmpData):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        import core.phase21_tools as _p21

        self._p21 = _p21
        self._saved_inject = dict(_p21._PHASE21_INJECT)
        self._saved_data_dir = _p21._DATA_DIR
        _p21._DATA_DIR = self.data_dir
        self._fake = _FakePc2pcScreenClient()
        _p21._PHASE21_INJECT["pc2pc_client"] = lambda: self._fake
        _p21._PC2PC["client"] = None
        _p21._PC2PC["target"] = None
        _p21._PC2PC["host"] = None
        self._connect = json.loads(_p21.connect_other_pc_handler(
            target="desk", host="192.168.1.20", pin="123456"))
        self.assertTrue(self._connect["ok"], self._connect)

    def tearDown(self):
        self._p21._PHASE21_INJECT.clear()
        self._p21._PHASE21_INJECT.update(self._saved_inject)
        self._p21._DATA_DIR = self._saved_data_dir
        self._p21._PC2PC["client"] = None
        self._p21._PC2PC["target"] = None
        self._p21._PC2PC["host"] = None
        super().tearDown()

    def _with_vision(self):
        self._p21._PHASE21_INJECT["describe"] = (
            lambda b, q: {"ok": True,
                          "text": "A desktop with a browser open.",
                          "rung": "local-vlm"})

    def test_w84_describe_saved_screen_by_voice(self):
        self._with_vision()
        (self.data_dir / "phase21-remote-screen.jpg").write_bytes(
            b"\xff\xd8\xff fake-jpeg")
        result = _result(_call("describe_remote_screen", {}))
        self.assertIn("A desktop with a browser open.", result)

    def test_w84_screen_action_reads_in_the_same_turn(self):
        """'Show me what's on the other PC' — the screen is
        described in the same turn, not promised for later."""
        self._with_vision()
        result = _json(_call("remote_control", {"action": "screen"},
                              approve=True))
        self.assertTrue(result["ok"], result)
        self.assertIn("A desktop with a browser open.",
                      result["message"])
        self.assertTrue(
            (self.data_dir / "phase21-remote-screen.jpg").exists())

    def test_w84_vision_failure_is_honest(self):
        # No describe seam: the lab has no vision backend, so
        # the turn must say it could not read the screen —
        # never 'I'll read it'.
        result = _json(_call("remote_control", {"action": "screen"},
                              approve=True))
        self.assertTrue(result["ok"], result)
        self.assertIn("could not read it", result["message"])
        self.assertNotIn("I'll read it", result["message"])


# ---------------------------------------------------------------------------
# W-86 — mastery rounds against a boss table; the ledger survives
# ---------------------------------------------------------------------------

class _BossCapture:
    """ROI-cropped frames for the Genichiro table: the probe
    rect, rebased to the capture region, holds a dark blob
    every frame, so the tell fires. Advances the fake clock
    one frame interval per frame (the DinoSim shape)."""

    FRAME_MS = 1000.0 / 60.0

    def __init__(self, clock):
        self.clock = clock
        self.started = False
        self.frames = 0

    def start_capture(self, monitor=1, region=None, target_fps=60):
        if self.started:
            return {"ok": False, "reason": "already running"}
        self.started = True
        self.region = region
        return {"ok": True, "monitor": monitor, "region": region,
                "target_fps": target_fps, "reason": ""}

    def latest_frame(self):
        self.clock.advance(self.FRAME_MS)
        self.frames += 1
        # The region is the table's screen box [190, 190, 290,
        # 250] — a 100x60 frame; the rebased probe rect is
        # [10, 10, 90, 50].
        frame = np.full((60, 100, 3), 240, dtype=np.uint8)
        frame[15:45, 20:80] = 0
        return {"ok": True, "frame": frame,
                "timestamp": 1000.0 + self.frames * 0.0167,
                "backend": "dxcam"}

    def stop_capture(self):
        self.started = False
        return {"ok": True, "reason": ""}

    def fns(self):
        return (self.start_capture, self.latest_frame,
                self.stop_capture)


class MasteryRoundTests(_TmpData):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        import core.phase22_tools as _p22
        import core.skills_games as _sg
        from tests.test_phase12_reflex_loop import (
            FakeClock, RecordingActuator)
        from tests.test_phase22_mastery import _table_with_tell

        self._p22 = _p22
        self._sg = _sg
        self._saved_p22_inject = dict(_p22._PHASE22_INJECT)
        self._saved_p22_data = _p22._DATA_DIR
        _p22._DATA_DIR = self.data_dir
        self.store = PlaybookStore(self.data_dir / "playbooks.json")
        _p22._PHASE22_INJECT["store"] = self.store
        _p22._PHASE22_INJECT["guard"] = lambda: None
        _p22._PHASE22_INJECT["preflight"] = (
            lambda *a, **k: (None, []))
        table = _table_with_tell()
        saved = self.store.save_moveset(table)
        assert saved["saved"], saved
        self.clock = FakeClock()
        self.capture = _BossCapture(self.clock)
        self.actuator = RecordingActuator()
        self._saved_reflex = dict(_sg._REFLEX_INJECT)
        _sg._REFLEX_INJECT["capture_fns"] = self.capture.fns()
        _sg._REFLEX_INJECT["actuator"] = self.actuator
        _sg._REFLEX_INJECT["guard"] = lambda: None
        _sg._REFLEX_INJECT["preflight"] = lambda *a, **k: (None, [])
        _sg._REFLEX_INJECT["clock"] = self.clock

    def tearDown(self):
        import time as _time

        # Never leave a run going for the next test.
        try:
            self._sg.stop_reflex_run()
        except Exception:  # noqa: BLE001 — cleanup is best effort
            pass
        deadline = _time.monotonic() + 15
        while _time.monotonic() < deadline:
            thread = self._sg._REFLEX_RUN.get("thread")
            if thread is None or not thread.is_alive():
                break
            _time.sleep(0.2)
        self._sg._REFLEX_INJECT.clear()
        self._sg._REFLEX_INJECT.update(self._saved_reflex)
        self._p22._PHASE22_INJECT.clear()
        self._p22._PHASE22_INJECT.update(self._saved_p22_inject)
        self._p22._DATA_DIR = self._saved_p22_data
        super().tearDown()

    def _wait_for_round_end(self, timeout=30.0):
        import time as _time

        deadline = _time.monotonic() + timeout
        while _time.monotonic() < deadline:
            thread = self._sg._REFLEX_RUN.get("thread")
            if thread is None or not thread.is_alive():
                return True
            _time.sleep(0.2)
        return False

    def test_w86_mastery_round_review_and_restart(self):
        """'Review the Genichiro round' -> per-tell review with
        data, not no_data. Restart VYUK -> the ledger is
        still there."""
        started = _result(_call("mastery_round", {
            "opponent": "Genichiro", "max_seconds": 10},
            approve=True))
        self.assertIn("Mastery round against Genichiro is running",
                      started)
        self.assertTrue(self._wait_for_round_end(),
                        "the mastery round did not end")
        review = _json(_call("mastery_review", {
            "action": "review", "opponent": "Genichiro",
            "app": "sekiro.exe"}, approve=True))
        self.assertTrue(review["ok"], review)
        self.assertIn("overhead", json.dumps(review))
        # The ledger file landed on disk.
        ledger_file = self.data_dir / "phase22-last-ledger.json"
        self.assertTrue(ledger_file.exists())
        # Restart: clear the in-memory ledger and ask again —
        # the review must reload it from disk.
        self._p22._LAST_LEDGER = None
        self._p22._LAST_TIMINGS = None
        reloaded = self._p22.last_ledger()
        self.assertIsNotNone(reloaded)
        stats = reloaded.per_tell_stats("overhead")
        self.assertGreater(stats.get("n", 0), 0, stats)
        review2 = _json(_call("mastery_review", {
            "action": "review", "opponent": "Genichiro",
            "app": "sekiro.exe"}, approve=True))
        self.assertTrue(review2["ok"], review2)
        self.assertIn("overhead", json.dumps(review2))


# ---------------------------------------------------------------------------
# W-87 — the shippable adapting clicker opens by voice
# ---------------------------------------------------------------------------

class _ClickerCapture:
    """ROI-cropped frames of the clicker page for the session's
    capture: the target bounces inside the arena, so the strip
    keeps changing and the template match keeps firing."""

    ARENA = (170, 130, 230, 170)  # x0, y0, x1, y1, screen coords

    def __init__(self, clock):
        self.clock = clock
        self.started = False
        self.frames = 0
        self.region = None
        self.tx, self.ty = 186, 136
        self.dx, self.dy = 3, 2

    def _full_frame(self):
        frame = np.full((300, 400, 3), 242, dtype=np.uint8)
        ax0, ay0, ax1, ay1 = self.ARENA
        frame[ay0:ay0 + 2, ax0:ax1] = 106
        frame[ay1 - 2:ay1, ax0:ax1] = 106
        frame[ay0:ay1, ax0:ax0 + 2] = 106
        frame[ay0:ay1, ax1 - 2:ax1] = 106
        frame[self.ty:self.ty + 28, self.tx:self.tx + 28] = 26
        return frame

    def start_capture(self, monitor=1, region=None, target_fps=60):
        self.started = True
        self.region = region
        return {"ok": True, "monitor": monitor, "region": region,
                "target_fps": target_fps, "reason": ""}

    def latest_frame(self):
        from tests.test_phase12_reflex_loop import FRAME_MS

        self.clock.advance(FRAME_MS)
        self.frames += 1
        # Bounce the target inside the arena.
        self.tx += self.dx
        self.ty += self.dy
        if self.tx > 202 or self.tx < 170:
            self.dx = -self.dx
        if self.ty > 142 or self.ty < 130:
            self.dy = -self.dy
        self.tx = max(170, min(202, self.tx))
        self.ty = max(130, min(142, self.ty))
        full = self._full_frame()
        if self.region is not None:
            x0, y0, x1, y1 = (int(v) for v in self.region)
            frame = np.ascontiguousarray(full[y0:y1, x0:x1])
        else:
            frame = full
        return {"ok": True, "frame": frame,
                "timestamp": 1000.0 + self.frames * 0.0167,
                "backend": "dxcam"}

    def stop_capture(self):
        self.started = False
        return {"ok": True, "reason": ""}

    def fns(self):
        return (self.start_capture, self.latest_frame,
                self.stop_capture)


def _clicker_frame():
    """A synthetic frame mimicking the shippable page: light
    background, the 60x40 arena in #6a6a6a, one dark 28x28
    target inside it."""
    frame = np.full((300, 400, 3), 242, dtype=np.uint8)
    frame[130:132, 170:230] = 106
    frame[168:170, 170:230] = 106
    frame[130:170, 170:172] = 106
    frame[130:170, 228:230] = 106
    frame[136:164, 186:214] = 26
    return frame


class ClickerPageTests(_TmpData):
    def setUp(self):
        injection.clear_taint(force=True)
        super().setUp()
        import core.skills_games as _sg
        from tests.test_phase12_reflex_loop import (
            FakeClock, RecordingActuator)

        self._sg = _sg
        self._saved_reflex = dict(_sg._REFLEX_INJECT)
        self.frame = _clicker_frame()
        self.opened = []
        self._grabs = 0
        # Dev staging: the bundled-assets root is the worktree
        # assets/ dir (the NOVA_ASSETS_DIR override the resolver
        # documents for tests); without it the shippable page
        # does not resolve in a source checkout.
        self._assets_dir = str(
            Path(__file__).resolve().parents[1] / "assets")
        self._orig_assets_env = os.environ.get("NOVA_ASSETS_DIR")
        os.environ["NOVA_ASSETS_DIR"] = self._assets_dir

        def _grab():
            # First grab: nothing on screen yet, so the opener
            # runs. After that the page is 'there'.
            self._grabs += 1
            if self._grabs == 1:
                return None
            return self.frame

        _sg._REFLEX_INJECT["frame"] = _grab
        _sg._REFLEX_INJECT["open_game"] = lambda url: (
            self.opened.append(url), "opened")[1]
        self._clock = FakeClock()
        _sg._REFLEX_INJECT["capture_fns"] = (
            _ClickerCapture(self._clock).fns())
        _sg._REFLEX_INJECT["actuator"] = RecordingActuator()
        _sg._REFLEX_INJECT["guard"] = lambda: None
        _sg._REFLEX_INJECT["preflight"] = lambda *a, **k: (None, [])
        _sg._REFLEX_INJECT["clock"] = self._clock

    def tearDown(self):
        try:
            self._sg.stop_reflex_run()
        except Exception:  # noqa: BLE001 — cleanup is best effort
            pass
        self._sg._REFLEX_INJECT.clear()
        self._sg._REFLEX_INJECT.update(self._saved_reflex)
        if self._orig_assets_env is None:
            os.environ.pop("NOVA_ASSETS_DIR", None)
        else:
            os.environ["NOVA_ASSETS_DIR"] = self._orig_assets_env
        super().tearDown()

    def test_w87_clicker_page_resolves(self):
        url = self._sg._clicker_page_url()
        self.assertIsNotNone(url)
        self.assertTrue(url.startswith("file://"))
        self.assertTrue(url.endswith("assets/reflex_clicker.html"))

    def test_w87_clicker_opens_by_voice(self):
        """'Play the clicker' -> the page opens, the run starts."""
        started = _result(_call("reflex_game", {
            "action": "start", "game": "clicker", "max_seconds": 10},
            approve=True))
        self.assertIn("clicker", started.lower())
        # The opener is asked for the game by name; the page
        # URL is resolved inside _reflex_open_game (proved by
        # test_w87_clicker_page_resolves above).
        self.assertEqual(self.opened, ["clicker"])
        # Stop it again — the proof is the open + the start.
        stopped = self._sg.stop_reflex_run()
        self.assertIn("clicker", stopped.lower())

    def test_w87_observe_finds_the_page_target(self):
        observed = self._sg._observe_clicker(self.frame)
        self.assertIsNotNone(observed)
        roi, strip, template = observed
        # The strip IS the arena (60x40, the engine's cap),
        # ROI-relative; the ROI is the arena + 10 px margin.
        self.assertEqual(roi, [160, 120, 240, 180])
        self.assertEqual(strip, [10, 10, 70, 50])
        self.assertEqual(template.shape[0], 28)
        self.assertEqual(template.shape[1], 28)

    def test_w87_observe_refuses_a_page_with_no_arena(self):
        # A dark blob with no arena border is not a game the
        # loop can run (the old wide-band strip never compiled).
        frame = np.full((300, 400, 3), 242, dtype=np.uint8)
        frame[100:128, 100:128] = 26
        self.assertIsNone(self._sg._observe_clicker(frame))

    def test_w87_page_colours_are_observable(self):
        """The shippable page's target is the one dark blob;
        the HUD stays above the observe threshold; the arena
        border is its own grey, distinct from both."""
        import core.voice.local_assets_model as _lam

        root = _lam.bundled_assets_dir()
        page = (root / "reflex_clicker.html").read_text(
            encoding="utf-8")
        self.assertIn("#1a1a1a", page)
        self.assertIn("#8a8a8a", page)
        self.assertIn("#6a6a6a", page)


if __name__ == "__main__":
    unittest.main()
