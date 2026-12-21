from __future__ import annotations

import datetime
import os
import pathlib
import sys
import types
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if "voice_assistant" not in sys.modules:
    _package = types.ModuleType("voice_assistant")
    _package.__path__ = [str(ROOT)]
    sys.modules["voice_assistant"] = _package


def _app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class ToastCase(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        self.parent = QWidget()
        self.parent.resize(800, 600)
        self.parent.show()
        self.app.processEvents()

    def tearDown(self):
        self.parent.close()
        self.parent.deleteLater()
        self.app.processEvents()


class TestHudToast(ToastCase):
    def test_long_unbroken_text_stays_on_screen(self):
        from voice_assistant.gui.design_system.toasts import HudToast, MAX_WIDTH
        toast = HudToast(self.parent, "x" * 2000, animate=False)
        self.assertTrue(toast.show_at_parent_corner())
        self.app.processEvents()
        self.assertLessEqual(toast.width(), MAX_WIDTH)
        self.assertGreaterEqual(toast.pos().x(), 0)
        self.assertTrue(toast._label.text().endswith("…"))
        self.assertEqual(len(toast.text), 1000)
        self.assertEqual(len(toast.accessibleName()), 1000)

    def test_empty_toast_never_shows(self):
        from voice_assistant.gui.design_system.toasts import HudToast
        for text in ("", "   ", None):
            toast = HudToast(self.parent, text, animate=False)
            self.assertFalse(toast.show_at_parent_corner())
            self.assertFalse(toast.isVisible())

    def test_timer_scales_with_length_and_attention(self):
        from voice_assistant.gui.design_system.toasts import timer_ms, MAX_TIMER_MS
        self.assertEqual(timer_ms("short"), 5000)
        self.assertGreater(timer_ms("word " * 100), 5000)
        self.assertGreater(timer_ms("short", attention=True), 5000)
        self.assertEqual(timer_ms("x" * 100000, attention=True),
                         MAX_TIMER_MS)

    def test_click_dismisses_and_callback_fires_once(self):
        from voice_assistant.gui.design_system.toasts import HudToast
        from PySide6.QtCore import QEvent, QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        toast = HudToast(self.parent, "tap me", animate=False)
        seen = []
        toast.on_dismiss = seen.append
        toast.show_at_parent_corner()
        event = QMouseEvent(QEvent.Type.MouseButtonPress, QPointF(5, 5),
                            Qt.MouseButton.LeftButton,
                            Qt.MouseButton.LeftButton,
                            Qt.KeyboardModifier.NoModifier)
        toast.mousePressEvent(event)
        toast.dismiss()
        self.assertFalse(toast.isVisible())
        self.assertEqual(seen, [toast])

    def test_hover_pauses_timer(self):
        from voice_assistant.gui.design_system.toasts import HudToast
        from PySide6.QtCore import QEvent
        from PySide6.QtGui import QEnterEvent
        from PySide6.QtCore import QPointF
        toast = HudToast(self.parent, "read me", animate=False)
        toast.show_at_parent_corner()
        self.assertTrue(toast._timer.isActive())
        toast.enterEvent(QEnterEvent(QPointF(1, 1), QPointF(1, 1),
                                     QPointF(1, 1)))
        self.assertFalse(toast._timer.isActive())
        toast.leaveEvent(QEvent(QEvent.Type.Leave))
        self.assertTrue(toast._timer.isActive())

    def test_parent_hide_dismisses_toast(self):
        from voice_assistant.gui.design_system.toasts import HudToast
        toast = HudToast(self.parent, "bye", animate=False)
        seen = []
        toast.on_dismiss = seen.append
        toast.show_at_parent_corner()
        self.assertTrue(toast.isVisible())
        self.parent.hide()
        self.assertEqual(seen, [toast])

    def test_hidden_parent_refuses_toast(self):
        from voice_assistant.gui.design_system.toasts import HudToast
        self.parent.hide()
        toast = HudToast(self.parent, "nowhere", animate=False)
        self.assertFalse(toast.show_at_parent_corner())


class TestShowToastQueue(ToastCase):
    def _window(self):
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_chat_bubbles import ChatBubblesMixin

        class Win(ChatBubblesMixin, QWidget):
            def _animate_enabled(self):
                return False

        win = Win()
        win.resize(800, 600)
        win.show()
        self.app.processEvents()
        self.addCleanup(win.close)
        return win

    def test_calm_queues_behind_attention(self):
        win = self._window()
        self.assertTrue(win.show_toast("urgent", attention=True))
        self.assertTrue(win.show_toast("calm"))
        self.assertEqual(win._active_toast.text, "urgent")
        win._active_toast.dismiss()
        self.app.processEvents()
        self.assertEqual(win._active_toast.text, "calm")

    def test_attention_preempts_calm_and_calm_returns(self):
        win = self._window()
        win.show_toast("calm")
        win.show_toast("urgent", attention=True)
        self.assertEqual(win._active_toast.text, "urgent")
        win._active_toast.dismiss()
        self.app.processEvents()
        self.assertEqual(win._active_toast.text, "calm")

    def test_identical_toast_dedupes(self):
        win = self._window()
        win.show_toast("same")
        active = win._active_toast
        win.show_toast("same")
        win.show_toast("other")
        win.show_toast("other")
        self.assertIs(win._active_toast, active)
        self.assertEqual([e[:2] for e in win._toast_queue],
                         [("other", False)])

    def test_flood_bound_drops_oldest_calm_and_counts(self):
        win = self._window()
        win.show_toast("active", attention=True)
        for i in range(8):
            win.show_toast(f"calm {i}")
        self.assertEqual(len(win._toast_queue), 5)
        self.assertEqual(getattr(win, "_toast_dropped", 0), 3)
        self.assertEqual(win._toast_queue[0][:2], ("calm 3", False))

    def test_empty_toast_refused(self):
        win = self._window()
        self.assertFalse(win.show_toast("   "))
        self.assertIsNone(getattr(win, "_active_toast", None))


class TestNotifyUser(unittest.TestCase):
    def setUp(self):
        from core import skills_desktop_prefs as prefs
        self.prefs = prefs
        self.calls = []
        patches = [
            mock.patch.object(prefs, "_is_windows", lambda: True),
            mock.patch.object(
                prefs, "_run",
                lambda cmd, timeout=30: (
                    self.calls.append(cmd[-1]), (0, "", ""))[1]),
            mock.patch.object(prefs, "_notify_quiet_gate",
                              lambda: (True, "")),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        prefs._RECENT_TOASTS.clear()
        prefs._RECENT_TOAST_TIMES.clear()
        prefs._ACTIVE_TAGS.clear()
        self.addCleanup(prefs._RECENT_TOASTS.clear)
        self.addCleanup(prefs._RECENT_TOAST_TIMES.clear)

    def test_quiet_hours_hold_not_show(self):
        with mock.patch.object(
                self.prefs, "_notify_quiet_gate",
                lambda: (False, "quiet hours are on — notifications "
                                "are held until quiet hours end, "
                                "except for alarms.")):
            out = str(self.prefs.notify_user("Hi", "there"))
        self.assertIn("held, not shown", out)
        self.assertEqual(self.calls, [])

    def test_identical_notification_deduped(self):
        first = str(self.prefs.notify_user("Hi", "there"))
        second = str(self.prefs.notify_user("Hi", "there"))
        self.assertIn("shown", first)
        self.assertIn("not shown again", second)
        self.assertEqual(len(self.calls), 1)

    def test_flood_bound(self):
        for i in range(6):
            self.assertIn("shown", str(
                self.prefs.notify_user(f"T{i}", f"body {i}")))
        out = str(self.prefs.notify_user("T6", "body 6"))
        self.assertIn("held", out)
        self.assertEqual(len(self.calls), 6)

    def test_control_chars_stripped_from_xml(self):
        self.prefs.notify_user("bad\x00\x07title", "msg\x0b\x1fhere")
        self.assertNotIn("\x00", self.calls[-1])
        self.assertNotIn("\x07", self.calls[-1])
        self.assertNotIn("\x1f", self.calls[-1])

    def test_long_text_capped_and_named(self):
        out = str(self.prefs.notify_user("T" * 5000, "M" * 50000))
        self.assertLess(len(self.calls[-1]), 2000)
        self.assertIn("shortened", out)

    def test_non_string_inputs_do_not_raise(self):
        out = str(self.prefs.notify_user(123, 456, tag=42))
        self.assertIn("123", out)
        self.assertIn("both a title and a message",
                      str(self.prefs.notify_user(None, None)))


class TestWatcherEmit(unittest.TestCase):
    def _engine(self, timeline=None):
        from core.watchers import WatcherEngine
        self.now = [datetime.datetime(2026, 12, 17, 12, 0)]
        return WatcherEngine(
            on_event=lambda kind, message: None,
            now_fn=lambda: self.now[0],
            event_writer=((lambda *a: timeline.append(a)) if timeline is not None
                          else lambda *a: None))

    def test_flood_bound_holds_distinct_and_priority_bypasses(self):
        engine = self._engine()
        out = []
        for i in range(25):
            engine._emit("download", f"file {i} done", out)
        self.assertEqual(len(out), 20)
        self.assertTrue(engine._emit(
            "battery_critical", "Battery critical", out))
        self.now[0] += datetime.timedelta(seconds=61)
        self.assertTrue(engine._emit("download", "file 24 done", out))

    def test_held_notice_recorded_once(self):
        timeline = []
        engine = self._engine(timeline)
        out = []
        for i in range(20):
            engine._emit("download", f"file {i} done", out)
        engine._emit("download", "file 99 done", out)
        engine._emit("download", "file 99 done", out)
        held = [entry for entry in timeline
                if entry[0] == "notice_held"]
        self.assertEqual(len(held), 1)
        self.assertIn("file 99 done", held[0][1])

    def test_last_emitted_pruned_and_bounded(self):
        engine = self._engine()
        out = []
        for i in range(20):
            engine._emit("download", f"file {i} done", out)
        self.now[0] += datetime.timedelta(seconds=3600)
        engine._emit("download", "fresh", out)
        self.assertEqual(len(engine._last_emitted), 1)

    def test_clock_set_back_does_not_suppress_for_hours(self):
        engine = self._engine()
        out = []
        self.assertTrue(engine._emit("battery_low", "Battery low", out))
        self.now[0] -= datetime.timedelta(hours=2)
        self.assertTrue(engine._emit("battery_low", "Battery low", out))

    def test_quiet_hold_recorded_once_then_delivered(self):
        timeline = []
        engine = self._engine(timeline)
        out = []
        with mock.patch(
                "core.w7_wiring.quiet_gate_for_watchers",
                return_value=(False, "quiet")):
            self.assertFalse(engine._emit("disk", "Disk low", out))
            self.assertFalse(engine._emit("disk", "Disk low", out))
        held = [entry for entry in timeline
                if entry[0] == "notice_held"]
        self.assertEqual(len(held), 1)
        self.assertIn("quiet hours", held[0][1])
        self.assertTrue(engine._emit("disk", "Disk low", out))


class TestHiddenWindowNotice(ToastCase):
    def _window(self):
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_memory_watchers import MemoryWatchersMixin

        class Win(MemoryWatchersMixin, QWidget):
            def closeEvent(self, event):
                event.accept()

        win = Win()
        win.resize(800, 600)
        self.addCleanup(win.close)
        return win

    def test_tray_notice_only_when_hidden(self):
        win = self._window()
        tray = mock.Mock()
        tray.supportsMessages.return_value = True
        tray.isVisible.return_value = True
        win.tray = tray
        win.show()
        self.app.processEvents()
        self.assertFalse(win._tray_notice_if_hidden("disk", "Disk low"))
        tray.showMessage.assert_not_called()
        win.hide()
        self.assertTrue(win._tray_notice_if_hidden("disk", "Disk low"))
        tray.showMessage.assert_called_once()
        args = tray.showMessage.call_args[0]
        self.assertEqual(args[1], "Disk low")

    def test_no_tray_no_crash(self):
        win = self._window()
        win.tray = None
        win.hide()
        self.assertFalse(win._tray_notice_if_hidden("disk", "Disk low"))


if __name__ == "__main__":
    unittest.main()
