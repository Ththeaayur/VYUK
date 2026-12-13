"""Wave 1 mini orb — Talk + Stop gestures (plan §4.2).

Offscreen Qt tests (QT_QPA_PLATFORM=offscreen). No real mic, no real
audio, no live session, no main window:

* Gesture matrix — a real MiniOrb, synthetic mouse events: click
  talks (main window does NOT open), double-click opens (no talk
  turn), hold is PTT (release ends it), drag moves (no talk),
  3 px is still a tap, a hold never moves the orb.
* Window dispatch — the presence mixin's handlers on a fake host
  (the seams the other MainWindow mixins provide are recorders):
  tap talks / interrupts / stops by state, disconnected opens,
  stop works with the brain down.
* Stop — a REAL TurnCoordinator running a REAL multi-step file
  task (copy in chunks, append, copy again — real files, real
  executor, real tokens): tap mid-step cancels the live step
  tokens, the task ends cancelled, later steps never run. A second
  chain whose step ignores its token proves the honest
  "stopped locally" report.
* PTT budget — the real PushToTalk state machine: a first partial
  inside 500 ms is within budget, one after it is reported as a
  miss, never hidden.

Qt tests skip on system python3 (no PySide6 there); AST checks run
on both interpreters.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import importlib
import shutil
import sys
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

TREE = Path(__file__).resolve().parent.parent

# T-3 (debug pass): gui modules import the frozen voice_assistant.*
# package names — the alias is registered at runtime by
# doctor._register_package(), so tests register it themselves.
# Snapshot/restore discipline (L3): register only keys that are
# absent, and tearDownModule removes exactly the keys this module
# added — never delete-all.
_ADDED_VA_MODULES = []


def setUpModule():
    for key, path in (
        ("voice_assistant", str(TREE)),
        ("voice_assistant.core", str(TREE / "core")),
        ("voice_assistant.gui", str(TREE / "gui")),
    ):
        if key not in sys.modules:
            pkg = types.ModuleType(key)
            pkg.__path__ = [path]
            sys.modules[key] = pkg
            _ADDED_VA_MODULES.append(key)


def tearDownModule():
    for key in _ADDED_VA_MODULES:
        if not any(name.startswith(key + ".")
                   for name in sys.modules):
            sys.modules.pop(key, None)
    _ADDED_VA_MODULES.clear()


try:
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    _QT_IMPORTABLE = True
except Exception:  # noqa: BLE001 — system python3 has no PySide6
    _QT_IMPORTABLE = False


def _qt_available():
    if not _QT_IMPORTABLE:
        return False
    try:
        if QApplication.instance() is None:
            QApplication([])
        return True
    except Exception:  # noqa: BLE001
        return False


QT_AVAILABLE = _qt_available()

from core.brain import task_cancel as task_cancel_mod
from core.brain.task_coordinator import TurnCoordinator


def _src(rel):
    return (TREE / rel).read_text(encoding="utf-8")


# The gui imports live inside the test setup, not at module top:
# gui modules import the frozen voice_assistant.* names, whose alias
# is only registered by setUpModule above — a top-level import here
# would run before it exists.


# --------------------------------------------------------------------------
# Gesture matrix — a real MiniOrb, synthetic mouse events
# --------------------------------------------------------------------------

@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class GestureMatrixTests(unittest.TestCase):
    def setUp(self):
        import gui.mini_orb as mini_orb_mod
        from gui.mini_orb import MiniOrb

        self._mini_orb_mod = mini_orb_mod
        self._app = QApplication.instance() or QApplication([])
        # The drag path persists the position to QSettings — record
        # it instead of writing the real user settings in a test.
        self.persisted = []
        self._persist_patch = mock.patch.object(
            mini_orb_mod, "qsettings_set_noted",
            lambda key, value: self.persisted.append((key, value)))
        self._persist_patch.start()
        self.addCleanup(self._persist_patch.stop)
        self.orb = MiniOrb()
        self.orb.show()
        QApplication.processEvents()
        self.calls = {"click": [], "double_click": [], "ptt_press": [],
                      "ptt_release": []}
        self.orb.on_click = lambda: self.calls["click"].append(time.monotonic())
        self.orb.on_double_click = lambda: self.calls["double_click"].append(
            time.monotonic())
        self.orb.on_ptt_press = lambda: self.calls["ptt_press"].append(
            time.monotonic())
        self.orb.on_ptt_release = lambda: self.calls["ptt_release"].append(
            time.monotonic())

    def tearDown(self):
        try:
            self.orb.close()
        except Exception:  # noqa: BLE001
            pass

    def _centre(self):
        return QPoint(46, 46)

    def test_click_fires_tap_only_main_does_not_open(self):
        # T-01/T-05: a quick press-release is one tap — and nothing else.
        QTest.mouseClick(self.orb, Qt.MouseButton.LeftButton,
                         pos=self._centre())
        self.assertEqual(self.calls["click"], [])  # not yet: the tap
        self.assertEqual(self.calls["double_click"], [])  # waits out
        self.assertEqual(self.calls["ptt_press"], [])  # the interval
        QTest.qWait(QApplication.doubleClickInterval() + 200)
        self.assertEqual(len(self.calls["click"]), 1)
        self.assertEqual(self.calls["double_click"], [])
        self.assertEqual(self.calls["ptt_press"], [])
        self.assertEqual(self.calls["ptt_release"], [])

    def test_double_click_opens_no_talk_turn(self):
        # T-03/T-05: two quick presses open — never two talk turns.
        QTest.mouseDClick(self.orb, Qt.MouseButton.LeftButton,
                          pos=self._centre())
        self.assertEqual(len(self.calls["double_click"]), 1)
        self.assertEqual(self.calls["ptt_press"], [])
        QTest.qWait(QApplication.doubleClickInterval() + 200)
        self.assertEqual(self.calls["click"], [])
        self.assertEqual(self.calls["ptt_release"], [])

    def test_hold_600ms_is_ptt_release_ends_turn(self):
        # T-02/T-05: press-and-hold (no move) holds the mic open;
        # release ends the turn. No tap, no open.
        QTest.mousePress(self.orb, Qt.MouseButton.LeftButton,
                         pos=self._centre())
        QTest.qWait(600)
        self.assertEqual(len(self.calls["ptt_press"]), 1)
        self.assertEqual(self.calls["click"], [])
        self.assertEqual(self.calls["double_click"], [])
        QTest.mouseRelease(self.orb, Qt.MouseButton.LeftButton,
                           pos=self._centre())
        self.assertEqual(len(self.calls["ptt_release"]), 1)
        QTest.qWait(QApplication.doubleClickInterval() + 200)
        self.assertEqual(self.calls["click"], [])

    def test_drag_10px_moves_orb_no_talk(self):
        # T-05: press + 10 px move is a drag — the orb moves, the
        # position persists, nothing talks.
        before = self.orb.pos()
        QTest.mousePress(self.orb, Qt.MouseButton.LeftButton,
                         pos=self._centre())
        QTest.mouseMove(self.orb, pos=QPoint(56, 46))
        QTest.mouseRelease(self.orb, Qt.MouseButton.LeftButton,
                           pos=QPoint(56, 46))
        self.assertEqual(self.orb.pos() - before, QPoint(10, 0))
        self.assertEqual(
            [k for k, _v in self.persisted], ["mini_orb/pos"])
        QTest.qWait(QApplication.doubleClickInterval() + 200)
        self.assertEqual(self.calls["click"], [])
        self.assertEqual(self.calls["ptt_press"], [])
        self.assertEqual(self.calls["double_click"], [])

    def test_drag_3px_is_still_a_tap(self):
        # T-05: 3 px is under the 4 px threshold — a tap, not a drag.
        before = self.orb.pos()
        QTest.mousePress(self.orb, Qt.MouseButton.LeftButton,
                         pos=self._centre())
        QTest.mouseMove(self.orb, pos=QPoint(49, 46))
        QTest.mouseRelease(self.orb, Qt.MouseButton.LeftButton,
                           pos=QPoint(49, 46))
        self.assertEqual(self.orb.pos(), before)
        self.assertEqual(self.persisted, [])
        QTest.qWait(QApplication.doubleClickInterval() + 200)
        self.assertEqual(len(self.calls["click"]), 1)
        self.assertEqual(self.calls["ptt_press"], [])

    def test_hold_never_moves_orb(self):
        # T-05: a hold must never move the orb, even if the mouse
        # wanders 20 px mid-hold.
        before = self.orb.pos()
        QTest.mousePress(self.orb, Qt.MouseButton.LeftButton,
                         pos=self._centre())
        QTest.qWait(600)
        self.assertEqual(len(self.calls["ptt_press"]), 1)
        QTest.mouseMove(self.orb, pos=QPoint(66, 46))
        QTest.mouseRelease(self.orb, Qt.MouseButton.LeftButton,
                           pos=QPoint(66, 46))
        self.assertEqual(self.orb.pos(), before)
        self.assertEqual(len(self.calls["ptt_release"]), 1)
        self.assertEqual(self.persisted, [])


# --------------------------------------------------------------------------
# Window dispatch — the presence mixin on a fake host
# --------------------------------------------------------------------------

class _MiniStub:
    """Stand-in for a MiniOrb: only the note surface the handlers use."""

    def __init__(self):
        self.notes = []

    def flash_status_note(self, note, ms=2500):
        self.notes.append(note)


@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class WindowDispatchTests(unittest.TestCase):
    def setUp(self):
        from gui.window_memory_presence import MemoryPresenceMixin
        import gui.window_memory_presence as wmp_mod

        self._wmp_mod = wmp_mod
        self._app = QApplication.instance() or QApplication([])

        class _FakeHost(MemoryPresenceMixin):
            """Only the presence mixin, on a host that records the
            seams the other MainWindow mixins provide."""

            def __init__(outer):
                outer._status_raw = "DISCONNECTED"
                outer.mini_orb = _MiniStub()
                outer.calls = []
                outer.spoken = []
                outer.system_lines = []
                outer.activated = 0
                outer.interrupted = []
                outer._task_coordinator = None
                outer._mini_orb_ptt_open = False
                outer._mini_orb_last_interrupt_at = 0.0
                outer._ptt_hold_active = False
                outer._ptt_toggled_on = False
                outer.settings = None

            def _mark_session_provenance(outer, provenance):
                outer.calls.append(("provenance", provenance))

            def _ptt_set_active(outer, active):
                outer.calls.append(("set_active", bool(active)))

            def _ptt_hold_press(outer):
                outer.calls.append(("hold_press",))
                outer._mark_session_provenance("user")
                outer._ptt_hold_active = True
                outer._ptt_set_active(True)

            def _ptt_hold_release(outer):
                outer.calls.append(("hold_release",))
                outer._ptt_hold_active = False
                outer._ptt_set_active(False)

            def _arm_wake_timeout(outer):
                outer.calls.append(("arm_wake_timeout",))

            def turn_ptt_pressed(outer, now=None):
                outer.calls.append(("turn_ptt_pressed",))
                return True

            def turn_ptt_released(outer, now=None):
                outer.calls.append(("turn_ptt_released",))
                return False

            def _mini_orb_activated(outer):
                outer.activated += 1

            def _mini_orb_say(outer, text):
                outer.spoken.append(text)

            def _add_system(outer, text, msg_id=None):
                outer.system_lines.append(text)

        self.host = _FakeHost()
        # The handlers read the module-global live_session: stub it
        # (connected flag + stashed coordinator + the interrupt seam),
        # restored on teardown. The stub's interrupt_in_flight is the
        # recorder — the fake host does NOT override
        # _mini_orb_interrupt_speech, so these tests prove the real
        # mixin method reaches the real LiveSession seam.
        self.live = types.SimpleNamespace(
            is_connected=False, _task_coordinator=None,
            interrupt_in_flight=lambda: self.host.interrupted.append(
                time.monotonic()))
        self._live_patch = mock.patch.object(
            self._wmp_mod, "live_session", self.live)
        self._live_patch.start()
        self.addCleanup(self._live_patch.stop)

    def _connect(self):
        self.live.is_connected = True
        self.host._status_raw = "IDLE"

    def test_tap_connected_starts_listening_main_stays_closed(self):
        # T-01: click -> listening starts, main window does NOT open.
        self._connect()
        self.host._mini_orb_tap()
        self.assertEqual(self.host.activated, 0)
        self.assertIn(("set_active", True), self.host.calls)
        self.assertIn(("turn_ptt_pressed",), self.host.calls)
        self.assertIn(("arm_wake_timeout",), self.host.calls)
        # A click is not a hold: no stranded hold flag.
        self.assertFalse(self.host._ptt_hold_active)
        self.assertFalse(
            getattr(self.host, "_mini_orb_ptt_open", False))

    def test_tap_disconnected_opens_main_no_fake_listen(self):
        # T-01: disconnected -> today's open + connect prompt.
        self.live.is_connected = False
        self.host._status_raw = "DISCONNECTED"
        self.host._mini_orb_tap()
        self.assertEqual(self.host.activated, 1)
        self.assertNotIn(("set_active", True), self.host.calls)
        self.assertNotIn(("turn_ptt_pressed",), self.host.calls)

    def test_ptt_press_release_hold(self):
        # T-02: hold opens the mic via the hold seam + budget clock;
        # release closes it. No main window.
        self._connect()
        self.host._mini_orb_ptt_press()
        self.assertEqual(self.host.activated, 0)
        self.assertIn(("hold_press",), self.host.calls)
        self.assertIn(("turn_ptt_pressed",), self.host.calls)
        self.assertTrue(self.host._mini_orb_ptt_open)
        self.host._mini_orb_ptt_release()
        self.assertIn(("hold_release",), self.host.calls)
        self.assertIn(("turn_ptt_released",), self.host.calls)
        self.assertFalse(self.host._mini_orb_ptt_open)

    def test_ptt_press_disconnected_opens_main(self):
        # T-02: a hold while disconnected never fakes a listen.
        self.live.is_connected = False
        self.host._status_raw = "DISCONNECTED"
        self.host._mini_orb_ptt_press()
        self.assertEqual(self.host.activated, 1)
        self.assertNotIn(("hold_press",), self.host.calls)
        self.assertFalse(
            getattr(self.host, "_mini_orb_ptt_open", False))
        # ... and the matching release is a no-op.
        self.host._mini_orb_ptt_release()
        self.assertNotIn(("hold_release",), self.host.calls)

    def test_tap_speaking_interrupts_no_stop_no_talk(self):
        # T-04: tap during SPEAKING interrupts the speech — and does
        # not stop a chain, start a turn, or open the window.
        self._connect()
        self.host._status_raw = "SPEAKING"
        self.host._mini_orb_tap()
        self.assertEqual(len(self.host.interrupted), 1)
        self.assertEqual(self.host.activated, 0)
        self.assertEqual(self.host.spoken, [])
        self.assertNotIn(("turn_ptt_pressed",), self.host.calls)
        self.assertIn("Interrupted", self.host.mini_orb.notes)

    def test_tap_listening_ends_listen(self):
        # A tap mid-listen ends the listen instead of stacking a turn.
        self._connect()
        self.host._status_raw = "LISTENING"
        self.host._mini_orb_tap()
        self.assertEqual(self.host.activated, 0)
        self.assertNotIn(("turn_ptt_pressed",), self.host.calls)
        self.assertIn(("set_active", False), self.host.calls)
        self.assertIn("Stopped listening", self.host.mini_orb.notes)

    def test_second_tap_within_3s_no_chain_says_nothing_running(self):
        # D-ORB-02 + D-ORB-03: first tap interrupts; a second tap
        # within 3 s is a stop attempt — with nothing running it says
        # so, never a fake stop.
        self._connect()
        self.host._status_raw = "SPEAKING"
        self.host._mini_orb_tap()
        self.assertEqual(len(self.host.interrupted), 1)
        self.host._mini_orb_tap()
        self.assertEqual(len(self.host.interrupted), 2)
        self.assertEqual(self.host.spoken, ["Nothing running."])
        self.assertIn("Nothing running", self.host.mini_orb.notes)
        self.assertEqual(self.host.activated, 0)


# --------------------------------------------------------------------------
# Stop — a REAL TurnCoordinator running a REAL multi-step file task
# --------------------------------------------------------------------------

def _file_chain(tmpdir, *, honour_token=True):
    """A real chain: step 1 copies a file in chunks (blocking until
    the test taps), step 2 appends a note, step 3 copies again. Real
    coordinator, real executor, real files — the chain genuinely
    runs, and its step token is the real B20 live token.

    honour_token=False: the slow step never reads its token — the
    shape of a step that does not honour stop signals (S-02/D-ORB-14).
    """
    src = Path(tmpdir) / "source.txt"
    src.write_text("chain payload\n" * 100)
    dst = Path(tmpdir) / "copy.txt"
    note = Path(tmpdir) / "appended.txt"
    started = threading.Event()
    release = threading.Event()
    calls = []
    token_cancelled = []

    def _executor(tool, args):
        calls.append(tool)
        if tool == "slow_copy":
            started.set()
            if honour_token:
                # A slow tool that honours its stop token: poll the
                # live token registry the funnel hands the step.
                for _ in range(200):
                    for entries in list(task_cancel_mod._LIVE.values()):
                        for token, _honors in entries:
                            if token.cancelled:
                                token_cancelled.append(True)
                                return {"status": "cancelled",
                                        "kind": None,
                                        "result": "stopped at yield"}
                    if release.wait(0.05):
                        break
            else:
                release.wait(30)  # never reads the token
            shutil.copy(src, dst)
            return {"status": "success", "kind": None, "result": "copied"}
        if tool == "append_note":
            note.write_text("step two ran\n")
            return {"status": "success", "kind": None, "result": "appended"}
        if tool == "copy_again":
            shutil.copy(src, Path(tmpdir) / "copy2.txt")
            return {"status": "success", "kind": None,
                    "result": "copied again"}
        return {"status": "success", "kind": None, "result": "ok"}

    from core.brain.task_coordinator import StepDef

    coord = TurnCoordinator(executor=_executor)
    task = coord.new_task("wave1 file chain", "saved_plan", [
        StepDef.from_mapping({"tool": "slow_copy", "args": {}}),
        StepDef.from_mapping({"tool": "append_note", "args": {}}),
        StepDef.from_mapping({"tool": "copy_again", "args": {}}),
    ])
    thread = threading.Thread(target=lambda: coord.run_task(task),
                              daemon=True)
    thread.start()
    assert started.wait(10), "slow step never started"
    # The step is live: the coordinator holds it running and the
    # B20 token is registered while it runs.
    assert coord.live_task() is task
    assert task.state == "running"
    assert task_cancel_mod._LIVE.get(task.id), "no live step token"
    return {
        "coord": coord, "task": task, "thread": thread,
        "release": release, "calls": calls,
        "token_cancelled": token_cancelled,
        "dst": dst, "note": note,
    }


@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class StopChainTests(WindowDispatchTests):
    """The window dispatch harness, plus real chains."""

    def test_tap_chain_running_stops_it(self):
        # S-01: tap while a chain runs (THINKING) cancels the live
        # step tokens; the task ends cancelled, later steps never
        # run, the orb + voice confirm, the window stays closed.
        self._connect()
        self.host._status_raw = "THINKING"
        tmpdir = tempfile.mkdtemp(prefix="vyuk-wave1-")
        self.addCleanup(shutil.rmtree, tmpdir, True)
        chain = _file_chain(tmpdir)
        self.live._task_coordinator = chain["coord"]
        self.addCleanup(chain["release"].set)
        self.host._mini_orb_tap()
        chain["thread"].join(timeout=10)
        self.assertFalse(chain["thread"].is_alive())
        self.assertEqual(chain["token_cancelled"], [True])
        self.assertEqual(chain["task"].state, "cancelled")
        self.assertEqual(chain["calls"], ["slow_copy"])
        self.assertFalse(chain["dst"].exists())
        self.assertFalse(chain["note"].exists())
        self.assertEqual(self.host.spoken, ["Stopped."])
        self.assertIn("Stopped.", self.host.system_lines)
        self.assertIn("Stopped", self.host.mini_orb.notes)
        self.assertEqual(self.host.activated, 0)

    def test_second_tap_while_speaking_stops_chain(self):
        # D-ORB-02: first tap interrupts the speech, second tap
        # within 3 s stops the chain.
        self._connect()
        self.host._status_raw = "SPEAKING"
        tmpdir = tempfile.mkdtemp(prefix="vyuk-wave1-")
        self.addCleanup(shutil.rmtree, tmpdir, True)
        chain = _file_chain(tmpdir)
        self.live._task_coordinator = chain["coord"]
        self.addCleanup(chain["release"].set)
        self.host._mini_orb_tap()
        self.assertEqual(len(self.host.interrupted), 1)
        self.assertEqual(self.host.spoken, [])
        self.host._mini_orb_tap()
        chain["thread"].join(timeout=10)
        self.assertFalse(chain["thread"].is_alive())
        self.assertEqual(chain["task"].state, "cancelled")
        self.assertEqual(chain["token_cancelled"], [True])
        self.assertEqual(self.host.spoken, ["Stopped."])
        self.assertEqual(self.host.activated, 0)

    def test_stop_with_brain_down_and_no_window(self):
        # S-02: the cloud brain is down (disconnected) and there is
        # no main window at all (the fake host has none) — the stop
        # still lands, locally. The chain check precedes the
        # disconnected check, so a stop is never turned into "open".
        self.live.is_connected = False
        self.host._status_raw = "DISCONNECTED"
        tmpdir = tempfile.mkdtemp(prefix="vyuk-wave1-")
        self.addCleanup(shutil.rmtree, tmpdir, True)
        chain = _file_chain(tmpdir)
        self.live._task_coordinator = chain["coord"]
        self.addCleanup(chain["release"].set)
        self.host._mini_orb_tap()
        chain["thread"].join(timeout=10)
        self.assertFalse(chain["thread"].is_alive())
        self.assertEqual(chain["task"].state, "cancelled")
        self.assertEqual(self.host.spoken, ["Stopped."])
        self.assertEqual(self.host.activated, 0)

    def test_stop_step_that_ignores_token_reports_honestly(self):
        # S-02/D-ORB-14: the cancel lands on the coordinator, but
        # the step never checks its token and keeps running — the
        # verify step says so honestly instead of pretending.
        self._connect()
        self.host._status_raw = "THINKING"
        tmpdir = tempfile.mkdtemp(prefix="vyuk-wave1-")
        self.addCleanup(shutil.rmtree, tmpdir, True)
        chain = _file_chain(tmpdir, honour_token=False)
        self.live._task_coordinator = chain["coord"]
        self.addCleanup(chain["release"].set)
        self.host._mini_orb_tap()
        self.assertEqual(chain["task"].state, "running")
        self.assertEqual(self.host.spoken, ["Stopped."])
        # The 5 s verify timer, invoked directly (the timer itself
        # is armed by the stop; the check is what is proved here).
        self.host._mini_orb_verify_stop(chain["task"].id)
        self.assertIn("Stopped locally — step still running",
                      self.host.mini_orb.notes)
        self.assertIn("Stopped locally. The step is still finishing.",
                      self.host.spoken)
        self.assertTrue(any("may keep working" in line
                            for line in self.host.system_lines))
        chain["release"].set()
        chain["thread"].join(timeout=10)
        self.assertEqual(chain["task"].state, "cancelled")


# --------------------------------------------------------------------------
# PTT budget — the real PushToTalk state machine
# --------------------------------------------------------------------------

class PttBudgetTests(unittest.TestCase):
    def test_first_partial_budget_reported_not_hidden(self):
        # T-02: the 500 ms first-partial budget — inside it passes,
        # past it the miss is reported (within_budget False + the
        # measured latency), never a fabricated pass.
        from gui.window_turns import TurnSurfacesMixin

        class _PTTHost(TurnSurfacesMixin):
            pass

        host = _PTTHost()
        self.assertTrue(host.turn_ptt_pressed(now=1000.0))
        within = host.turn_ptt_first_partial(now=1000.3)
        self.assertEqual(within["within_budget"], True)
        self.assertAlmostEqual(within["latency_s"], 0.3)
        self.assertFalse(host.turn_ptt_released(now=1000.3))
        host.turn_ptt_pressed(now=2000.0)
        missed = host.turn_ptt_first_partial(now=2000.6)
        self.assertEqual(missed["within_budget"], False)
        self.assertAlmostEqual(missed["latency_s"], 0.6)


# --------------------------------------------------------------------------
# Wiring — the window actually wires the Wave 1 callbacks (AST, no Qt)
# --------------------------------------------------------------------------

class WiringTests(unittest.TestCase):
    def test_window_wires_wave1_callbacks(self):
        from gui.window_memory_presence import MemoryPresenceMixin

        src = _src("gui/window_memory_presence.py")
        for line in (
            "mini.on_click = self._mini_orb_tap",
            "mini.on_double_click = self._mini_orb_activated",
            "mini.on_ptt_press = self._mini_orb_ptt_press",
            "mini.on_ptt_release = self._mini_orb_ptt_release",
        ):
            self.assertIn(line, src)
        for name in ("_mini_orb_tap", "_mini_orb_ptt_press",
                     "_mini_orb_ptt_release", "_mini_orb_stop_chain",
                     "_mini_orb_click_talk", "_mini_orb_is_connected",
                     "_mini_orb_verify_stop", "_mini_orb_nothing_running"):
            self.assertTrue(
                callable(getattr(MemoryPresenceMixin, name, None)), name)
        # The PTT entry point is the window's hold seam, shared by
        # the button, the hotkey daemon and the orb.
        conn_src = _src("gui/window_session_connection.py")
        self.assertIn("def _ptt_hold_press(self):", conn_src)
        self.assertIn("def _ptt_hold_release(self):", conn_src)
        self.assertIn("self._ptt_hold_press()", conn_src)
        self.assertIn("self._ptt_hold_release()", conn_src)

    def test_orb_exposes_wave1_callbacks_and_no_fullscreen_hide(self):
        # D-ORB-11 (Wave 5 implements it — the Wave 1 "no
        # fullscreen handling at all" reading is superseded):
        # the stop button must never be hidden in fullscreen.
        # The orb now dims to 0.3 there (set_fullscreen_dim) and
        # stops pulsing; the dim path contains no hide() — the
        # only hide() calls in this file are the HUD panel
        # collapse and the menu's Hide row.
        src = _src("gui/mini_orb.py")
        self.assertIn("def set_fullscreen_dim(self, on)", src)
        self.assertIn("self.setWindowOpacity(0.3)", src)
        import re

        _dim = re.search(
            r"def set_fullscreen_dim\(self, on\):(.*?)\n    def ",
            src, re.S)
        self.assertIsNotNone(_dim, "set_fullscreen_dim body not found")
        self.assertNotIn("hide()", _dim.group(1))
        self.assertIn("self.on_double_click = None", src)
        self.assertIn("self.on_ptt_press = None", src)
        self.assertIn("self.on_ptt_release = None", src)
        self.assertIn("def flash_status_note(self, note", src)
        self.assertIn("def mouseDoubleClickEvent(self, event)", src)


# --------------------------------------------------------------------------
# Real window — the actual MainWindow, built offscreen by the chat-UI
# harness (singletons stubbed, chat store pointed at a temp store),
# so _init_presence runs for real: a typo in a callback name would
# trip its try/except and leave mini_orb None instead of wiring
# Wave 1. (The journey harness alone cannot build the window in
# this environment — its stubbed memory store trips
# window_chat_history len() — pre-existing on clean Wave 0; the
# chat-UI harness is the one that builds a window here.)
# --------------------------------------------------------------------------

@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class RealWindowWiringTests(unittest.TestCase):
    def test_real_window_wires_wave1_orb_callbacks(self):
        from tests.test_chat_ui import WindowStreamTests

        base = WindowStreamTests(
            "test_chunks_stream_then_finalise_with_the_full_text")
        base.setUp()
        try:
            window = base.window
            mini = getattr(window, "mini_orb", None)
            self.assertIsNotNone(
                mini, "mini orb missing — _init_presence failed")
            self.assertEqual(mini.on_click.__name__, "_mini_orb_tap")
            self.assertEqual(mini.on_double_click.__name__,
                             "_mini_orb_activated")
            self.assertEqual(mini.on_open_main.__name__,
                             "_mini_orb_activated")
            self.assertEqual(mini.on_ptt_press.__name__,
                             "_mini_orb_ptt_press")
            self.assertEqual(mini.on_ptt_release.__name__,
                             "_mini_orb_ptt_release")
            # The hold seam the orb calls exists on the real window,
            # beside the PTT budget surface.
            self.assertTrue(callable(getattr(
                window, "_ptt_hold_press", None)))
            self.assertTrue(callable(getattr(
                window, "_ptt_hold_release", None)))
            self.assertTrue(callable(getattr(
                window, "turn_ptt_pressed", None)))
            # The home orb is untouched by this wave: still the
            # shared visualizer, not the mini's module.
            self.assertEqual(
                type(window.visualizer).__module__.split(".")[-1],
                "visualizer")
        finally:
            base.tearDown()
            # The harness shim pops the voice_assistant aliases
            # this module registered in setUpModule — put them back
            # so classes running after this one can still import
            # gui modules (unittest runs classes alphabetically,
            # so this test is not last).
            for key, path in (
                ("voice_assistant", str(TREE)),
                ("voice_assistant.core", str(TREE / "core")),
                ("voice_assistant.gui", str(TREE / "gui")),
            ):
                if key not in sys.modules:
                    pkg = types.ModuleType(key)
                    pkg.__path__ = [path]
                    sys.modules[key] = pkg
                    if key not in _ADDED_VA_MODULES:
                        _ADDED_VA_MODULES.append(key)


if __name__ == "__main__":
    unittest.main()
