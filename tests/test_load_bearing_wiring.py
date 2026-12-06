"""Voice-path tests for the Wave 3 load-bearing wiring fix-up.

Each gap gets a test proving the voice path end-to-end (voice
command -> tool -> handler), not just a unit test of the
function. Stdlib unittest only. Run via tests/run_tests.py (or
python -m unittest tests.test_load_bearing_wiring).

The funnel seams mirror tests/test_voice_wiring_gate.py
setUpModule: audit chain -> temp dir, receipts off, mic +
camera granted on a temp store, confirmations always-yes.
"""
from __future__ import annotations

import asyncio
import json
import os
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402

try:
    from core import audit as _audit_mod  # noqa: E402
    from core import confirm_gate as _confirm_gate  # noqa: E402
    from core import permission_grants as _permission_grants  # noqa: E402
    from core import tool_receipts as _tool_receipts  # noqa: E402
    from core import abuse_guard as _abuse_guard  # noqa: E402
    from core import phone_link as _phone_link  # noqa: E402
    from core import plan_approval as _plan_approval  # noqa: E402
    from core import resume_tools as _resume_mod  # noqa: E402
    from core import lesson_tools as _lesson_mod  # noqa: E402
    from core import skills_games as _games  # noqa: E402
    from core.brain import planner_rungoal as _rg  # noqa: E402
    from core.brain import task_ledger as _tl  # noqa: E402
    from core.brain import task_coordinator_steps as _tc  # noqa: E402
    from core.brain import task_coordinator_tail as _tail  # noqa: E402
    from core.brain.task_coordinator import TurnCoordinator as _Coord  # noqa: E402
    from core.brain.task_coordinator_refusal import (  # noqa: E402
        _funnel_execute as _real_execute)
    from core.memory.playbook_store import PlaybookStore as _Book  # noqa: E402
    from core.desktop import reflex_loop as _rl  # noqa: E402
    from core.voice_origin import voice_turn as _voice_turn  # noqa: E402
    from core.funnel.tools_handlers import (  # noqa: E402
        reset_tool_budget as _reset_budget)
    from core.funnel.tools_registry import tools as _TOOLS  # noqa: E402
except Exception as exc:  # noqa: BLE001
    raise unittest.SkipTest(f"load-bearing wiring: core unavailable: {exc}")


def setUpModule():  # noqa: N802 -- unittest module hook
    """Wire the test seams (same seams as the voice-wiring gate)."""
    mod = globals()
    mod["_tmp"] = tempfile.TemporaryDirectory()
    tmp = mod["_tmp"].name
    import pathlib
    tmp = pathlib.Path(tmp)
    _audit_mod.configure(path=str(tmp / "records.jsonl"))
    _tool_receipts.disable()
    _permission_grants.set_path_override(tmp / "permission_grants.json")
    for pid in ("microphone", "camera"):
        _permission_grants.set_permission_state(pid, "granted",
                                                via="settings")
    _confirm_gate.register_handler(lambda _name, _summary: True)
    mod["_orig_log_decision"] = _confirm_gate._log_decision
    _confirm_gate._log_decision = lambda *a, **k: None
    _reset_budget()


def tearDownModule():  # noqa: N802 -- unittest module hook
    """Restore every seam setUpModule touched."""
    try:
        _games.stop_reflex_run()
    except Exception:  # noqa: BLE001 -- no run to stop
        pass
    _games._REFLEX_INJECT.clear()
    _phone_link._PHONE_LINK_INJECT.clear()
    _resume_mod._RESUME_INJECT.clear()
    _lesson_mod._LESSON_INJECT.clear()
    _tail.clear_live_coordinator(_tail.live_coordinator())
    _plan_approval.register_plan_handler(None)
    _confirm_gate.clear_handler()
    _confirm_gate._log_decision = globals()["_orig_log_decision"]
    _reset_budget()
    _tool_receipts.reset_default()
    _permission_grants.clear_path_override()
    _audit_mod.reset_configuration()
    globals()["_tmp"].cleanup()


class _FakeClock:
    """Monotonic clock that only advances when the sim says so."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, ms):
        self.now += ms / 1000.0


def _dino_screen(w=800, h=400, ground_y=300):
    """One full-screen frame of the Dino page: white, a long dark
    ground line, the dino standing on it at the left."""
    frame = np.full((h, w, 3), 240, dtype=np.uint8)
    frame[ground_y:ground_y + 2, 50:750] = 40
    # The dino: a dark blob standing on the ground line.
    frame[ground_y - 40:ground_y, 100:130] = 40
    return frame


class _RecordingActuator(_rl.NullActuator):
    """Records every press/click; tells the sim when a jump
    was pressed so the sim can animate the dino."""

    def __init__(self, sim):
        super().__init__()
        self.sim = sim
        self.presses = []
        self.clicks = []

    def press(self, key, rung="scancode", vk=None, scan=None):
        self.presses.append((key, rung))
        if self.sim is not None:
            self.sim.on_press()
        return True

    def click(self, x, y, button="left"):
        self.clicks.append((x, y, button))
        return True


class _DinoSim:
    """ROI frames for a Dino run: the ground line, the dino (it
    jumps for 400 ms after a press), and one obstacle sweeping
    left across the strip, respawning at the right. The fake
    clock advances 16.7 ms per frame, like a 60 fps loop."""

    def __init__(self, roi, strip, dino_rect, clock):
        self.roi = list(roi)
        self.strip = list(strip)
        self.dino_rect = list(dino_rect)
        self.clock = clock
        self.width = self.roi[2] - self.roi[0]
        self.height = self.roi[3] - self.roi[1]
        self.ground_rel = None
        self.obstacle_x = float(self.width)
        self.jump_start = None
        self.frames = 0

    def on_press(self):
        # The jump starts now; the dino rises over frames (the
        # real Dino does not teleport — the engine's "changed"
        # verify compares two CONSECUTIVE frames, so a teleport
        # would read as unchanged after the first frame and the
        # loop would pause itself as unverified).
        self.jump_start = self.clock()

    def _lift(self):
        """How far the dino is raised this frame: up over ~10
        frames, apex, down over ~10 frames, grounded."""
        if self.jump_start is None:
            return 0
        elapsed = self.clock() - self.jump_start
        if elapsed < 0.0:
            return 0
        if elapsed < 0.17:
            return int(elapsed / 0.17 * 30)
        if elapsed < 0.40:
            return 30
        if elapsed < 0.57:
            return int(30 - (elapsed - 0.40) / 0.17 * 30)
        return 0

    def frame(self):
        self.clock.advance(16.7)
        self.frames += 1
        frame = np.full((self.height, self.width, 3), 240,
                        dtype=np.uint8)
        # Ground line (ROI-relative).
        gy = self.dino_rect[3]
        frame[gy:gy + 2, :] = 40
        # The dino, raised while jumping.
        lift = self._lift()
        x0, y0, x1, y1 = self.dino_rect
        frame[max(0, y0 - lift):max(0, y1 - lift), x0:x1] = 40
        # The obstacle: a dark rect on the ground, sweeping left.
        self.obstacle_x -= 8.0
        if self.obstacle_x < -30:
            self.obstacle_x = float(self.width)
        ox = int(self.obstacle_x)
        frame[max(0, gy - 35):gy,
              max(0, ox):min(self.width, ox + 20)] = 40
        return frame


class _FakeCapture:
    """Injected capture loop serving the sim's frames."""

    def __init__(self, sim):
        self.sim = sim
        self.started = False
        self.stopped = 0
        self.last_region = None

    def start_capture(self, monitor=1, region=None, target_fps=60):
        if self.started:
            return {"ok": False,
                    "reason": "a capture loop is already running"}
        self.started = True
        self.last_region = region
        return {"ok": True, "monitor": monitor, "region": region,
                "target_fps": target_fps, "reason": ""}

    def latest_frame(self):
        return {"ok": True, "frame": self.sim.frame(),
                "timestamp": self.sim.clock(), "backend": "dxcam"}

    def stop_capture(self):
        self.started = False
        self.stopped += 1
        return {"ok": True, "reason": ""}

    def fns(self):
        return (self.start_capture, self.latest_frame,
                self.stop_capture)


class TestReflexObserve(unittest.TestCase):
    def test_observe_dino_finds_game(self):
        frame = _dino_screen()
        found = _games._observe_dino(frame)
        self.assertIsNotNone(found, "the Dino page was not found")
        roi, strip, dino_rect = found
        # The ROI covers the ground line and the dino.
        self.assertLessEqual(roi[0], 100)
        self.assertGreaterEqual(roi[2], 700)
        self.assertLessEqual(roi[1], 260)
        self.assertGreaterEqual(roi[3], 300)
        # The strip is ahead of the dino, at ground level.
        self.assertGreater(strip[0], dino_rect[2] - roi[0])
        self.assertLess(strip[1], strip[3])
        # The dino rect sits on the ground line: its bottom is
        # one row above the line itself (the blob occupies the
        # rows above the line, the line the rows below it).
        self.assertEqual(dino_rect[3], 300 - roi[1] - 1)

    def test_observe_dino_refuses_blank_screen(self):
        blank = np.full((400, 800, 3), 240, dtype=np.uint8)
        self.assertIsNone(_games._observe_dino(blank))

    def test_observe_clicker_refuses_blank_screen(self):
        blank = np.full((400, 800, 3), 240, dtype=np.uint8)
        self.assertIsNone(_games._observe_clicker(blank))


class TestReflexGameVoicePath(unittest.TestCase):
    """12-reflex-entry: voice command -> reflex_game -> the
    reflex loop arms, jumps, and the stop word halts it."""

    def setUp(self):
        _games._REFLEX_INJECT.clear()
        try:
            _games.stop_reflex_run()
        except Exception:  # noqa: BLE001 -- no run to stop
            pass

    def tearDown(self):
        try:
            _games.stop_reflex_run()
        except Exception:  # noqa: BLE001 -- no run to stop
            pass
        _games._REFLEX_INJECT.clear()

    def _arm(self):
        """Inject the fakes and start Dino through the funnel,
        the way the voice command does. Returns the actuator."""
        screen = _dino_screen()
        found = _games._observe_dino(screen)
        self.assertIsNotNone(found)
        roi, strip, dino_rect = found
        clock = _FakeClock()
        sim = _DinoSim(roi, strip, dino_rect, clock)
        actuator = _RecordingActuator(sim)
        capture = _FakeCapture(sim)
        _games._REFLEX_INJECT.update({
            "frame": lambda: _dino_screen(),
            "capture_fns": capture.fns(),
            "actuator": actuator,
            "guard": lambda: None,
            "preflight": lambda *a, **k: (None, []),
            "clock": clock,
        })
        result = _TOOLS.execute("reflex_game", {
            "action": "start", "game": "dino", "max_seconds": 30})
        self.assertEqual(result.get("status"), "success",
                         "start refused: %r" % (result,))
        self.assertIn("Dino is running", str(result.get("result")))
        # The session captures the SCREEN rect (the observe's
        # ROI) — not the rule set's frame rect, which sits at
        # the screen origin. Capturing the frame rect would
        # film the screen's top-left corner, not the game.
        self.assertEqual(tuple(capture.last_region), tuple(roi))
        return actuator, capture, sim

    def test_voice_start_status_stop(self):
        actuator, _capture, _sim = self._arm()
        # The loop runs: status reads the live run.
        time.sleep(1.0)
        status = _TOOLS.execute("reflex_game", {"action": "status"})
        self.assertEqual(status.get("status"), "success")
        text = str(status.get("result"))
        self.assertIn("running", text)
        self.assertIn("iteration", text)
        # Stop: the stop word halts it within one iteration and
        # the summary reports the run (jumps + p50/p95 step).
        stopped = _TOOLS.execute("reflex_game", {"action": "stop"})
        self.assertEqual(stopped.get("status"), "success")
        summary = str(stopped.get("result"))
        self.assertIn("stopped", summary)
        self.assertIn("iteration", summary)
        self.assertIn("p50", summary)
        # The loop really pressed Space: the start press plus
        # at least one jump on an obstacle.
        presses = [p for p in actuator.presses if p[0] == "space"]
        self.assertGreaterEqual(len(presses), 1,
                                "no Space press reached the game")
        # The run is over: status says so and keeps the summary.
        after = _TOOLS.execute("reflex_game", {"action": "status"})
        self.assertIn("No reflex run is going",
                      str(after.get("result")))

    def test_stop_when_idle(self):
        result = _TOOLS.execute("reflex_game", {"action": "stop"})
        self.assertEqual(result.get("status"), "success")
        self.assertIn("No reflex run is going",
                      str(result.get("result")))

    def test_start_refuses_unknown_game(self):
        result = _TOOLS.execute("reflex_game", {
            "action": "start", "game": "sekiro"})
        self.assertEqual(result.get("status"), "success")
        self.assertIn("not one of them", str(result.get("result")))

    def test_start_refuses_second_run(self):
        self._arm()
        second = _TOOLS.execute("reflex_game", {
            "action": "start", "game": "dino"})
        self.assertIn("already going", str(second.get("result")))


class TestReflexGameClassificationRouting(unittest.TestCase):
    def test_effectful_and_confirm_gated(self):
        from core.funnel import tools_gate as gate  # noqa: E402
        from core.funnel.tool_classification import (  # noqa: E402
            _FREE_BY_DESIGN, classify_call)
        self.assertIn("reflex_game", gate._CONFIRM_GATE_TOOLS)
        self.assertNotIn("reflex_game", gate._READ_ONLY_TOOLS)
        self.assertNotIn("reflex_game", _FREE_BY_DESIGN)
        self.assertTrue(classify_call(
            "reflex_game", {"action": "start"}).needs_confirmation)
        self.assertFalse(classify_call(
            "reflex_game", {"action": "stop"}).needs_confirmation)
        status = classify_call("reflex_game", {"action": "status"})
        self.assertFalse(status.needs_confirmation)
        self.assertTrue(status.is_read)

    def test_play_dino_ranks_reflex_game_first(self):
        from core.funnel.toolbox import (  # noqa: E402
            rank_tools_keyword)
        ranked = rank_tools_keyword(_TOOLS, "play dino")
        # The game-vs-music negative pair (ROUTE-01) pushes
        # play_music out of the ranking for a game query, so
        # reflex_game leads outright — not merely ahead of it.
        self.assertEqual(ranked[0], "reflex_game")
        self.assertNotIn("play_music", ranked)

    def test_play_music_still_ranks_first_for_music(self):
        from core.funnel.toolbox import (  # noqa: E402
            rank_tools_keyword)
        ranked = rank_tools_keyword(_TOOLS, "play music")
        self.assertIn("play_music", ranked)
        self.assertLess(ranked.index("play_music"),
                        ranked.index("reflex_game")
                        if "reflex_game" in ranked else 99)


# ---------------------------------------------------------------------------
# (b) 14c-call-person: "call mum" by voice.
# ---------------------------------------------------------------------------

def _phone_contacts():
    return [
        ("Priya", "phone: +91 98765 43210"),
        ("Mum", "phone: +44 7000 111111"),
        ("Mum", "email: mum@example.com"),
    ]


class _FakePhoneDriver(_phone_link.PhoneLinkDriver):
    """Fake Phone Link state, mirroring tests/test_phone_link.py:
    every check and step scripted; the call state read back
    AFTER the Call tap is "in_call" by default, the state
    before any tap is ``initial_state`` ("idle" by default, so
    a place attempt is not refused as already-on-a-call)."""

    def __init__(self, call_state="in_call", initial_state="idle"):
        self._call_state = call_state
        self._initial_state = initial_state
        self.launched = False
        self.calls_opened = False
        self.called = []
        self.end_tapped = False

    def app_present(self):
        return True, "fake"

    def phone_paired(self):
        return True, "Fake Phone"

    def bluetooth_on(self):
        return True, "fake"

    def calls_permission_on(self):
        return True, "fake"

    def launch(self):
        self.launched = True
        return True, "fake launch"

    def open_calls(self):
        self.calls_opened = True
        return True, "fake Calls tab"

    def search_and_call(self, number, name):
        self.called.append((number, name))
        self._tapped = True
        return True, "fake Call tap"

    def read_call_state(self):
        if self.end_tapped:
            return {"state": "idle", "detail": "fake"}
        if getattr(self, "_tapped", False):
            return {"state": self._call_state, "detail": "fake"}
        return {"state": self._initial_state, "detail": "fake"}

    def end_call(self):
        self.end_tapped = True
        return True, "fake End call tap"


class _FakeCallStore:
    """Stand-in for VoiceAgentStore: captures record_call args."""

    def __init__(self):
        self.rows = []

    def record_call(self, direction, number, agent_id, started, ended,
                    outcome, transcript, disclosure=None):
        row = {"id": len(self.rows) + 1, "direction": direction,
               "number": number, "agent_id": agent_id,
               "started": started, "ended": ended, "outcome": outcome,
               "transcript": transcript, "disclosure": disclosure}
        self.rows.append(row)
        return row

    def update_call_end(self, call_id, ended, outcome=None, note=None):
        for row in self.rows:
            if row["id"] != call_id:
                continue
            if row["ended"] is not None:
                return None
            row["ended"] = ended
            if outcome is not None:
                row["outcome"] = outcome
            if note is not None:
                row["transcript"].append(
                    {"step": len(row["transcript"]), "kind": "ended",
                     "detail": note})
            return dict(row)
        return None

    def latest_open_phone_link_call(self):
        for row in reversed(self.rows):
            if (row["direction"] == "out"
                    and row["agent_id"] is None
                    and row["outcome"] == "phone-link"
                    and row["ended"] is None):
                return dict(row)
        return None

    def close(self):
        pass


class TestPhoneLinkCallVoicePath(unittest.TestCase):
    """14c-call-person: a spoken "call mum" resolves the
    contact and reaches the phone_link_call tool."""

    def setUp(self):
        import pathlib
        self._tmpdir = pathlib.Path(
            tempfile.mkdtemp(prefix="lb_phone_"))
        # Fresh abuse-guard counters per test (the rate limit
        # is 3 calls/hour/recipient — a shared counters file
        # would refuse a call the test expects to place).
        self._orig_counters_path = _abuse_guard.counters_path
        _abuse_guard.counters_path = lambda: self._tmpdir / "counters.json"
        self.driver = _FakePhoneDriver()
        self.store = _FakeCallStore()
        _phone_link._PHONE_LINK_INJECT.update({
            "driver": self.driver,
            "store": self.store,
            "contacts_loader": _phone_contacts,
        })

    def tearDown(self):
        _phone_link._PHONE_LINK_INJECT.clear()
        _abuse_guard.counters_path = self._orig_counters_path

    def test_voice_call_mum_reaches_tool(self):
        with _voice_turn():
            consumed, message = _phone_link.try_live_phone_link_turn(
                "call mum")
        self.assertTrue(consumed, "the voice turn was not consumed")
        self.assertIn("Calling Mum (447000111111)", message)
        self.assertIn("on your phone via Phone Link", message)
        # The call really went through the seam: the app was
        # launched, the Calls tab opened, Call tapped for the
        # resolved number — and the Calls-page row was logged.
        self.assertTrue(self.driver.launched)
        self.assertTrue(self.driver.calls_opened)
        self.assertEqual(self.driver.called,
                         [("447000111111", "Mum")])
        self.assertEqual(len(self.store.rows), 1)
        self.assertEqual(self.store.rows[0]["outcome"], "phone-link")
        self.assertEqual(self.store.rows[0]["number"], "447000111111")

    def test_funnel_tool_direct(self):
        result = _TOOLS.execute("phone_link_call", {"target": "Mum"})
        self.assertEqual(result.get("status"), "success",
                         "tool refused: %r" % (result,))
        self.assertIn("Calling Mum (447000111111)",
                      str(result.get("result")))
        self.assertEqual(self.driver.called,
                         [("447000111111", "Mum")])

    def test_typed_call_mum_does_not_match(self):
        # Typed "call mum" stays ambiguous with the SIP voice
        # agent: the matcher refuses it, and the live helper —
        # outside a voice turn — does not consume it either.
        self.assertIsNone(_phone_link.matches_phone_link_call(
            "call mum"))
        consumed, message = _phone_link.try_live_phone_link_turn(
            "call mum")
        self.assertFalse(consumed)
        self.assertIsNone(message)
        self.assertFalse(self.driver.launched)
        self.assertEqual(self.driver.called, [])

    def test_call_mum_on_my_phone_matches_typed(self):
        self.assertEqual(
            _phone_link.matches_phone_link_call(
                "call mum on my phone"), "mum")
        self.assertEqual(
            _phone_link.matches_phone_link_call(
                "phone link call Mum"), "Mum")

    def test_unknown_contact_refuses_honestly(self):
        with _voice_turn():
            consumed, message = _phone_link.try_live_phone_link_turn(
                "call Nobody")
        self.assertTrue(consumed, "an unresolvable call turn "
                        "must still be consumed with its refusal")
        self.assertIn("no contact called 'Nobody'", message)
        self.assertFalse(self.driver.launched)

    def test_second_call_while_active_refuses(self):
        # D-A51: one call at a time — a second "call mum"
        # while a call is active refuses BEFORE the confirm.
        self.driver = _FakePhoneDriver(initial_state="in_call")
        _phone_link._PHONE_LINK_INJECT["driver"] = self.driver
        with _voice_turn():
            consumed, message = _phone_link.try_live_phone_link_turn(
                "call mum")
        self.assertTrue(consumed)
        self.assertIn("already on a call", message)
        self.assertEqual(self.driver.called, [])

    def test_voice_hang_up_ends_call(self):
        # A call is active; "hang up" ends it and the Calls
        # record is stamped ended with the observed duration.
        self.driver = _FakePhoneDriver(initial_state="in_call")
        _phone_link._PHONE_LINK_INJECT["driver"] = self.driver
        started = time.time() - 90.0
        self.store.record_call(
            "out", "447000111111", None, started, None,
            "phone-link",
            [{"step": 0, "kind": "phone-link",
              "detail": "Call through Microsoft Phone Link"}])
        with _voice_turn():
            consumed, message = _phone_link.try_live_phone_link_turn(
                "hang up")
        self.assertTrue(consumed)
        self.assertIn("Call ended", message)
        self.assertTrue(self.driver.end_tapped)
        # The stamp sets `ended` and appends the note; the
        # outcome stays "phone-link" (the existing
        # test_stamp_sets_ended_and_keeps_the_rest precedent).
        self.assertIsNotNone(self.store.rows[0]["ended"])
        self.assertEqual(self.store.rows[0]["outcome"], "phone-link")
        self.assertEqual(len(self.store.rows[0]["transcript"]), 2)
        self.assertEqual(
            self.store.rows[0]["transcript"][1]["kind"], "ended")


class TestPhoneLinkCallClassificationRouting(unittest.TestCase):
    def test_effectful_and_confirm_gated(self):
        from core.funnel import tools_gate as gate  # noqa: E402
        from core.funnel.tool_classification import (  # noqa: E402
            _FREE_BY_DESIGN, _TIER_TABLE, classify_call)
        self.assertIn("phone_link_call", gate._CONFIRM_GATE_TOOLS)
        self.assertNotIn("phone_link_call", gate._READ_ONLY_TOOLS)
        self.assertNotIn("phone_link_call", _FREE_BY_DESIGN)
        self.assertEqual(_TIER_TABLE["phone_link_call"][0], "T3")
        self.assertTrue(classify_call(
            "phone_link_call",
            {"target": "Mum"}).needs_confirmation)

    def test_call_mum_ranks_phone_link_call_first(self):
        from core.funnel.toolbox import (  # noqa: E402
            rank_tools_keyword)
        ranked = rank_tools_keyword(_TOOLS, "call mum")
        self.assertEqual(ranked[0], "phone_link_call")
        # The SIP voice agent must not win a "call mum" turn.
        self.assertNotEqual(ranked[0], "voice_agent")


class TestResumeVoicePath(unittest.TestCase):
    """10c-resume: 'what was interrupted' + 'resume it' reach the
    ledger tools, and the resume runs the remaining steps exactly
    once through the real funnel."""

    GOAL = "organise the downloads folder"
    TASK_TITLE = "quarterly summary"

    def setUp(self):
        import pathlib
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ledger = _tl.TaskLedger(
            path=pathlib.Path(self._tmp.name) / "ledger.json")
        # A recording executor that delegates to the REAL funnel:
        # the resume must dispatch through tools.execute, and this
        # observes exactly which tools the resumed run dispatched.
        self.dispatched = []

        def _recording(tool, args, cancel_token=None):
            self.dispatched.append(tool)
            return _real_execute(tool, args)

        self._coord = _Coord(ledger=self.ledger,
                             executor=_recording)
        self._obs_n = 0
        _resume_mod._RESUME_INJECT.update({
            "ledger": self.ledger,
            "coordinator": self._coord,
            "observe": self._observe,
        })
        _reset_budget()

    def tearDown(self):
        _resume_mod._RESUME_INJECT.clear()
        _plan_approval.register_plan_handler(None)
        _reset_budget()

    def _observe(self):
        # A changing snapshot (the test_rungoal_persistence
        # _ChangingSnapshot shape): every step counts as changed.
        self._obs_n += 1
        return {"fg": "fake", "n": self._obs_n, "windows": ["fake"],
                "texts": []}

    def _result(self, outcome):
        self.assertEqual(outcome.get("status"), "success",
                         "tool refused: %r" % (outcome,))
        return json.loads(outcome.get("result") or "{}")

    def _seed_interrupted_task(self):
        # What a crash leaves behind: step 1 completed, step 2
        # never ran, the record still running.
        steps = [_tc.StepDef(tool="list_interrupted", args={},
                             label="list what is interrupted"),
                 _tc.StepDef(tool="list_plans", args={},
                             label="list saved plans")]
        task = self._coord.new_task(self.TASK_TITLE, "saved_plan",
                                    steps)
        task.outcomes.append(_tc.StepOutcome(
            tool="list_interrupted",
            label="list what is interrupted",
            status="success", kind="", message="listed"))
        task._index = 1
        task.state = "running"
        self.ledger.upsert_task(task)
        return task.id

    def _seed_interrupted_goal(self, plan_backed=True):
        # A real goal run with a 1-step budget: step 1 runs, the
        # budget stops it, leaving a paused record. With a plan
        # approval pair the record carries the approved plan;
        # without one it is plan-less.
        plan_steps = [_tc.StepDef(tool="list_interrupted", args={},
                                  label="list what is interrupted"),
                      _tc.StepDef(tool="list_plans", args={},
                                  label="list saved plans")]
        seen = []

        async def _pick(goal, observation, history):
            if not seen:
                seen.append(1)
                return {"tool": "list_interrupted", "args": {}}
            return {"tool": "list_plans", "args": {}}

        async def _obs():
            return self._observe()

        def _verify(expect_text, before, after, result_text):
            return ("not-met", "still not there")

        def _budget_int(name, default):
            return 1 if name == "goal_max_steps" else default

        kwargs = {}
        if plan_backed:
            kwargs["plan_approval"] = ("goal-seed", plan_steps)
        with mock.patch.object(_rg, "_goal_budget_int",
                               side_effect=_budget_int):
            result = asyncio.run(_rg.run_goal(
                self.GOAL, pick_action=_pick, observe=_obs,
                verify_expect=_verify, ledger=self.ledger,
                **kwargs))
        self.assertIn("Goal stopped: step budget exhausted", result)
        record = [r for r in self.ledger.all_records()
                  if r.get("kind") == "goal"][0]
        self.assertEqual(record["state"], "paused")
        if plan_backed:
            self.assertEqual(
                len(record.get("approved_plan", {}).get("steps", [])),
                2)
        else:
            self.assertFalse(record.get("approved_plan"))
        return record["task_id"]

    def test_list_interrupted_names_the_crashed_task(self):
        task_id = self._seed_interrupted_task()
        payload = self._result(_TOOLS.execute("list_interrupted", {}))
        self.assertTrue(payload["ok"])
        self.assertIn(self.TASK_TITLE, payload["message"])
        self.assertIn("1 of 2 steps done", payload["message"])
        self.assertIn("1 remaining", payload["message"])
        self.assertEqual(len(payload["tasks"]), 1)
        self.assertEqual(payload["tasks"][0]["task_id"], task_id)
        self.assertEqual(payload["tasks"][0]["remaining_labels"],
                         ["list saved plans"])

    def test_voice_resume_task_runs_only_the_remaining_step(self):
        self._seed_interrupted_task()
        self.dispatched.clear()
        payload = self._result(_TOOLS.execute(
            "resume_task", {"task": self.TASK_TITLE}))
        self.assertTrue(payload["ok"], payload)
        self.assertIn("Resumed 'quarterly summary' — completed",
                      payload["message"])
        self.assertEqual(payload["state"], "completed")
        self.assertEqual(payload["completed"], 2)
        # Step 1 was already done: only step 2 dispatched, once,
        # through the real funnel.
        self.assertEqual(self.dispatched, ["list_plans"])
        record = self.ledger.get(payload["task_id"])
        self.assertEqual(record["state"], "completed")

    def test_resume_unknown_task_refuses_honestly(self):
        self._seed_interrupted_task()
        payload = self._result(_TOOLS.execute(
            "resume_task", {"task": "no such task"}))
        self.assertFalse(payload["ok"])
        self.assertIn("No interrupted task called 'no such task'",
                      payload["message"])
        self.assertEqual(self.dispatched, [])

    def test_voice_resume_goal_runs_remaining_plan_step(self):
        goal_id = self._seed_interrupted_goal(plan_backed=True)
        # The re-gate dialog, headless: approve every remaining
        # step (the GUI dialog in production).
        _plan_approval.register_plan_handler(
            lambda task, preview: list(range(len(task.steps))))
        # The goal loop dispatches through registry.execute
        # directly (not the coordinator's executor): wrap it
        # with a counting delegate around the resume call.
        dispatched = []
        _orig_execute = _TOOLS.execute

        def _counting(tool, args, **kwargs):
            dispatched.append(tool)
            return _orig_execute(tool, args, **kwargs)

        with mock.patch.object(_TOOLS, "execute",
                               side_effect=_counting):
            payload = self._result(_TOOLS.execute(
                "resume_goal", {"goal": self.GOAL}))
        self.assertTrue(payload["ok"], payload)
        self.assertIn("Goal complete: resumed plan steps complete",
                      payload["message"])
        # The outer resume_goal call plus the one remaining plan
        # step, once each, through the real funnel; the
        # already-run step did not re-run.
        self.assertEqual(dispatched, ["resume_goal", "list_plans"])
        record = self.ledger.get_goal(goal_id)
        self.assertEqual(record["state"], "completed")
        self.assertEqual(record["resume_count"], 1)
        self.assertEqual(record["budget_windows_used"], 2)
        self.assertIn("list_plans", record["completed_tools"])

    def test_plan_less_goal_refuses_without_consuming_a_resume(self):
        goal_id = self._seed_interrupted_goal(plan_backed=False)
        payload = self._result(_TOOLS.execute(
            "resume_goal", {"goal": self.GOAL}))
        self.assertFalse(payload["ok"])
        self.assertIn("no saved plan to resume from",
                      payload["message"])
        self.assertEqual(self.dispatched, [])
        # No resume consumed: the record is untouched.
        record = self.ledger.get_goal(goal_id)
        self.assertEqual(record["state"], "paused")
        self.assertEqual(record["resume_count"], 0)


class TestResumeClassificationRouting(unittest.TestCase):
    def test_resume_tools_are_confirm_gated_and_list_is_a_read(self):
        from core.funnel import tools_gate as gate  # noqa: E402
        from core.funnel.tool_classification import (  # noqa: E402
            _FREE_BY_DESIGN, _TIER_TABLE, classify_call)
        for name in ("resume_task", "resume_goal"):
            self.assertIn(name, gate._CONFIRM_GATE_TOOLS)
            self.assertNotIn(name, gate._READ_ONLY_TOOLS)
            self.assertNotIn(name, _FREE_BY_DESIGN)
            self.assertEqual(_TIER_TABLE[name][0], "T2")
            self.assertTrue(classify_call(
                name, {"task": "x"} if name == "resume_task"
                else {"goal": "x"}).needs_confirmation)
        self.assertIn("list_interrupted", gate._READ_ONLY_TOOLS)
        self.assertNotIn("list_interrupted", gate._CONFIRM_GATE_TOOLS)
        from core.funnel.tool_classification import (  # noqa: E402
            classify)
        self.assertEqual(classify("list_interrupted"), "read")

    def test_resume_phrases_rank_the_resume_tools_first(self):
        from core.funnel.toolbox import (  # noqa: E402
            rank_tools_keyword)
        self.assertEqual(
            rank_tools_keyword(_TOOLS, "resume my task")[0],
            "resume_task")
        self.assertEqual(
            rank_tools_keyword(_TOOLS, "resume my goal")[0],
            "resume_goal")
        self.assertEqual(
            rank_tools_keyword(_TOOLS, "what was interrupted")[0],
            "list_interrupted")


class TestLessonVoicePath(unittest.TestCase):
    """10e-inspect/forget-lesson: 'list lessons' + 'forget a
    lesson' reach the playbook store through the funnel."""

    def setUp(self):
        import pathlib
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.book = _Book(
            pathlib.Path(self._tmp.name) / "playbooks.json")
        self.book.add("morning notes",
                      [{"tool": "open_app", "args": {"app": "word"},
                        "description": "open word"}],
                      proof_job_id="task:1")
        self.book.add("evening notes",
                      [{"tool": "open_app", "args": {"app": "word"},
                        "description": "open word"},
                       {"tool": "read_file", "args": {},
                        "description": "read the notes"}],
                      proof_job_id="task:2")
        _lesson_mod._LESSON_INJECT.update({"playbook": self.book})
        _reset_budget()

    def tearDown(self):
        _lesson_mod._LESSON_INJECT.clear()
        _reset_budget()

    def _result(self, outcome):
        self.assertEqual(outcome.get("status"), "success",
                         "tool refused: %r" % (outcome,))
        return json.loads(outcome.get("result") or "{}")

    def test_list_lessons_names_both(self):
        payload = self._result(_TOOLS.execute("list_lessons", {}))
        self.assertTrue(payload["ok"])
        self.assertIn("morning notes", payload["message"])
        self.assertIn("evening notes", payload["message"])
        self.assertEqual(len(payload["lessons"]), 2)
        by_name = {entry["name"]: entry
                   for entry in payload["lessons"]}
        self.assertEqual(by_name["morning notes"]["steps"], 1)
        self.assertEqual(by_name["evening notes"]["steps"], 2)

    def test_forget_lesson_removes_it_from_store_and_disk(self):
        payload = self._result(_TOOLS.execute(
            "forget_lesson", {"lesson": "morning notes"}))
        self.assertTrue(payload["ok"], payload)
        self.assertIn("Forgot the lesson 'morning notes'",
                      payload["message"])
        listed = self._result(_TOOLS.execute("list_lessons", {}))
        self.assertEqual(
            [entry["name"] for entry in listed["lessons"]],
            ["evening notes"])
        # The delete persisted: a fresh store on the same file
        # no longer has it (PlaybookStore loads explicitly — the
        # constructor starts empty, load() reads the file).
        import pathlib
        fresh = _Book(pathlib.Path(self._tmp.name)
                      / "playbooks.json")
        fresh.load()
        self.assertEqual([entry["name"] for entry in
                          fresh.list_lessons()], ["evening notes"])

    def test_forget_unknown_lesson_refuses_honestly(self):
        payload = self._result(_TOOLS.execute(
            "forget_lesson", {"lesson": "no such lesson"}))
        self.assertFalse(payload["ok"])
        self.assertIn("No lesson called 'no such lesson'",
                      payload["message"])
        listed = self._result(_TOOLS.execute("list_lessons", {}))
        self.assertEqual(len(listed["lessons"]), 2)

    def test_lesson_phrases_rank_the_lesson_tools_first(self):
        from core.funnel.toolbox import (  # noqa: E402
            rank_tools_keyword)
        self.assertEqual(
            rank_tools_keyword(_TOOLS, "list lessons")[0],
            "list_lessons")
        self.assertEqual(
            rank_tools_keyword(_TOOLS, "forget that lesson")[0],
            "forget_lesson")

    def test_forget_is_confirm_gated_and_list_is_a_read(self):
        from core.funnel import tools_gate as gate  # noqa: E402
        from core.funnel.tool_classification import (  # noqa: E402
            _FREE_BY_DESIGN, _TIER_TABLE, classify, classify_call)
        self.assertIn("forget_lesson", gate._CONFIRM_GATE_TOOLS)
        self.assertNotIn("forget_lesson", gate._READ_ONLY_TOOLS)
        self.assertNotIn("forget_lesson", _FREE_BY_DESIGN)
        self.assertEqual(_TIER_TABLE["forget_lesson"][0], "T2")
        self.assertTrue(classify_call(
            "forget_lesson", {"lesson": "x"}).needs_confirmation)
        self.assertIn("list_lessons", gate._READ_ONLY_TOOLS)
        self.assertNotIn("list_lessons", gate._CONFIRM_GATE_TOOLS)
        self.assertEqual(classify("list_lessons"), "read")


class TestCorrectionHook(unittest.TestCase):
    """10e-correction: a mid-task 'no, open it in Word, not
    Notepad' is captured against the live run, recorded, and
    re-planned — through the typed turn loop and the live
    coordinator holder the voice turns consult."""

    TASK = "morning notes"

    def setUp(self):
        import pathlib
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp = pathlib.Path(self._tmp.name)
        self.ledger = _tl.TaskLedger(path=tmp / "ledger.json")
        self.book = _Book(tmp / "playbooks.json")
        self.book.add(self.TASK,
                      [{"tool": "open_app", "args": {"app": "word"},
                        "description": "open word"}],
                      proof_job_id="task:1")
        # The fact write is faked (the test_10e_learning
        # precedent): the real learn_from_text would file the
        # preference fact in the production facts store.
        self.facts = []

        def _fake_learn(text, source="learned"):
            self.facts.append((text, source))
            return [{"key": "likes_word", "value": text}]

        self._learn_patch = mock.patch(
            "core.memory.learning.learn_from_text", _fake_learn)
        self._learn_patch.start()
        self.addCleanup(self._learn_patch.stop)
        self.coord = _Coord(ledger=self.ledger, playbook=self.book)
        _reset_budget()

    def tearDown(self):
        _tail.clear_live_coordinator(self.coord)
        _reset_budget()

    def _paused_task(self):
        # A task paused at a step boundary: step 1 done, step 2
        # (open Notepad) pending, step 3 future.
        steps = [_tc.StepDef(tool="list_interrupted", args={},
                             label="list what is interrupted"),
                 _tc.StepDef(tool="launch_application",
                             args={"app_name": "Notepad"},
                             label="open Notepad"),
                 _tc.StepDef(tool="list_plans", args={},
                             label="list saved plans")]
        task = self.coord.new_task(self.TASK, "saved_plan", steps)
        task.outcomes.append(_tc.StepOutcome(
            tool="list_interrupted",
            label="list what is interrupted",
            status="success", kind="", message="listed"))
        task._index = 1
        task.state = "paused"
        self.ledger.upsert_task(task)
        return task

    def test_correction_replans_the_pending_step(self):
        task = self._paused_task()
        consumed, message = _tail.check_mid_task_correction(
            self.coord, "No — open it in Word, not Notepad")
        self.assertTrue(consumed)
        self.assertIn("1 remaining step updated", message)
        self.assertIn("Word", message)
        self.assertIn("Notepad", message)
        # The pending step now names Word, the future step is
        # untouched, and the completed step never re-ran.
        self.assertEqual(task.steps[1].args, {"app_name": "Word"})
        self.assertEqual(task.steps[1].label, "open Word")
        self.assertEqual(task.steps[2].args, {})
        self.assertEqual(task.steps[0].args, {})
        # The re-plan persisted to the ledger: a funnel resume
        # rebuilds the corrected steps, not the old ones.
        record = self.ledger.get(task.id)
        self.assertEqual(record["steps"][1]["args"],
                         {"app_name": "Word"})
        # The durable half: playbook note + preference fact.
        entry = self.book._goal_entries[self.TASK]
        self.assertIn("Word instead of Notepad", entry.failure)
        self.assertEqual(len(self.facts), 1)
        self.assertEqual(self.facts[0][1], "learned:correction")
        self.assertIn("I prefer Word over Notepad",
                      self.facts[0][0])

    def test_correction_with_no_live_task_falls_through(self):
        consumed, message = _tail.check_mid_task_correction(
            self.coord, "No — open it in Word, not Notepad")
        self.assertFalse(consumed)
        self.assertIsNone(message)
        self.assertEqual(self.facts, [])

    def test_other_utterance_and_stop_fall_through(self):
        task = self._paused_task()
        for text in ("what time is it", "stop"):
            consumed, message = _tail.check_mid_task_correction(
                self.coord, text)
            self.assertFalse(consumed, text)
            self.assertIsNone(message, text)
        self.assertEqual(task.steps[1].args, {"app_name": "Notepad"})
        self.assertEqual(self.facts, [])

    def test_retract_records_and_consumes_without_a_new_fact(self):
        self._paused_task()
        consumed, _m = _tail.check_mid_task_correction(
            self.coord, "No — open it in Word, not Notepad")
        self.assertTrue(consumed)
        facts_after_correction = len(self.facts)
        consumed, message = _tail.check_mid_task_correction(
            self.coord, "never mind, do it the old way")
        self.assertTrue(consumed)
        self.assertIn("retracted", message)
        # A retraction records the note and writes NO fact.
        self.assertEqual(len(self.facts), facts_after_correction)
        entry = self.book._goal_entries[self.TASK]
        self.assertIn("retracted", entry.failure)

    def test_typed_turn_consumes_the_correction(self):
        task = self._paused_task()

        class _FakeSession:
            def __init__(self, coord):
                self._task_coordinator = coord
                self.posted = []

            def _add_system(self, line):
                self.posted.append(line)

        session = _FakeSession(self.coord)
        handled = _tail.handle_typed_turn(
            session, "No — open it in Word, not Notepad")
        self.assertTrue(handled)
        self.assertEqual(len(session.posted), 1)
        self.assertIn("1 remaining step updated", session.posted[0])
        self.assertEqual(task.steps[1].args, {"app_name": "Word"})

    def test_live_holder_tracks_a_pausing_run(self):
        # A run that pauses mid-way keeps its coordinator live
        # (a paused task is still the task the user is in); a
        # run that settles terminally clears it.
        seen = []

        def _exec(tool, args, cancel_token=None):
            return {"status": "success", "result": "did it"}

        coord = _Coord(ledger=self.ledger, playbook=self.book,
                       executor=_exec)
        task = coord.new_task(
            self.TASK, "saved_plan",
            [_tc.StepDef(tool="list_interrupted", args={},
                         label="list what is interrupted"),
             _tc.StepDef(tool="list_plans", args={},
                         label="list saved plans")])

        def _on_step(_task, _outcome):
            seen.append(_tail.live_coordinator())
            coord.pause_task(task.id)

        receipt = coord.run_task(task, on_step=_on_step)
        self.assertEqual(receipt.state, "paused")
        self.assertEqual(seen, [coord])
        self.assertIs(_tail.live_coordinator(), coord)
        self.assertIs(coord.live_task(), task)
        # A second, completing run notes itself then clears
        # itself — and the first coordinator's stale clear
        # would not have wiped it (identity-checked).
        task2 = coord.new_task(
            "second", "saved_plan",
            [_tc.StepDef(tool="list_interrupted", args={},
                         label="list")])
        receipt2 = coord.run_task(task2)
        self.assertEqual(receipt2.state, "completed")
        self.assertIsNone(_tail.live_coordinator())


if __name__ == "__main__":
    unittest.main()
