"""Wave 4f voice-path proofs (wiring-fix plan §3, rows W-07–W-94 tail).

Every test drives the real funnel (tools.execute), the way a voice
command does: no handler is called directly at the funnel boundary
except where the row's own proof needs the production reader or
session (W-07 — the reader lives inside the game session). The only
fakes are the seams the production code already owns (the Solitaire
vision inject, the photo caption describe seam, the folder-watch
backend + clock, the microphone capture, the updater / Gmail /
extension seams) — the voice path itself is real, including the
confirm gate: a gated tool with no approval runs nothing.

Row map:
  W-07  Solitaire vision reader (play_game, session + reader)
  W-08  run my day (run_day)
  W-14  daily-nudge enrolment by voice (daily_nudge)
  W-28  photo captions + caption search (caption_photos,
        find_photo_by_caption)
  W-29  forget the photo index (forget_photos)
  W-38  auto-start by voice (set_autostart)
  W-40  live folder watch (watch_folder, check_watched_folders)
  W-41  forget a remembered fact (forget_fact)
  W-42  on this day (on_this_day)
  W-43  review what VYUK learned (review_learned)
  W-48  people graph (remember_connection, how_do_i_know)
  W-52  add a browser bookmark (add_bookmark, browser_bookmarks)
  W-53  grant a site (grant_site)
  W-55  update download / rollback (download_update,
        rollback_update; the check is Wave 4c's check_for_updates)
  W-56  Doctor by voice (run_doctor)
  W-57  private mode by voice (app_settings)
  W-92  microphone calibration (calibrate_microphone)
  W-93  itinerary from email (my_itinerary)
  W-94  relational-memory read (what_changed_about_me)

Engine note (W-14 / W-40): the daily-nudge and folder-watch poll
jobs are scheduled on the real APScheduler engine, which is not
installed on this Linux box (system python3 has no apscheduler —
the same rule test_scheduled_agents.py states). Enrolment is
proven here (the store, the opt-in, the honest scheduling
answer); the job actually firing at 7 am / on the hour is a
field leg on real Windows, where the engine exists.
"""

import copy
import datetime
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

import core.config as config
import core.confirm_gate as confirm_gate
from core import senses_log as _sl
from core.funnel.tools_handlers import reset_tool_budget
from core.funnel.tools_registry import tools


def setUpModule():  # noqa: N802 -- unittest module hook
    # Merge to main #3 (2026-12-06): the funnel's tool-call safety
    # budget (120 calls / 60 s) is process-global. Without a
    # per-module reset, this file's calls add to the previous files'
    # when several voice test files run in one pytest process, and
    # the brake refuses later calls. Same pattern as the gate file
    # and test_wiring_wave3a_proof_chains.py.
    reset_tool_budget()


def tearDownModule():  # noqa: N802 -- unittest module hook
    reset_tool_budget()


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


class _TmpData(unittest.TestCase):
    """A temp DATA_DIR (core.config patch) shared by the rows
    whose handlers read the real data dir."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self._cfg = mock.patch("core.config.DATA_DIR",
                               self.data_dir)
        self._cfg.start()
        _sl.reset_session_state()
        # Cross-suite pollution guard (Wave 4f): the Rule-of-Two
        # session budget and the injection taint are process-global
        # and survive across test modules — the voice-wiring gate
        # dispatches every tool (search_email confers leg B, the
        # browser tools leg C), so a later read under taint would
        # complete the forbidden A+B+C union and ask a human,
        # which is the budget working as designed, not the voice
        # path failing. Each test starts from a fresh user turn:
        # clear the taint and the budget here, the way a genuine
        # user message lifts the taint (injection.clear_taint)
        # and a fresh session starts with no legs
        # (rule_of_two.reset_for_tests, the test seam).
        from core import injection as _inj
        from core.funnel import rule_of_two as _rot
        _inj.clear_taint(force=True)
        _rot.reset_for_tests()

    def tearDown(self):
        _sl.reset_session_state()
        self._cfg.stop()
        self._tmp.cleanup()
        # The funnel's receipt store is a process-wide cached
        # singleton whose path is fixed at first construction —
        # a dispatch inside this test builds it against the
        # patched temp DATA_DIR, and every later call in the
        # process would then write receipts into the deleted
        # temp dir instead of data/tool_receipts.jsonl (this
        # broke test_funnel_turn_writes_stores_when_not_private
        # in the combined run). Drop the cached store so the
        # next access re-creates it against the real DATA_DIR.
        from core import tool_receipts as _receipts
        _receipts.reset_default()


def _tmp_memory_store(tmpdir):
    from core.memory.memory import MemoryStore

    return MemoryStore(db_path=str(Path(tmpdir) / "assistant.db"))


# ---------------------------------------------------------------------------
# W-07 — Solitaire vision reader
# ---------------------------------------------------------------------------

def _solitaire_labels(board):
    """A validated board dict -> the VLM's JSON labels
    (\"AH\" / \"10D\" / null for face-down)."""
    rank_names = {1: "A", 11: "J", 12: "Q", 13: "K"}

    def label(card):
        if not card.get("face_up"):
            return None
        rank = card.get("rank")
        return "%s%s" % (rank_names.get(rank, str(rank)),
                         card.get("suit"))

    return {
        "tableau": [[label(card) for card in pile]
                    for pile in board["tableau"]],
        "foundations": {suit: [label(card) for card in pile]
                        for suit, pile in board["foundations"].items()},
        "stock": board["stock"],
        "waste": [label(card) for card in board["waste"]],
    }


class SolitaireReaderTests(_TmpData):
    def setUp(self):
        super().setUp()
        from tests.test_solitaire_proof import SimulatedSolitaire, win_board

        self._board = win_board()
        self._json = json.dumps(_solitaire_labels(self._board))
        import core.skills_games as sg

        self._sg = sg
        self._orig_inject = dict(sg._SOLITAIRE_VISION_INJECT)
        sg._SOLITAIRE_VISION_INJECT.clear()
        sg._SOLITAIRE_VISION_INJECT.update({
            "find_window": lambda profile: {
                "ok": True, "rect": (0, 0, 800, 600),
                "pid": 1234, "title": "Solitaire"},
            "capture": lambda rect: {
                "ok": True,
                "frame": np.zeros((600, 800, 3), dtype=np.uint8)},
            "describe": lambda image_bytes, prompt: {
                "ok": True, "text": self._json},
        })
        # The session ledger goes to a tmp dir; the global session
        # slot is restored afterwards (the proof-test mixin shape).
        self._session_tmp = tempfile.TemporaryDirectory()
        self._real_session_dir = sg._session_dir
        tmp = Path(self._session_tmp.name)
        sg._session_dir = lambda: tmp
        self._real_state = sg._SESSION.get("state")
        self._real_summary = sg._SESSION.get("last_summary")
        self._sim = SimulatedSolitaire(win_board())

    def tearDown(self):
        import core.skills_games as sg

        try:
            if sg.game_session_active():
                sg.play_game("stop")
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    if not sg.game_session_active():
                        break
                    time.sleep(0.02)
        finally:
            sg._session_dir = self._real_session_dir
            sg._SESSION["state"] = self._real_state
            sg._SESSION["last_summary"] = self._real_summary
            sg._SOLITAIRE_VISION_INJECT.clear()
            sg._SOLITAIRE_VISION_INJECT.update(self._orig_inject)
            self._session_tmp.cleanup()
        super().tearDown()

    def test_w07_reader_reads_board(self):
        """The production reader, over the vision seam: the JSON
        board validates and the card points come back."""
        result = self._sg._default_solitaire_read()
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(result["board"]["foundations"]["H"]), 9)
        self.assertEqual(result["board"]["stock"], 0)
        for key in ("stock", "waste", "foundation:H",
                    "tableau:0:top", "tableau:6:empty"):
            self.assertIn(key, result["points"])

    def test_w07_reader_refuses_unreadable_card(self):
        """A '?' card refuses the whole board — never a partial
        board, never a guessed card."""
        bad = json.loads(self._json)
        bad["tableau"][0][0] = "?"
        self._sg._SOLITAIRE_VISION_INJECT["describe"] = (
            lambda image_bytes, prompt: {
                "ok": True, "text": json.dumps(bad)})
        result = self._sg._default_solitaire_read()
        self.assertFalse(result["ok"])
        self.assertIn("could not be read", result["reason"])

    def test_w07_play_solitaire_via_funnel(self):
        """'Play Solitaire' through the real funnel: the session
        starts, the production reader reads the board (one
        verified read in the ledger), the decide step builds a
        drag from the reader's own points, and the verify step
        halts honestly when the fake executor does not move the
        board — the dropped-drag rule, with the reader proven
        inside a real session. The drag endpoints are the
        production layout's points (tableau pile 0 top ->
        C foundation), so the read, not a fixture, aimed it."""
        providers = self._sim.providers()
        providers["solitaire_read"] = (
            self._sg._default_solitaire_read)
        drags = []

        def _accepting_executor(tool, args):
            if tool == "drag_mouse":
                drags.append((tool, dict(args)))
            return {"ok": True, "result": "done"}

        providers["executor"] = _accepting_executor
        real_start = self._sg.start_game_session

        def _start_with_sim(profile_id="minesweeper-classic", **kw):
            return real_start(profile_id, providers=providers)

        with mock.patch.object(self._sg, "start_game_session",
                               _start_with_sim):
            line = _result(_call("play_game", {
                "action": "start", "game": "solitaire-klondike"},
                approve=True))
        self.assertIn("Starting Microsoft Solitaire Collection", line)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if not self._sg.game_session_active():
                break
            time.sleep(0.05)
        self.assertFalse(self._sg.game_session_active(),
                         "the session did not end")
        files = sorted(Path(self._session_tmp.name).glob("*.json"))
        self.assertEqual(len(files), 1, [f.name for f in files])
        ledger = json.loads(files[0].read_text(encoding="utf-8"))
        reads = [e for e in ledger["transcript"]
                 if e["kind"] == "read"]
        self.assertTrue(reads, ledger)
        self.assertTrue(any(e.get("verified") for e in reads),
                        "no verified read in the ledger")
        # Exactly one drag, aimed by the reader's points — and
        # because the fake executor never moves the board, the
        # verify step halts on the unchanged board instead of
        # counting a move that never happened.
        self.assertEqual(len(drags), 1)
        self.assertEqual(ledger["moves_played"], 0, ledger)
        self.assertIn("did not move the card",
                      ledger["halt_reason"] or "")


# ---------------------------------------------------------------------------
# W-08 — run my day
# ---------------------------------------------------------------------------

class RunDayTests(_TmpData):
    def _patch_day(self, briefing_ok=True):
        from core import morning_briefing as _mb
        from core import scheduled_agents as _sa
        from core import scheduler as _sch
        from core import google_services_calendar as _cal

        today = datetime.date.today()
        self._patches = [
            mock.patch.object(
                _mb, "get_morning_briefing",
                side_effect=(RuntimeError("briefing down")
                             if not briefing_ok else None),
                return_value=("Good morning. Two things today."
                              if briefing_ok else None)),
            mock.patch.object(
                _sch.scheduler, "get_all_reminders",
                return_value=[
                    {"label": "Stretch", "fire_at":
                     today.strftime("%Y-%m-%d %H:%M"),
                     "message": "Stretch", "fired": False},
                    {"label": "Tomorrow thing", "fire_at":
                     (today + datetime.timedelta(days=1)).strftime(
                         "%Y-%m-%d %H:%M"),
                     "message": "Later", "fired": False},
                ]),
            mock.patch.object(
                _sa, "_collect_routines",
                return_value=([{"name": "Evening tidy",
                                "next_run": today.strftime(
                                    "%Y-%m-%d %H:%M")}], None)),
            mock.patch.object(
                _cal, "next_events",
                return_value=[{
                    "id": "e1", "title": "Dentist",
                    "start": (datetime.datetime.now(datetime.timezone.utc)
                              + datetime.timedelta(hours=2)),
                    "location": "Clinic", "all_day": False}]),
        ]
        for patch in self._patches:
            patch.start()

    def tearDown(self):
        for patch in getattr(self, "_patches", []):
            patch.stop()
        super().tearDown()

    def test_w08_run_day(self):
        """'Run my day' -> briefing + today's reminder + today's
        routine + the next event; tomorrow's reminder stays out."""
        self._patch_day()
        result = _result(_call("run_day", {}, approve=True))
        self.assertIn("Good morning", result)
        self.assertIn("Stretch", result)
        self.assertNotIn("Tomorrow thing", result)
        self.assertIn("Evening tidy", result)
        self.assertIn("Dentist", result)
        self.assertIn("Clinic", result)

    def test_w08_failed_leg_is_recorded_not_fatal(self):
        """A failed briefing leg is named and the day continues."""
        self._patch_day(briefing_ok=False)
        result = _result(_call("run_day", {}, approve=True))
        self.assertIn("couldn't run: briefing", result)
        self.assertIn("Stretch", result)
        self.assertIn("Dentist", result)


# ---------------------------------------------------------------------------
# W-14 — daily-nudge enrolment by voice
# ---------------------------------------------------------------------------

class DailyNudgeTests(_TmpData):
    def setUp(self):
        super().setUp()
        import core.wave4f_voice_tools as _w4f

        self._w4f = _w4f
        self._orig = dict(_w4f._WAVE4F_INJECT)
        _w4f._WAVE4F_INJECT["nudge_store_path"] = (
            self.data_dir / "daily_count.json")

    def tearDown(self):
        self._w4f._WAVE4F_INJECT.clear()
        self._w4f._WAVE4F_INJECT.update(self._orig)
        super().tearDown()

    def _store(self):
        from core.daily_count import DailyCountStore

        return DailyCountStore(
            store_path=self.data_dir / "daily_count.json")

    def test_w14_enrol_status_opt_out(self):
        """'Remind me to stretch every day' -> enrolled in the
        store; status reports it; opt-out turns it off."""
        result = _result(_call("daily_nudge", {
            "action": "enrol", "time": "07:00"}, approve=True))
        # With the engine present this is the Done line; without
        # it (this box) the honest couldn't-schedule line — both
        # name the enrolment, never a silent failure.
        self.assertTrue("opted in" in result.lower()
                        or "I'll nudge you" in result, result)
        state = self._store().read()
        self.assertTrue(state.get("opted_in"))
        self.assertEqual(state.get("nudge_time"), "07:00")
        status = _result(_call("daily_nudge", {"action": "status"},
                               approve=True))
        self.assertIn("on, at 07:00", status)
        out = _result(_call("daily_nudge", {"action": "opt_out"},
                            approve=True))
        self.assertIn("off", out)
        self.assertFalse(self._store().read().get("opted_in"))

    def test_w14_status_when_off(self):
        result = _result(_call("daily_nudge", {"action": "status"},
                               approve=True))
        self.assertIn("off", result)


# ---------------------------------------------------------------------------
# W-28 / W-29 — photo captions + forget the photo index
# ---------------------------------------------------------------------------

def _tiny_png(path, color=(200, 40, 40)):
    from PIL import Image

    Image.new("RGB", (8, 8), color).save(path, format="PNG")


class PhotoCaptionTests(_TmpData):
    def setUp(self):
        super().setUp()
        import core.disk_index as di

        self._di = di
        self._orig_data_dir = di.DATA_DIR
        di.DATA_DIR = self.data_dir
        self._orig_inject = dict(di._CAPTION_DESCRIBE_INJECT)
        di._CAPTION_DESCRIBE_INJECT.clear()
        di._CAPTION_DESCRIBE_INJECT["describe"] = (
            lambda image_bytes, question: {
                "ok": True, "text": "A birthday cake with candles."})
        self.photos = self.data_dir / "photos"
        self.photos.mkdir()
        _tiny_png(self.photos / "cake.png")

    def tearDown(self):
        self._di._CAPTION_DESCRIBE_INJECT.clear()
        self._di._CAPTION_DESCRIBE_INJECT.update(self._orig_inject)
        self._di.DATA_DIR = self._orig_data_dir
        super().tearDown()

    def test_w28_caption_then_find_by_caption(self):
        """Index -> caption (vision seam) -> 'find the photo with
        cake' finds it by the stored caption."""
        indexed = _result(_call("index_photos",
                                {"folders": str(self.photos)},
                                approve=True))
        self.assertIn("1", indexed)
        captioned = _result(_call("caption_photos", {}, approve=True))
        self.assertIn("1 captioned", captioned)
        found = _result(_call("find_photo_by_caption",
                              {"query": "cake"}))
        self.assertIn("cake.png", found)
        self.assertIn("birthday cake", found)

    def test_w28_find_before_caption_says_so(self):
        _result(_call("index_photos", {"folders": str(self.photos)},
                      approve=True))
        found = _result(_call("find_photo_by_caption",
                              {"query": "cake"}))
        self.assertIn("no photos have captions yet", found.lower())

    def test_w29_forget_photos_then_search_finds_nothing(self):
        """'Forget my photos' -> confirm -> the index is gone and
        a re-search finds nothing."""
        _result(_call("index_photos", {"folders": str(self.photos)},
                      approve=True))
        _result(_call("caption_photos", {}, approve=True))
        forgotten = _result(_call("forget_photos", {}, approve=True))
        self.assertIn("Forgot the photo index", forgotten)
        found = _result(_call("find_photo_by_caption",
                              {"query": "cake"}))
        self.assertTrue("no photos are indexed" in found.lower()
                        or "found none" in found.lower()
                        or "no photos have captions yet"
                        in found.lower(), found)


# ---------------------------------------------------------------------------
# W-38 — auto-start by voice
# ---------------------------------------------------------------------------

class AutostartTests(_TmpData):
    def test_w38_set_autostart_via_inject(self):
        """'Start VYUK when I turn on my PC' -> presence
        set_autostart (faked here: the Windows registry /
        launchd write cannot run on Linux)."""
        import core.wave4f_voice_tools as _w4f

        calls = []
        _w4f._WAVE4F_INJECT["set_autostart"] = (
            lambda enabled: calls.append(enabled) or
            "Auto-start ON — VYUK will start at login.")
        try:
            result = _result(_call("set_autostart", {"enabled": True},
                                   approve=True))
        finally:
            _w4f._WAVE4F_INJECT.pop("set_autostart", None)
        self.assertIn("Auto-start ON", result)
        self.assertEqual(calls, [True])


# ---------------------------------------------------------------------------
# W-40 — live folder watch
# ---------------------------------------------------------------------------

class _FakeBackend:
    """A folder-watch backend that never touches the OS: the test
    drives arrivals by calling the recorded handler."""

    def __init__(self):
        self.handler = None
        self.stopped = False

    def start(self, folder, handler, recursive=True):
        self.handler = handler

    def stop(self):
        self.stopped = True


class _FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class FolderWatchTests(_TmpData):
    def setUp(self):
        super().setUp()
        from core import scheduled_agents as _sa
        from core.desktop import folder_watch as _fw

        self._sa = _sa
        self._fw = _fw
        self._clock = _FakeClock()
        self._backend = _FakeBackend()
        self._service = _fw.reset_folder_watch_service(
            clock=self._clock,
            backend_factory=lambda: self._backend,
            store_path=self.data_dir / "folder_watches.json")
        self._orig_manifests = _sa.manifests_path
        self._orig_digests = _sa.digests_path
        self._orig_activity = _sa.activity_path
        _sa.manifests_path = (
            lambda: self.data_dir / "scheduled_agents_manifests.json")
        _sa.digests_path = lambda: self.data_dir / "digests.jsonl"
        _sa.activity_path = lambda: self.data_dir / "activity.log"
        self.watch_dir = self.data_dir / "watched"
        self.watch_dir.mkdir()

    def tearDown(self):
        self._sa.manifests_path = self._orig_manifests
        self._sa.digests_path = self._orig_digests
        self._sa.activity_path = self._orig_activity
        try:
            self._fw.reset_folder_watch_service()
        except Exception:  # noqa: BLE001 — teardown never masks
            pass
        super().tearDown()

    def test_w40_watch_arrival_check_disarm(self):
        """'Watch this folder' -> a new file arrives -> 'anything
        new?' names it; stop watching un-arms it."""
        result = _result(_call("watch_folder",
                               {"folder": str(self.watch_dir)},
                               approve=True))
        self.assertIn("Watching", result)
        self.assertIn(str(self.watch_dir), self._service.list_watched())
        # The hourly poll job is the engine's work: without
        # apscheduler on this box the answer says so honestly,
        # and the manifest definition still validates.
        manifest, err = self._sa.get_manifest("folder_watch_poll")
        self.assertIsNone(err)
        self.assertTrue(
            "hourly check couldn't be scheduled" in result
            or manifest is not None, result)
        new_file = self.watch_dir / "report.pdf"
        new_file.write_text("x", encoding="utf-8")
        self.assertIsNotNone(self._backend.handler)
        self._backend.handler("created", str(new_file), None, False)
        self._clock.now += 2.0  # past the 1 s settle window
        arrived = _result(_call("check_watched_folders", {}))
        self.assertIn("report.pdf", arrived)
        self.assertIn("arrived", arrived)
        stopped = _result(_call("watch_folder",
                                {"folder": str(self.watch_dir),
                                 "enabled": False}, approve=True))
        self.assertIn("Stopped watching", stopped)
        self.assertEqual(self._service.list_watched(), [])

    def test_w40_check_with_nothing_watched(self):
        result = _result(_call("check_watched_folders", {}))
        self.assertIn("No folders are being watched", result)


# ---------------------------------------------------------------------------
# W-41 — forget a remembered fact
# ---------------------------------------------------------------------------

class ForgetFactTests(_TmpData):
    def setUp(self):
        super().setUp()
        self._store = _tmp_memory_store(self.data_dir)
        self._patch = mock.patch("core.memory.memory.memory_store",
                                 self._store)
        self._patch.start()
        self.assertTrue(self._store.save_fact(
            "preferences", "likes", "I like coffee", source="user"))

    def tearDown(self):
        self._patch.stop()
        super().tearDown()

    def test_w41_forget_fact(self):
        """'Forget that I like coffee' -> 'Forgotten.' and a
        later search no longer finds coffee."""
        result = _result(_call("forget_fact", {"fact": "coffee"},
                               approve=True))
        self.assertIn("Forgotten", result)
        self.assertEqual(self._store.search_facts("coffee"), [])

    def test_w41_forget_unknown_is_honest(self):
        result = _result(_call("forget_fact", {"fact": "tea"},
                               approve=True))
        self.assertIn("nothing to forget", result.lower())


# ---------------------------------------------------------------------------
# W-42 — on this day
# ---------------------------------------------------------------------------

class OnThisDayTests(_TmpData):
    def setUp(self):
        super().setUp()
        from core import milestones as _ms

        self._ms = _ms
        self._orig_override = _ms._path_override
        self._path = self.data_dir / "milestones.jsonl"
        _ms._path_override = self._path

    def tearDown(self):
        self._ms._path_override = self._orig_override
        super().tearDown()

    def _seed_last_year(self):
        today = datetime.date.today()
        last = today.replace(year=today.year - 1)
        self._path.write_text(json.dumps({
            "ts": last.strftime("%Y-%m-%dT10:00:00"),
            "event": "First VYUK demo"}) + "\n", encoding="utf-8")

    def test_w42_on_this_day_last_year(self):
        """'What happened on this day last year?' -> the day's
        milestone, spoken with its year."""
        self._seed_last_year()
        result = _result(_call("on_this_day", {}))
        self.assertIn("1 year ago", result)
        self.assertIn("First VYUK demo", result)

    def test_w42_nothing_happened_is_normal(self):
        result = _result(_call("on_this_day", {}))
        self.assertIn("Nothing happened", result)


# ---------------------------------------------------------------------------
# W-43 — review what VYUK learned
# ---------------------------------------------------------------------------

class ReviewLearnedTests(_TmpData):
    def setUp(self):
        super().setUp()
        self._store = _tmp_memory_store(self.data_dir)
        self._patch = mock.patch("core.memory.memory.memory_store",
                                 self._store)
        self._patch.start()
        self.assertTrue(self._store.save_fact(
            "preferences", "likes", "likes strong coffee",
            source="learned"))

    def tearDown(self):
        self._patch.stop()
        super().tearDown()

    def test_w43_review_learned_lists_it(self):
        """'What have you learned about me?' -> the learned fact,
        with its why."""
        result = _result(_call("review_learned", {}))
        self.assertIn("likes strong coffee", result)
        self.assertIn("unseen", result.lower())


# ---------------------------------------------------------------------------
# W-48 — people graph
# ---------------------------------------------------------------------------

class PeopleGraphTests(_TmpData):
    def setUp(self):
        super().setUp()
        import core.wave4f_voice_tools as _w4f

        self._w4f = _w4f
        self._orig = dict(_w4f._WAVE4F_INJECT)
        _w4f._WAVE4F_INJECT["people_graph_path"] = (
            self.data_dir / "people_graph.json")

    def tearDown(self):
        self._w4f._WAVE4F_INJECT.clear()
        self._w4f._WAVE4F_INJECT.update(self._orig)
        super().tearDown()

    def test_w48_remember_then_how_do_i_know(self):
        """'Remember that Priya is my sister' -> 'How do I know
        Priya?' names the connection; the path between two
        people traces through it."""
        recorded = _result(_call("remember_connection", {
            "person_a": "Priya", "person_b": "Rohan",
            "relation": "sister"}, approve=True))
        self.assertIn("Recorded", recorded)
        known = _result(_call("how_do_i_know", {"person": "Priya"}))
        self.assertIn("Rohan", known)
        self.assertIn("sister", known)
        path = _result(_call("how_do_i_know", {
            "person": "Priya", "other_person": "Rohan"}))
        self.assertIn("Priya", path)
        self.assertIn("Rohan", path)

    def test_w48_unknown_person_is_honest(self):
        result = _result(_call("how_do_i_know", {"person": "Zara"}))
        self.assertIn("don't know anyone called Zara", result)


# ---------------------------------------------------------------------------
# W-52 — add a browser bookmark
# ---------------------------------------------------------------------------

def _chromium_profile(tmpdir):
    profile = Path(tmpdir) / "Default"
    profile.mkdir()
    (profile / "Bookmarks").write_text(json.dumps({
        "roots": {
            "bookmark_bar": {"children": [], "id": "1",
                             "name": "Bookmarks bar", "type": "folder"},
            "other": {"children": [], "id": "2",
                      "name": "Other bookmarks", "type": "folder"},
            "synced": {"children": [], "id": "3",
                       "name": "Mobile bookmarks", "type": "folder"},
        },
        "version": 1,
    }), encoding="utf-8")
    return profile


class BookmarkTests(_TmpData):
    def setUp(self):
        super().setUp()
        self._orig_env = os.environ.get("VYUK_ALLOW_BROWSER_HISTORY")
        os.environ["VYUK_ALLOW_BROWSER_HISTORY"] = "1"
        self.profile = _chromium_profile(self.data_dir)

    def tearDown(self):
        if self._orig_env is None:
            os.environ.pop("VYUK_ALLOW_BROWSER_HISTORY", None)
        else:
            os.environ["VYUK_ALLOW_BROWSER_HISTORY"] = self._orig_env
        super().tearDown()

    def test_w52_add_then_list_bookmark(self):
        """'Bookmark this page' -> bookmarked, and 'List my
        bookmarks' shows it."""
        added = _result(_call("add_bookmark", {
            "profile_dir": str(self.profile),
            "url": "https://example.com", "title": "Example"},
            approve=True))
        self.assertIn("Bookmarked 'Example'", added)
        listed = _result(_call("browser_bookmarks", {
            "profile_dir": str(self.profile)}))
        self.assertIn("Example", listed)
        self.assertIn("example.com", listed)

    def test_w52_duplicate_is_reported_not_duplicated(self):
        _result(_call("add_bookmark", {
            "profile_dir": str(self.profile),
            "url": "https://example.com", "title": "Example"},
            approve=True))
        again = _result(_call("add_bookmark", {
            "profile_dir": str(self.profile),
            "url": "https://example.com", "title": "Example"},
            approve=True))
        self.assertIn("already bookmarked", again)

    def test_w52_firefox_refused_honestly(self):
        # The funnel reports a handler refusal ("I can't ...")
        # as a refused payload, not a success — assert that
        # shape, with the honest reason in the message.
        payload = _call("add_bookmark", {
            "profile_dir": str(self.profile),
            "url": "https://example.com", "browser": "firefox"},
            approve=True)
        self.assertEqual(payload.get("status"), "refused")
        self.assertIn("can't add a Firefox bookmark",
                      payload.get("message", ""))


# ---------------------------------------------------------------------------
# W-53 — grant a site
# ---------------------------------------------------------------------------

class GrantSiteTests(_TmpData):
    def tearDown(self):
        # The confirmed-grant test stores a real grant; revoke it
        # so no test leaves a permission behind.
        from core.browser import site_grants as _grants

        try:
            _grants.revoke_site("example.com")
        except Exception:  # noqa: BLE001 — teardown never masks
            pass
        super().tearDown()

    def test_w53_grant_confirmed(self):
        """'Yes, grant it' -> the browser confirms -> the grant
        is stored and the click retries."""
        from core.browser import extension_route as _route

        with mock.patch.object(
                _route, "send_act_command",
                return_value={"ok": True,
                              "origin": "https://example.com"}) as send:
            result = _result(_call("grant_site",
                                   {"site": "example.com"},
                                   approve=True))
        self.assertIn("Done — example.com is granted", result)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(
            send.call_args.args[0]["action"], "request-permission")

    def test_w53_grant_unconfirmed_stores_nothing(self):
        """The browser does not confirm -> nothing is stored and
        the answer says so."""
        from core.browser import extension_route as _route
        from core.browser import site_grants as _grants

        before = list(_grants.list_grants())
        with mock.patch.object(
                _route, "send_act_command", return_value={}):
            result = _result(_call("grant_site",
                                   {"site": "example.com"},
                                   approve=True))
        self.assertIn("didn't confirm", result)
        self.assertEqual(list(_grants.list_grants()), before)


# ---------------------------------------------------------------------------
# W-55 — update download / rollback by voice
# ---------------------------------------------------------------------------

class UpdateVoiceTests(_TmpData):
    def test_w55_download_stages_available_update(self):
        """'Download the update' -> the feed check says available
        -> staged, applies at restart."""
        from core.health import updater as _upd

        with mock.patch.object(
                _upd, "check",
                return_value={"state": "available",
                              "version": "9.9.9",
                              "url": "https://example.invalid/v.apk",
                              "sha256": "0" * 64}), \
                mock.patch.object(
                    _upd, "download_and_stage",
                    return_value={"state": "staged"}):
            result = _result(_call("download_update", {},
                                   approve=True))
        self.assertIn("Downloaded and staged version 9.9.9", result)

    def test_w55_download_when_up_to_date(self):
        from core.health import updater as _upd

        with mock.patch.object(
                _upd, "check",
                return_value={"state": "up_to_date"}):
            result = _result(_call("download_update", {},
                                   approve=True))
        self.assertIn("latest version", result)

    def test_w55_rollback_pending_and_none(self):
        """'Roll back the update' -> pending with a version; no
        previous build is an honest none."""
        from core.health import updater as _upd

        with mock.patch.object(
                _upd, "rollback_to_previous",
                return_value={"state": "rollback_pending",
                              "version": "9.9.8"}):
            pending = _result(_call("rollback_update", {},
                                    approve=True))
        self.assertIn("Rolling back to version 9.9.8", pending)
        with mock.patch.object(
                _upd, "rollback_to_previous",
                return_value={"state": "none"}):
            none = _result(_call("rollback_update", {},
                                 approve=True))
        self.assertIn("no previous build", none)


# ---------------------------------------------------------------------------
# W-56 — Doctor by voice
# ---------------------------------------------------------------------------

class DoctorTests(_TmpData):
    def test_w56_run_doctor_two_real_checks(self):
        """'Run the doctor' -> two real checks run in-process and
        the verdict is spoken."""
        result = _result(_call("run_doctor", {
            "checks": "check_tool_registry,check_pack_registrations"},
            approve=True))
        self.assertIn("doctor ran 2 checks", result)
        self.assertIn("passed", result)

    def test_w56_unknown_check_refused(self):
        result = _result(_call("run_doctor", {
            "checks": "check_nonsense"}, approve=True))
        self.assertIn("don't know these doctor checks", result)


# ---------------------------------------------------------------------------
# W-57 — private mode by voice
# ---------------------------------------------------------------------------

class PrivateModeTests(_TmpData):
    def setUp(self):
        super().setUp()
        import core.app_settings as _as
        from core import config as _config

        self._as = _as
        self._orig_private = _config.config.private_mode
        self._save_env = mock.patch.object(
            _as, "_save_env", return_value=None)
        self._save_env.start()

    def tearDown(self):
        from core import config as _config

        self._save_env.stop()
        _config.config.private_mode = self._orig_private
        super().tearDown()

    def test_w57_private_mode_on_and_off(self):
        """'Turn on private mode' -> on (config field + read-back);
        'Turn off private mode' -> off."""
        from core import config as _config

        on = _result(_call("app_settings", {
            "action": "set", "setting": "private mode",
            "value": "on"}, approve=True))
        self.assertIn("Private mode turned on", on)
        self.assertTrue(_config.config.private_mode)
        off = _result(_call("app_settings", {
            "action": "set", "setting": "private mode",
            "value": "off"}, approve=True))
        self.assertIn("Private mode turned off", off)
        self.assertFalse(_config.config.private_mode)


# ---------------------------------------------------------------------------
# W-92 — microphone calibration
# ---------------------------------------------------------------------------

class CalibrateTests(_TmpData):
    def setUp(self):
        super().setUp()
        import core.wave4f_voice_tools as _w4f

        self._w4f = _w4f
        self._orig = dict(_w4f._WAVE4F_INJECT)

    def tearDown(self):
        self._w4f._WAVE4F_INJECT.clear()
        self._w4f._WAVE4F_INJECT.update(self._orig)
        super().tearDown()

    def test_w92_calibrate_saves_profile(self):
        """'Calibrate my microphone' with an injected capture ->
        the profile is saved and the gain is spoken."""
        def _capture(seconds):
            if seconds == 20.0:
                return [0.08] * 200
            return [0.005] * 50

        self._w4f._WAVE4F_INJECT["capture_rms"] = _capture
        result = _result(_call("calibrate_microphone", {},
                               approve=True))
        self.assertIn("Calibrated", result)
        self.assertIn("Gain", result)
        stored = self.data_dir / "room_profiles.json"
        self.assertTrue(stored.exists(), "no profile saved")
        saved = json.loads(stored.read_text(encoding="utf-8"))
        self.assertTrue(saved, saved)

    def test_w92_silence_only_refuses_honestly(self):
        """Twenty seconds of near-silence is not a calibration —
        the tool says so and saves nothing."""
        self._w4f._WAVE4F_INJECT["capture_rms"] = (
            lambda seconds: [0.0] * 200)
        result = _result(_call("calibrate_microphone", {},
                               approve=True))
        self.assertIn("heard almost nothing", result)
        self.assertFalse((self.data_dir / "room_profiles.json").exists())


# ---------------------------------------------------------------------------
# W-93 — itinerary from email
# ---------------------------------------------------------------------------

_ITINERARY_EMAIL = """Subject: Your trip confirmation
Passenger: Aayur Gattani
Flight AI 101
Date: 2026-12-20
From: Delhi (DEL)
To: Mumbai (BOM)
PNR: ABC123
"""

class ItineraryTests(_TmpData):
    def test_w93_parse_supplied_text(self):
        """'What's my itinerary?' with the email text -> the
        flight, dates and airports, spoken — and the PNR is
        never in the answer."""
        result = _result(_call("my_itinerary",
                               {"text": _ITINERARY_EMAIL},
                               approve=True))
        self.assertIn("AI101", result)
        self.assertIn("Aayur Gattani", result)
        self.assertIn("DEL", result)
        self.assertIn("BOM", result)
        self.assertNotIn("ABC123", result)

    def test_w93_searches_gmail_when_no_text(self):
        """No text given -> Gmail is searched and the returned
        mail is parsed the same way."""
        from core import google_services_gmail as _gmail

        with mock.patch.object(
                _gmail, "search_email",
                return_value=_ITINERARY_EMAIL) as search:
            result = _result(_call("my_itinerary", {"days": 7},
                                   approve=True))
        self.assertIn("AI101", result)
        self.assertNotIn("ABC123", result)
        query = search.call_args.args[0]
        self.assertIn("itinerary", query)


# ---------------------------------------------------------------------------
# W-94 — relational-memory read (D-94)
# ---------------------------------------------------------------------------

class RelationalMemoryTests(_TmpData):
    def setUp(self):
        super().setUp()
        import core.social_relational_memory as _srm

        self._srm = _srm
        self._orig_store = _srm.DEFAULT_STORE
        _srm.DEFAULT_STORE = str(self.data_dir / "relational.json")
        self._store = str(self.data_dir / "relational.json")

    def tearDown(self):
        self._srm.DEFAULT_STORE = self._orig_store
        super().tearDown()

    def test_w94_reads_turning_points_and_preferences(self):
        """'What has changed about what I like?' -> the turning
        point and the current preference, both spoken."""
        self._srm.add_turning_point(
            self._store, "me", "2026-01-15", "Switched to tea",
            "Tea helps me sleep", pinned=True)
        self._srm.record_preference(
            self._store, "me", "food", "likes spicy food",
            "user_told", "2026-01-15")
        result = _result(_call("what_changed_about_me", {}))
        self.assertIn("Switched to tea", result)
        self.assertIn("Tea helps me sleep", result)
        self.assertIn("likes spicy food", result)

    def test_w94_nothing_recorded_is_honest(self):
        result = _result(_call("what_changed_about_me", {}))
        self.assertIn("Nothing recorded", result)


def tearDownModule():  # noqa: N802 -- unittest module hook
    """Leave no session state behind: the Rule-of-Two budget and
    the injection taint are process-global, and this module's
    real browser dispatches (BookmarkTests) taint the session
    while later effectful calls run — so by the last test the
    session legs hold all three (A from the tainted calls, B
    from the gate's search_email dispatch, C from the browser /
    egress dispatches). Legs persist even after the taint is
    cleared, so ANY later call in the same process would
    complete the forbidden union and ask a human — the budget
    working as designed, measured against another suite's
    calls. A fresh module starts a fresh session: clear both
    here (setUp already does the same per test)."""
    from core import injection as _inj
    from core.funnel import rule_of_two as _rot
    _inj.clear_taint(force=True)
    _rot.reset_for_tests()
    # Same leak as _TmpData.tearDown, at module scope: drop the
    # cached receipt store (built against a temp DATA_DIR) so
    # later modules write receipts to the real data dir.
    from core import tool_receipts as _receipts
    _receipts.reset_default()


if __name__ == "__main__":
    unittest.main()
