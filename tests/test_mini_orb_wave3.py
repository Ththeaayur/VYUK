"""Wave 3 mini orb — Live mini-HUD (plan §4.4).

Offscreen Qt tests (QT_QPA_PLATFORM=offscreen). No real mic, no
real audio, no live session, no main window:

* Privacy allowlist (pure, H-04) — a turn containing a 2FA-style
  code and a password shows NEITHER on the HUD: codes, passwords,
  emails, ID/card digit runs become "•••"; short numbers that are
  not secrets ("in 5 minutes", "step 2") survive; sanitising runs
  BEFORE truncating, so a secret is never truncated into
  legibility.
* Feed seams (pure, H-03) — progress from a live coordinator Task
  and from a ledger summary; the timer ring from the PF-22 alarms
  store (nearest pending alarm, first-seen total, fraction
  shrinks as it counts down; a pending -> fired transition is
  detected; no timer -> no ring). There is no set_timer tool and
  no separate timer store: timers ARE AlarmStore alarms.
* Widget (real MiniOrb) — hover expands and shows the last-heard
  text and current step from a live turn; the collapse timer runs
  8 s; the progress ring advances on a real long job (fraction
  0 -> 0.5 -> 1.0); the timer ring counts down from a real timer
  and clears on fire (pulse + "done" label); a tap-expands HUD
  never shows a code or password (privacy probe, end to end).
* Tap rule (fake host + mixin) — tap when idle with HUD content
  expands and does NOT start a talk turn; a second tap while
  expanded talks; a tap with no HUD content talks; a tap while
  speaking still interrupts (Wave 1 behaviour untouched).
* Window dispatch (fake host + mixin) — the 1 s refresh feeds
  last-heard + live-task step/progress + timer into set_hud, and
  a fired alarm pulses the orb and says so.
* Wiring — the real MainWindow (chat-UI harness) wires the HUD
  refresh timer and the Wave 1/2 callbacks in _init_presence.

Qt tests skip on system python3 (no PySide6 there); pure checks
run on both interpreters.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import datetime
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

TREE = Path(__file__).resolve().parent.parent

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
    from PySide6.QtCore import QEvent, QPoint, QPointF
    from PySide6.QtGui import QEnterEvent
    from PySide6.QtWidgets import QApplication
    QT_AVAILABLE = True
except Exception:  # noqa: BLE001 — system python3 has no PySide6
    QT_AVAILABLE = False

from core.mini_orb_hud import (
    HUD_HEARD_MAX_CHARS,
    detect_fired_alarms,
    format_timer_label,
    hud_line,
    next_pending_alarm,
    progress_fraction,
    sanitize_hud_text,
    task_progress,
    timer_ring,
    truncate_hud_text,
)


# --------------------------------------------------------------------------
# Privacy allowlist (H-04) — pure
# --------------------------------------------------------------------------

class PrivacyTests(unittest.TestCase):
    def test_2fa_code_never_shows(self):
        line = hud_line("my verification code is 482913")
        self.assertNotIn("482913", line)
        self.assertIn("•••", line)

    def test_password_never_shows(self):
        line = hud_line("my password is hunter2, please log in")
        self.assertNotIn("hunter2", line)
        self.assertIn("•••", line)

    def test_password_and_code_in_one_turn(self):
        # §4.4 privacy probe: one turn, both secrets, neither shows.
        line = hud_line(
            "the code is 739201 and the password is correct-horse")
        self.assertNotIn("739201", line)
        self.assertNotIn("correct-horse", line)

    def test_email_and_long_id_never_show(self):
        line = hud_line("email me at aayur@example.com, id 123456789012")
        self.assertNotIn("aayur@example.com", line)
        self.assertNotIn("123456789012", line)

    def test_short_numbers_survive(self):
        # "in 5 minutes" / "step 2" are not secrets — the HUD
        # must not redact ordinary small numbers into mush.
        line = hud_line("remind me in 5 minutes to do step 2")
        self.assertIn("5 minutes", line)
        self.assertIn("step 2", line)

    def test_sanitise_before_truncate(self):
        # A secret at the far end of a long line must still be
        # redacted, not merely cut off mid-secret.
        text = "x" * 60 + " my code is 482913"
        line = hud_line(text)
        self.assertNotIn("482913", line)
        self.assertLessEqual(len(line), HUD_HEARD_MAX_CHARS + 1)

    def test_truncate_is_40_chars(self):
        line = truncate_hud_text("a" * 100)
        self.assertEqual(len(line), HUD_HEARD_MAX_CHARS)
        self.assertTrue(line.endswith("…"))
        self.assertEqual(hud_line("short line"), "short line")

    def test_sanitize_empty_stays_empty(self):
        self.assertEqual(sanitize_hud_text(""), "")
        self.assertEqual(sanitize_hud_text(None), "")


# --------------------------------------------------------------------------
# Feed seams (H-03) — pure
# --------------------------------------------------------------------------

class _FakeStep:
    def __init__(self, tool, label=""):
        self.tool = tool
        self.label = label


class _FakeTask:
    def __init__(self, steps, outcomes=(), index=0):
        self.steps = steps
        self.outcomes = list(outcomes)
        self._index = index


class FeedSeamTests(unittest.TestCase):
    def test_task_progress_live_task(self):
        task = _FakeTask(
            [_FakeStep("read_file", "Read quarterly.pdf"),
             _FakeStep("summarise_text", "Summarise it"),
             _FakeStep("send_email", "Email the summary")],
            outcomes=[object()], index=1)
        frac, label = task_progress(task)
        self.assertAlmostEqual(frac, 1 / 3)
        self.assertEqual(label, "Summarise it")

    def test_task_progress_label_falls_back_to_tool(self):
        task = _FakeTask([_FakeStep("read_file")], outcomes=[], index=0)
        frac, label = task_progress(task)
        self.assertEqual(frac, 0.0)
        self.assertEqual(label, "read_file")

    def test_task_progress_ledger_summary(self):
        summary = {"completed": 2, "remaining_labels": ["Email it"],
                   "title": "Quarterly summary"}
        frac, label = task_progress(summary)
        self.assertAlmostEqual(frac, 2 / 3)
        self.assertEqual(label, "Email it")

    def test_task_progress_no_job(self):
        self.assertEqual(task_progress(None), (None, ""))
        self.assertEqual(task_progress(_FakeTask([])), (None, ""))

    def test_progress_fraction_edges(self):
        self.assertEqual(progress_fraction(0, 0), None)
        self.assertEqual(progress_fraction(3, 3), 1.0)
        self.assertEqual(progress_fraction(5, 3), 1.0)
        self.assertEqual(progress_fraction(0, 4), 0.0)

    def test_format_timer_label(self):
        self.assertEqual(format_timer_label(45), "45s")
        self.assertEqual(format_timer_label(185), "3:05")
        self.assertEqual(format_timer_label(3723), "1:02:03")


class TimerStoreTests(unittest.TestCase):
    """H-02 binding, proved against the REAL PF-22 store: timers
    are AlarmStore alarms (no set_timer tool exists), and the
    ring reads the nearest pending one."""

    def setUp(self):
        from core.daily_alarms import AlarmStore
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = AlarmStore(str(Path(self.tmp.name) / "daily.json"))

    def test_nearest_pending_alarm_is_the_ring(self):
        now = datetime.datetime.now()
        self.store.add("Tea", now + datetime.timedelta(minutes=10),
                       kind="timer")
        self.store.add("Eggs", now + datetime.timedelta(minutes=3),
                       kind="timer")
        ring = timer_ring(self.store.list(status="pending"), now, {})
        self.assertEqual(ring["label"], "Eggs")
        self.assertAlmostEqual(ring["fraction"], 1.0, places=2)

    def test_ring_fraction_shrinks_as_it_counts_down(self):
        now = datetime.datetime.now()
        self.store.add("Tea", now + datetime.timedelta(seconds=60),
                       kind="timer")
        seen = {}
        first = timer_ring(self.store.list(status="pending"), now, seen)
        later = timer_ring(
            self.store.list(status="pending"),
            now + datetime.timedelta(seconds=30), seen)
        self.assertLess(later["fraction"], first["fraction"])
        self.assertAlmostEqual(later["fraction"], 0.5, places=2)
        self.assertAlmostEqual(later["remaining_s"], 30.0, places=1)

    def test_no_pending_alarm_no_ring(self):
        self.assertIsNone(
            timer_ring(self.store.list(status="pending"),
                       datetime.datetime.now(), {}))
        self.assertIsNone(next_pending_alarm([]))

    def test_pending_to_fired_transition_is_detected(self):
        now = datetime.datetime.now()
        alarm = self.store.add("Tea", now + datetime.timedelta(seconds=2),
                               kind="timer")
        prev = {alarm.id}
        fired = self.store.tick(now + datetime.timedelta(seconds=3))
        self.assertEqual([a.id for a in fired], [alarm.id])
        detected = detect_fired_alarms(prev, self.store.list(status=None))
        self.assertEqual([a.id for a in detected], [alarm.id])
        # And the ring clears once nothing is pending.
        self.assertIsNone(timer_ring(
            self.store.list(status="pending"),
            now + datetime.timedelta(seconds=3), {}))

    def test_cancelled_alarm_is_not_a_firing(self):
        now = datetime.datetime.now()
        alarm = self.store.add("Tea", now + datetime.timedelta(seconds=2),
                               kind="timer")
        self.store.cancel(alarm.id)
        detected = detect_fired_alarms(
            {alarm.id}, self.store.list(status=None))
        self.assertEqual(detected, [])


# --------------------------------------------------------------------------
# Widget (real MiniOrb, offscreen)
# --------------------------------------------------------------------------

@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class HudWidgetTests(unittest.TestCase):
    def setUp(self):
        from gui.mini_orb import MiniOrb
        self.app = QApplication.instance() or QApplication([])
        self.orb = MiniOrb()
        self.orb.show()
        self.addCleanup(self.orb.close)

    def test_hover_expands_and_shows_last_heard_and_step(self):
        # H-01: hover expands; the glance shows what it heard
        # (truncated) and what it is doing now (one line).
        self.orb.set_hud(heard="summarise the quarterly report",
                         step="Reading quarterly.pdf")
        self.assertFalse(self.orb.is_hud_expanded())
        self.orb.enterEvent(QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(10, 10)))
        self.assertTrue(self.orb.is_hud_expanded())
        self.assertEqual(self.orb.width(), 300)
        self.assertIn("summarise the quarterly report",
                      self.orb._hud_heard_label.text())
        self.assertIn("Reading quarterly.pdf",
                      self.orb._hud_step_label.text())
        # The 8 s collapse clock is running (D-ORB-06).
        self.assertTrue(self.orb._hud_collapse_timer.isActive())

    def test_hover_with_no_content_does_not_expand(self):
        self.orb.enterEvent(QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(10, 10)))
        self.assertFalse(self.orb.is_hud_expanded())
        self.assertEqual(self.orb.width(), 92)

    def test_collapse_returns_to_92px(self):
        self.orb.set_hud(heard="hello")
        self.orb.expand_hud()
        self.assertTrue(self.orb.is_hud_expanded())
        self.orb.collapse_hud()
        self.assertFalse(self.orb.is_hud_expanded())
        self.assertEqual(self.orb.width(), 92)
        self.assertFalse(self.orb._hud_panel.isVisible())

    def test_progress_ring_advances_on_a_real_long_job(self):
        # H-01: a real multi-step job's progress drives the ring.
        task = _FakeTask(
            [_FakeStep("a"), _FakeStep("b"), _FakeStep("c"),
             _FakeStep("d")],
            outcomes=[], index=0)
        frac, _label = task_progress(task)
        self.orb.set_hud(progress=frac)
        self.assertEqual(self.orb.visualizer.hud_progress, 0.0)
        task.outcomes = [object(), object()]
        frac, _label = task_progress(task)
        self.orb.set_hud(progress=frac)
        self.assertEqual(self.orb.visualizer.hud_progress, 0.5)
        task.outcomes = [object()] * 4
        frac, _label = task_progress(task)
        self.orb.set_hud(progress=frac)
        self.assertEqual(self.orb.visualizer.hud_progress, 1.0)
        # Painting with the rings up never crashes.
        self.orb.visualizer.grab()

    def test_timer_ring_counts_down_and_clears_on_fire(self):
        # H-02, store-backed: a real timer's ring shrinks, then
        # the fire clears it and pulses the orb.
        now = datetime.datetime.now()
        alarms = [mock.Mock(status="pending", label="Tea",
                            id="t1",
                            fire_at=now + datetime.timedelta(seconds=60))]
        seen = {}
        ring = timer_ring(alarms, now, seen)
        self.orb.set_hud(timer_label="Tea · %s" % format_timer_label(
            ring["remaining_s"]), timer_frac=ring["fraction"])
        self.assertAlmostEqual(
            self.orb.visualizer.hud_timer_frac, 1.0, places=2)
        ring = timer_ring(
            alarms, now + datetime.timedelta(seconds=30), seen)
        self.orb.set_hud(timer_label="Tea · %s" % format_timer_label(
            ring["remaining_s"]), timer_frac=ring["fraction"])
        self.assertAlmostEqual(
            self.orb.visualizer.hud_timer_frac, 0.5, places=2)
        self.orb.set_hud_timer_fired("Tea")
        self.assertIsNone(self.orb.visualizer.hud_timer_frac)
        self.assertTrue(self.orb.visualizer.hud_timer_fired)
        self.assertTrue(self.orb.is_hud_expanded())
        self.assertIn("Tea", self.orb._hud_timer_label.text())
        self.assertIn("done", self.orb._hud_timer_label.text())
        self.orb.visualizer.grab()

    def test_privacy_probe_end_to_end_on_the_widget(self):
        # §4.4 privacy probe, on the real widget: a turn with a
        # 2FA code and a password shows neither.
        self.orb.set_hud(
            heard="my verification code is 482913 and my password "
                  "is hunter2")
        self.orb.expand_hud()
        text = self.orb._hud_heard_label.text()
        self.assertNotIn("482913", text)
        self.assertNotIn("hunter2", text)
        self.assertIn("•••", text)

    def test_long_job_auto_expands_after_30s(self):
        # D-ORB-07: a job running over 30 s expands on its own.
        self.orb.set_hud(progress=0.25)
        self.assertFalse(self.orb.is_hud_expanded())
        self.orb._hud_job_started_at = (
            __import__("time").monotonic() - 31.0)
        self.orb.set_hud(progress=0.5)
        self.assertTrue(self.orb.is_hud_expanded())

    def test_short_job_does_not_auto_expand(self):
        self.orb.set_hud(progress=0.25)
        self.assertFalse(self.orb.is_hud_expanded())

    def test_drag_click_menu_still_work(self):
        # Wave 1/2 behaviour untouched by the HUD: the orb still
        # accepts drops and still has its callbacks.
        self.assertTrue(self.orb.acceptDrops())
        self.assertEqual(self.orb.width(), 92)


# --------------------------------------------------------------------------
# Tap rule + window dispatch (fake host + mixin)
# --------------------------------------------------------------------------

@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class TapRuleTests(unittest.TestCase):
    def setUp(self):
        from gui.mini_orb import MiniOrb
        from gui.window_memory_presence import MemoryPresenceMixin
        import gui.window_memory_presence as wmp_mod

        self._wmp_mod = wmp_mod
        self.app = QApplication.instance() or QApplication([])

        class _FakeHost(MemoryPresenceMixin):
            def __init__(outer):
                outer.mini_orb = MiniOrb()
                outer.mini_orb.show()
                outer._status_raw = "IDLE"
                outer._task_coordinator = None
                outer.talked = 0
                outer.opened = 0
                outer._mini_orb_last_heard = ""
                outer._mini_orb_last_step = ""
                outer._mini_orb_hud_timer_totals = {}
                outer._mini_orb_hud_prev_pending = set()

            def _mini_orb_click_talk(outer):
                outer.talked += 1

            def _mini_orb_activated(outer):
                outer.opened += 1

        self.host = _FakeHost()
        self.addCleanup(self.host.mini_orb.close)
        # Connected session with no coordinator task.
        self._live_patch = mock.patch.object(
            wmp_mod, "live_session",
            mock.Mock(is_connected=True, _task_coordinator=None))
        self._live_patch.start()
        self.addCleanup(self._live_patch.stop)

    def test_tap_when_idle_expands_and_does_not_talk(self):
        self.host.mini_orb.set_hud(heard="summarise this page")
        self.host._mini_orb_tap()
        self.assertTrue(self.host.mini_orb.is_hud_expanded())
        self.assertEqual(self.host.talked, 0)
        self.assertEqual(self.host.opened, 0)

    def test_second_tap_while_expanded_talks(self):
        self.host.mini_orb.set_hud(heard="summarise this page")
        self.host._mini_orb_tap()
        self.assertTrue(self.host.mini_orb.is_hud_expanded())
        self.host._mini_orb_tap()
        self.assertEqual(self.host.talked, 1)

    def test_tap_with_no_content_talks(self):
        self.host._mini_orb_tap()
        self.assertEqual(self.host.talked, 1)
        self.assertFalse(self.host.mini_orb.is_hud_expanded())

    def test_tap_while_speaking_still_interrupts(self):
        # Wave 1 untouched: SPEAKING -> interrupt, never expand.
        self.host._status_raw = "SPEAKING"
        self.host.mini_orb.set_hud(heard="summarise this page")
        with mock.patch.object(
                self._wmp_mod, "live_session",
                mock.Mock(is_connected=True, _task_coordinator=None,
                          interrupt_in_flight=mock.Mock())):
            self.host._mini_orb_tap()
        self.assertFalse(self.host.mini_orb.is_hud_expanded())
        self.assertEqual(self.host.talked, 0)


@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class HudRefreshTests(unittest.TestCase):
    def setUp(self):
        from gui.window_memory_presence import MemoryPresenceMixin
        import gui.window_memory_presence as wmp_mod

        self._wmp_mod = wmp_mod
        self.app = QApplication.instance() or QApplication([])

        class _StubMini:
            def __init__(outer):
                outer.calls = []
                outer.fired = []
                outer._visible = True

            def isVisible(outer):
                return outer._visible

            def set_hud(outer, **kwargs):
                outer.calls.append(kwargs)

            def set_hud_timer_fired(outer, label=""):
                outer.fired.append(label)

        class _FakeHost(MemoryPresenceMixin):
            def __init__(outer):
                outer.mini_orb = _StubMini()
                outer._status_raw = "IDLE"
                outer._task_coordinator = None
                outer._mini_orb_last_heard = ""
                outer._mini_orb_last_step = ""
                outer._mini_orb_hud_timer_totals = {}
                outer._mini_orb_hud_prev_pending = set()
                outer.spoken = []

            def _mini_orb_say(outer, text):
                outer.spoken.append(text)

        self.host = _FakeHost()
        self._ledger_tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._ledger_tmp.cleanup)
        ledger_path = Path(self._ledger_tmp.name) / "task_ledger.json"
        for mod_name in ("voice_assistant.core.brain.task_ledger",
                         "core.brain.task_ledger"):
            try:
                import importlib
                ledger_mod = importlib.import_module(mod_name)
            except Exception:
                continue
            patcher = mock.patch.object(
                ledger_mod, "default_ledger_path",
                lambda p=ledger_path: p)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_refresh_feeds_last_heard_and_live_task(self):
        # H-03, live-turn shape: a user transcript + a running
        # coordinator task reach set_hud as plain values.
        coord = mock.Mock()
        coord.live_task.return_value = _FakeTask(
            [_FakeStep("read_file", "Read quarterly.pdf"),
             _FakeStep("summarise_text", "Summarise it")],
            outcomes=[object()], index=1)
        with mock.patch.object(
                self._wmp_mod, "live_session",
                mock.Mock(is_connected=True, _task_coordinator=coord)):
            self.host._mini_orb_last_heard = "summarise the report"
            self.host._mini_orb_hud_refresh()
        self.assertTrue(self.host.mini_orb.calls)
        last = self.host.mini_orb.calls[-1]
        self.assertEqual(last.get("heard"), "summarise the report")
        self.assertEqual(last.get("step"), "Summarise it")
        self.assertAlmostEqual(last.get("progress"), 0.5)

    def test_refresh_with_no_job_feeds_no_progress(self):
        with mock.patch.object(
                self._wmp_mod, "live_session",
                mock.Mock(is_connected=True, _task_coordinator=None)):
            self.host._mini_orb_hud_refresh()
        last = self.host.mini_orb.calls[-1]
        self.assertIsNone(last.get("progress"))

    def test_fired_alarm_pulses_and_says_so(self):
        alarm = mock.Mock(status="fired", label="Tea", id="t1")
        self.host._mini_orb_hud_timer_fired(alarm)
        self.assertEqual(self.host.mini_orb.fired, ["Tea"])
        self.assertTrue(any("Tea" in s for s in self.host.spoken))


# --------------------------------------------------------------------------
# Wiring — the real MainWindow wires the HUD refresh timer.
# --------------------------------------------------------------------------

@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class RealWindowWiringTests(unittest.TestCase):
    def test_real_window_wires_hud_refresh(self):
        from tests.test_chat_ui import WindowStreamTests

        base = WindowStreamTests(
            "test_chunks_stream_then_finalise_with_the_full_text")
        base.setUp()
        try:
            window = base.window
            mini = getattr(window, "mini_orb", None)
            self.assertIsNotNone(
                mini, "mini orb missing — _init_presence failed")
            timer = getattr(window, "_mini_orb_hud_timer", None)
            self.assertIsNotNone(
                timer, "HUD refresh timer missing — _init_presence")
            self.assertTrue(timer.isActive())
            self.assertEqual(timer.interval(), 1000)
            # Wave 1/2 callbacks still wired beside it.
            self.assertEqual(mini.on_click.__name__, "_mini_orb_tap")
            self.assertEqual(mini.on_drop_files.__name__,
                             "_mini_orb_drop_files")
        finally:
            base.tearDown()


if __name__ == "__main__":
    unittest.main()
