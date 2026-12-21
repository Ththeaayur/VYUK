from __future__ import annotations

import datetime
import json
import os
import pathlib
import sys
import tempfile
import time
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


class _Tray:
    def __init__(self):
        self.msgs = []

    def supportsMessages(self):
        return True

    def isVisible(self):
        return True

    def showMessage(self, *args):
        self.msgs.append(args)


class TrayProbeAndFloodTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_memory_watchers import (
            MemoryWatchersMixin)
        from voice_assistant.gui.window_services_confirm import (
            ServicesConfirmMixin)

        class Host(MemoryWatchersMixin, ServicesConfirmMixin,
                   QWidget):
            def closeEvent(self, event):
                event.accept()

        self.host = Host()
        self.host.hide()
        self.addCleanup(self.host.close)
        self.host._tray_quiet_gate = lambda: (True, "")
        self.tray = _Tray()
        self.host.tray = self.tray

    def test_missing_or_junk_probes_do_not_show(self):
        bare = types.SimpleNamespace(
            msgs=[], showMessage=lambda *a: bare.msgs.append(a))
        self.host.tray = bare
        self.assertFalse(
            self.host._tray_notice_if_hidden("x", "hello"))
        self.assertFalse(self.host._confirm_tray_notice("t", "b"))
        self.assertEqual(bare.msgs, [])
        for value in ("false", 0, None, "yes", 1):
            self.tray.supportsMessages = lambda v=value: v
            self.assertFalse(
                self.host._tray_notice_if_hidden("x", "hello"),
                repr(value))
            self.assertFalse(
                self.host._confirm_tray_notice("t", "b"),
                repr(value))
        self.tray.supportsMessages = "false"
        self.assertFalse(
            self.host._tray_notice_if_hidden("x", "hello"))
        self.assertEqual(self.tray.msgs, [])

    def test_critical_flood_is_bounded_and_kind_normalised(self):
        results = [
            self.host._tray_notice_if_hidden(
                " Battery_Critical ", f"Battery critical {i}%")
            for i in range(10)]
        self.assertEqual(sum(results), 3)
        self.assertEqual(len(self.tray.msgs), 3)
        self.assertTrue(
            self.host._tray_notice_if_hidden("x", "calm notice"))

    def test_truncated_text_dedupes_and_bidi_strips(self):
        long_a = "a" * 350 + " first"
        long_b = "a" * 350 + " second"
        self.assertTrue(
            self.host._tray_notice_if_hidden("x", long_a))
        self.assertFalse(
            self.host._tray_notice_if_hidden("x", long_b))
        self.assertTrue(self.host._tray_notice_if_hidden(
            "x", "safe\u202eevil\u200b"))
        self.assertNotIn("\u202e", self.tray.msgs[-1][1])
        self.assertNotIn("\u200b", self.tray.msgs[-1][1])

    def test_confirm_shapes_refuse_not_coerce(self):
        for title, body in ((None, "b"), ("t", None),
                            (object(), "b"), (b"t", "b"),
                            (True, "b"), ("t", float("nan"))):
            self.assertFalse(
                self.host._confirm_tray_notice(title, body))
        self.assertEqual(self.tray.msgs, [])
        self.assertTrue(self.host._confirm_tray_notice(
            "need\u202e answer", "please"))
        self.assertNotIn("\u202e", self.tray.msgs[0][0])


class QuietStoreTests(unittest.TestCase):
    def _path(self, content):
        handle, path = tempfile.mkstemp(suffix=".json")
        self.addCleanup(os.unlink, path)
        with os.fdopen(handle, "w", encoding="utf-8") as store:
            store.write(content)
        return path

    def test_duplicate_keys_do_not_read_last_wins(self):
        from voice_assistant.core.daily_quiet import QuietHours
        path = self._path(
            '{"quiet_hours": {"start": "22:00",'
            ' "start": "03:00", "end": "07:00"}}')
        self.assertIsNone(QuietHours(path).window())

    def test_corrupt_store_write_refuses_and_keeps_alarms(self):
        from voice_assistant.core.daily_quiet import QuietHours
        raw = '{"alarms": [{"id": 1}], "quiet_hours":'
        path = self._path(raw)
        quiet = QuietHours(path)
        with self.assertRaises(ValueError):
            quiet.set_window("22:00", "07:00")
        with self.assertRaises(ValueError):
            quiet.clear_window()
        with open(path, encoding="utf-8") as store:
            self.assertEqual(store.read(), raw)

    def test_calendar_exact_true_and_full_day_event(self):
        from voice_assistant.core.daily_quiet import (
            CalendarQuietCache, QuietHours, can_notify)
        now = datetime.datetime.now().astimezone()
        cache = CalendarQuietCache()
        cache.set_events([{
            "title": "retreat",
            "start": now - datetime.timedelta(hours=12),
            "end": now + datetime.timedelta(hours=12)}])
        self.assertFalse(cache.is_in_meeting(now))

        class FakeQuiet:
            def is_quiet(self, moment=None):
                return False

            def is_calendar_quiet(self, moment=None):
                return "false"

        self.assertTrue(can_notify(FakeQuiet()))
        path = self._path("{}")
        cache.set_events([{
            "title": "meet",
            "start": now - datetime.timedelta(hours=1),
            "end": now + datetime.timedelta(hours=1)}])
        cache.is_in_meeting = lambda moment=None: "false"
        quiet = QuietHours(path, calendar_cache=cache,
                           calendar_quiet_enabled=True)
        self.assertFalse(quiet.is_calendar_quiet(now))

    def test_refresh_race_old_thread_keeps_new_flag(self):
        from voice_assistant.core.daily_quiet import (
            CalendarQuietCache)
        cache = CalendarQuietCache()
        now = datetime.datetime.now().astimezone()
        event = {"title": "m",
                 "start": now - datetime.timedelta(hours=1),
                 "end": now + datetime.timedelta(hours=1)}
        with cache._lock:
            cache._refreshing = True
            cache._refresh_token = 5
        cache.refresh(lambda: [event], _token=4)
        self.assertTrue(cache._refreshing)
        self.assertFalse(cache.is_in_meeting(now))
        cache._fetched_at = "junk"
        cache._refreshing = False
        cache.refresh_async(lambda: [event])
        deadline = time.monotonic() + 2
        while cache._refreshing and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(cache._refreshing)
        self.assertTrue(cache.is_in_meeting(now))


class ToastTextAndQueueTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        self.parent = QWidget()
        self.parent.resize(800, 600)
        self.parent.show()
        self.addCleanup(self.parent.close)

    def test_hud_toast_strips_format_chars_and_animate_exact(self):
        from voice_assistant.gui.design_system.toasts import (
            HudToast)
        toast = HudToast(self.parent, "safe\u202eevil\u0085x",
                         animate="false")
        self.addCleanup(toast.dismiss)
        self.assertNotIn("\u202e", toast.text)
        self.assertNotIn("\u0085", toast.text)
        self.assertTrue(toast.show_at_parent_corner())
        self.assertIsNone(toast._animation)

    def test_theme_injection_falls_back(self):
        from voice_assistant.gui.design_system.toasts import (
            HudToast)
        toast = HudToast(self.parent, "hi", animate=False)
        self.addCleanup(toast.dismiss)
        toast.set_theme({
            "surface_l2": "red; } QWidget { color: blue",
            "text": "blue; }"})
        self.assertNotIn("QWidget", toast.styleSheet())
        toast.set_theme("junk")
        self.assertIn("background-color:", toast.styleSheet())

    def test_minimized_parent_gets_no_floating_toast(self):
        from voice_assistant.gui.design_system.toasts import (
            HudToast)
        self.parent.showMinimized()
        self.app.processEvents()
        toast = HudToast(self.parent, "hi", animate=False)
        self.assertFalse(toast.show_at_parent_corner())
        self.assertFalse(toast.isVisible())

    def _win(self):
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_chat_bubbles import (
            ChatBubblesMixin)

        class Win(ChatBubblesMixin, QWidget):
            def _animate_enabled(self):
                return False

            def _add_system(self, text):
                self.system_lines.append(text)

        win = Win()
        win.system_lines = []
        win.resize(800, 600)
        win.show()
        self.addCleanup(win.close)
        return win

    def test_queue_shapes_and_stale_stamps(self):
        win = self._win()
        win._toast_queue = "junk"
        self.assertTrue(win.show_toast("one"))
        self.assertTrue(win.show_toast("two"))
        win2 = self._win()
        self.assertTrue(win2.show_toast("active"))
        win2._toast_queue = [
            ("nan stamp", False, float("nan")),
            ("future stamp", False, time.monotonic() + 10000),
            ("fresh", False, time.monotonic())]
        win2._active_toast.dismiss()
        self.app.processEvents()
        self.assertEqual(win2._active_toast.text, "fresh")
        self.assertEqual(win2._toast_dropped, 2)

    def test_duplicate_after_lifetime_stays_bounded(self):
        win = self._win()
        self.assertTrue(win.show_toast("same"))
        first = win._active_toast
        first._shown_at = time.monotonic() - 100
        self.assertTrue(win.show_toast("same"))
        self.app.processEvents()
        self.assertIsNone(win._active_toast)

    def test_dropped_counter_junk_sanitised(self):
        win = self._win()
        self.assertTrue(win.show_toast("active"))
        win._toast_queue = []
        win._toast_dropped = "x"
        win._toast_dropped_reported = float("nan")
        win._active_toast.dismiss()
        self.app.processEvents()
        self.assertEqual(win.system_lines, [])


class NotifyUserCleanTests(unittest.TestCase):
    def test_clean_strips_c1_and_reports_raw_cut(self):
        from voice_assistant.core.skills_desktop_prefs import (
            _clean_toast_text)
        text, _cut = _clean_toast_text(
            "a\u0085b\u009bc\u200bd\u2060e", 120)
        for ch in ("\u0085", "\u009b", "\u200b", "\u2060"):
            self.assertNotIn(ch, text)
        self.assertEqual(
            _clean_toast_text("hi" + " " * 30000, 120),
            ("hi", True))

    def test_flood_future_and_junk_clock(self):
        from voice_assistant.core import skills_desktop_prefs as prefs
        prefs._RECENT_TOASTS.clear()
        prefs._RECENT_TOAST_TIMES.clear()
        self.addCleanup(prefs._RECENT_TOASTS.clear)
        self.addCleanup(prefs._RECENT_TOAST_TIMES.clear)
        self.assertEqual(prefs._toast_reserve(("a",), 1e12), "")
        self.assertEqual(prefs._toast_reserve(("a",), 100.0), "")
        self.assertEqual(
            prefs._toast_reserve(("b",), float("nan")), "flood")
        self.assertEqual(prefs._toast_reserve(("b",), "now"),
                         "flood")

    def test_tag_remember_returns_earlier_atomically(self):
        from voice_assistant.core import skills_desktop_prefs as prefs
        prefs._ACTIVE_TAGS.clear()
        self.addCleanup(prefs._ACTIVE_TAGS.clear)
        self.assertIsNone(prefs._remember_tag("k", "one", "b"))
        self.assertEqual(
            prefs._remember_tag("k", "two", "b"), ("one", "b"))


class WatcherEmitAndSpeechTests(unittest.TestCase):
    def test_emit_shapes_and_junk_clock_refuse(self):
        from core.watchers import WatcherEngine
        delivered = []
        engine = WatcherEngine(
            on_event=lambda k, m: delivered.append((k, m)))
        self.assertFalse(engine._emit("x", ["a"], []))
        self.assertFalse(engine._emit(["x"], "msg", []))
        self.assertFalse(engine._emit("x", "msg", "notalist"))
        self.assertFalse(engine._emit("x", "   ", []))
        junk = WatcherEngine(
            on_event=lambda k, m: delivered.append((k, m)),
            now_fn=lambda: "junk")
        self.assertFalse(junk._emit("alarm", "wake", []))
        self.assertEqual(delivered, [])

    def test_mic_holders_and_held_queue_shapes(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_memory_watchers import (
            MemoryWatchersMixin)

        class Host(MemoryWatchersMixin, QWidget):
            def closeEvent(self, event):
                event.accept()

        host = Host()
        self.addCleanup(host.close)
        host._mic_holders_override = "zoom"
        self.assertEqual(host._other_mic_holders(), [])
        self.assertFalse(host._in_call())
        host._mic_holders_override = ["zoom.exe", 123, None]
        self.assertEqual(host._other_mic_holders(), ["zoom.exe"])
        host._call_held_notices = "junk"
        host._queue_call_notice("x", "held one")
        self.assertEqual(
            host._held_call_notices(), [("x", "held one")])
        self.assertEqual(
            Host._compose_call_digest(
                ["junk", ("x", "real\u202e one"), (1, 2)]),
            "While you were in your call: real one.")

    def test_speech_throttle_shapes_and_failure_not_consumed(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        import voice_assistant.gui.window_memory_watchers as mw
        from voice_assistant.gui.window_memory_watchers import (
            MemoryWatchersMixin)

        class Host(MemoryWatchersMixin, QWidget):
            def closeEvent(self, event):
                event.accept()

        host = Host()
        self.addCleanup(host.close)
        host._connected = "false"
        host.worker = types.SimpleNamespace(loop=object())
        host.earcons = types.SimpleNamespace(alert=lambda: None)
        host._in_call = lambda: False
        host._last_watcher_spoken = 0.0
        with mock.patch.object(
                mw, "live_session",
                types.SimpleNamespace(is_connected=False)):
            self.assertFalse(
                host._maybe_speak_watcher_notice("x", "hi"))
        host._connected = True
        for bad in (float("inf"), float("nan"), "junk",
                    time.monotonic() + 10000):
            host._last_watcher_spoken = bad
            self.assertEqual(
                host._watcher_speech_ready_at(time.monotonic()),
                0.0)
        host._last_watcher_spoken = 0.0

        def boom():
            raise RuntimeError("no earcon")

        host.earcons = types.SimpleNamespace(alert=boom)
        self.assertFalse(
            host._maybe_speak_watcher_notice("x", "hi"))
        self.assertEqual(host._last_watcher_spoken, 0.0)


class TrayMenuTruthTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QMenu, QWidget
        from voice_assistant.gui.window_shell_tray import (
            ShellTrayMixin)

        class Host(ShellTrayMixin, QWidget):
            pass

        self.host = Host()
        self.addCleanup(self.host.close)
        menu = QMenu(self.host)
        self.host.tray_open_action = menu.addAction("Open VYUK")
        self.host.tray_quit_action = menu.addAction("Quit VYUK")
        self.host.tray_connect_action = menu.addAction("Connect")
        self.host.settings = object()

    def test_menu_syncs_connect_and_name(self):
        self.host._connected = True
        with mock.patch(
                "voice_assistant.gui.window_shell_tray.config"
        ) as cfg:
            cfg.assistant_name = "A\u202e & B"
            self.host._sync_tray_menu_state()
        self.assertEqual(
            self.host.tray_connect_action.text(), "Disconnect")
        self.assertEqual(
            self.host.tray_open_action.text(), "Open A && B")
        self.assertEqual(
            self.host.tray_quit_action.text(), "Quit A && B")
        self.host._connected = "false"
        self.host._sync_tray_menu_state()
        self.assertEqual(
            self.host.tray_connect_action.text(), "Disconnect")

    def test_negation_window(self):
        from PySide6.QtGui import QIcon
        tips = []
        self.host.tray = types.SimpleNamespace(
            setIcon=lambda icon: None,
            setToolTip=tips.append)
        self.host._app_icon = QIcon()
        self.host._update_tray_state("NOT REALLY LISTENING")
        self.assertTrue(tips[-1].endswith("Ready"))
        self.host._update_tray_state("LISTENING")
        self.assertTrue(tips[-1].endswith("Listening"))


if __name__ == "__main__":
    unittest.main()
