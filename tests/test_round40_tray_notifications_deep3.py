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


class ToastPersistenceTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        self.parent = QWidget()
        self.parent.resize(800, 600)
        self.parent.show()
        self.addCleanup(self.parent.close)

    def test_hover_cycles_cannot_extend_lifetime_forever(self):
        from PySide6.QtCore import QEvent
        from voice_assistant.gui.design_system.toasts import HudToast
        toast = HudToast(self.parent, "read me", attention=True,
                         animate=False)
        self.addCleanup(toast.dismiss)
        self.assertTrue(toast.show_at_parent_corner())
        for _ in range(5):
            toast.enterEvent(None)
            toast._hover_started = time.monotonic() - 100
            toast.leaveEvent(QEvent(QEvent.Type.Leave))
        self.assertLessEqual(toast._remaining_lifetime_ms(),
                             toast._lifetime_ms)

    def test_reshow_does_not_reset_lifetime(self):
        from voice_assistant.gui.design_system.toasts import HudToast
        toast = HudToast(self.parent, "read me", animate=False)
        self.addCleanup(toast.dismiss)
        self.assertTrue(toast.show_at_parent_corner())
        shown_at = toast._shown_at
        toast._shown_at = shown_at - 100
        self.assertTrue(toast.show_at_parent_corner())
        self.assertEqual(toast._shown_at, shown_at - 100)
        toast.dismiss()
        self.assertFalse(toast.show_at_parent_corner())


class ToastQueueHiddenTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_chat_bubbles import (
            ChatBubblesMixin)

        class Win(ChatBubblesMixin, QWidget):
            def _animate_enabled(self):
                return False

            def _add_system(self, text):
                self.system_lines.append(text)

        self.win = Win()
        self.win.system_lines = []
        self.win.resize(800, 600)
        self.addCleanup(self.win.close)

    def test_queued_toast_drains_before_new_one_when_visible(self):
        self.win.show()
        self.win._toast_queue = [("held", True, None)]
        self.assertTrue(self.win.show_toast("later"))
        self.assertEqual(self.win._active_toast.text, "held")
        self.assertEqual(
            [entry[0] for entry in self.win._toast_queue], ["later"])

    def test_malformed_queue_entries_do_not_crash_show(self):
        self.win.show()
        self.assertTrue(self.win.show_toast("active"))
        self.win._toast_queue = [("bad",), "junk", 123]
        self.assertTrue(self.win.show_toast("next"))
        self.win._active_toast.dismiss()
        self.app.processEvents()
        self.assertEqual(self.win._active_toast.text, "next")


class TrayNoticeTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_memory_watchers import (
            MemoryWatchersMixin)

        class Host(MemoryWatchersMixin, QWidget):
            def closeEvent(self, event):
                event.accept()

        self.host = Host()
        self.host.hide()
        self.addCleanup(self.host.close)
        self.host._tray_quiet_gate = lambda: (True, "")

        class Tray:
            def __init__(self):
                self.msgs = []

            def supportsMessages(self):
                return True

            def isVisible(self):
                return True

            def showMessage(self, *args):
                self.msgs.append(args)

        self.tray = Tray()
        self.host.tray = self.tray

    def test_string_false_probes_do_not_show(self):
        self.tray.supportsMessages = lambda: "false"
        self.assertFalse(
            self.host._tray_notice_if_hidden("x", "hello"))
        self.assertEqual(self.tray.msgs, [])

    def test_critical_dedupes_and_does_not_block_calm(self):
        for _ in range(5):
            self.host._tray_notice_if_hidden(
                "battery_critical", "Battery critical")
        self.assertEqual(len(self.tray.msgs), 1)
        self.assertTrue(
            self.host._tray_notice_if_hidden("x", "other notice"))

    def test_malformed_and_future_history_sanitised(self):
        self.host._tray_notice_history = [
            ("bad",), (time.monotonic() + 10000, "future"),
            (float("nan"), "nan"), "junk"]
        self.assertTrue(
            self.host._tray_notice_if_hidden("x", "fresh"))
        self.assertEqual(len(self.tray.msgs), 1)


class TrayMenuTests(unittest.TestCase):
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
        self.host.tray_mini_action = menu.addAction("mini")
        self.host.tray_mini_action.setCheckable(True)
        self.host.tray_mini_action.setChecked(True)
        self.host.tray_strip_action = menu.addAction("strip")
        self.host.tray_strip_action.setCheckable(True)
        self.host.settings = object()

    def test_menu_syncs_mini_and_strip_from_store(self):
        values = {"presence/mini_orb": False,
                  "presence/status_strip": True}
        with mock.patch(
                "voice_assistant.gui.window_shell_tray.qsettings_get",
                side_effect=lambda key, settings=None: values[key]):
            self.host._sync_tray_menu_state()
        self.assertFalse(self.host.tray_mini_action.isChecked())
        self.assertTrue(self.host.tray_strip_action.isChecked())

    def test_tray_name_flattened(self):
        with mock.patch(
                "voice_assistant.gui.window_shell_tray.config") as cfg:
            cfg.assistant_name = "  A\nB & C  "
            self.assertEqual(self.host._tray_name(), "A B & C")
            cfg.assistant_name = 123
            self.assertEqual(self.host._tray_name(), "VYUK")


class QuietAndCalendarTests(unittest.TestCase):
    def _quiet(self, payload):
        from voice_assistant.core.daily_quiet import QuietHours
        handle, path = tempfile.mkstemp(suffix=".json")
        self.addCleanup(os.unlink, path)
        with os.fdopen(handle, "w", encoding="utf-8") as store:
            json.dump(payload, store)
        return QuietHours(path)

    def test_stored_window_uses_strict_parse(self):
        for start in ("22:00:99", " 22 : 00 ", "22:00:00:00"):
            quiet = self._quiet(
                {"quiet_hours": {"start": start, "end": "07:00"}})
            self.assertIsNone(quiet.window(), start)
            self.assertFalse(quiet.is_quiet(datetime.time(23, 0)))

    def test_bare_aware_time_converted_for_meeting(self):
        from voice_assistant.core.daily_quiet import _meeting_moment
        aware = datetime.time(12, 0, tzinfo=datetime.timezone.utc)
        moment = _meeting_moment(aware)
        self.assertEqual(moment.utcoffset(),
                         datetime.datetime.now().astimezone().utcoffset())
        self.assertEqual(
            moment.astimezone(datetime.timezone.utc).hour, 12)

    def test_overlong_timed_event_does_not_silence_days(self):
        from voice_assistant.core.daily_quiet import CalendarQuietCache
        cache = CalendarQuietCache()
        now = datetime.datetime.now().astimezone()
        cache.set_events([{
            "title": "retreat",
            "start": now - datetime.timedelta(days=2),
            "end": now + datetime.timedelta(days=2)}])
        self.assertFalse(cache.is_in_meeting(now))
        cache.set_events([{
            "title": "meeting",
            "start": now - datetime.timedelta(hours=1),
            "end": now + datetime.timedelta(hours=1)}])
        self.assertTrue(cache.is_in_meeting(now))

    def test_refresh_generator_and_dict_backoff(self):
        from voice_assistant.core.daily_quiet import CalendarQuietCache
        cache = CalendarQuietCache()
        now = datetime.datetime.now().astimezone()
        event = {"title": "m",
                 "start": now - datetime.timedelta(hours=1),
                 "end": now + datetime.timedelta(hours=1)}
        cache.refresh(lambda: (e for e in [event]))
        self.assertTrue(cache.is_in_meeting(now))
        cache._fetched_at = None
        cache.refresh(lambda: {"events": []})
        self.assertTrue(cache.is_in_meeting(now))
        self.assertIsNotNone(cache._fetched_at)

    def test_thread_start_failure_does_not_wedge_cache(self):
        import voice_assistant.core.daily_quiet as daily_quiet
        cache = daily_quiet.CalendarQuietCache()

        class Boom:
            def __init__(self, *args, **kwargs):
                pass

            def start(self):
                raise RuntimeError("no thread")

        with mock.patch.object(daily_quiet.threading, "Thread", Boom):
            cache.refresh_async(lambda: [])
        self.assertFalse(cache._refreshing)
        cache._fetched_at = None
        cache.refresh_async(lambda: [])
        deadline = time.monotonic() + 2
        while cache._refreshing and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(cache._refreshing)

    def test_reset_during_refresh_wins(self):
        from voice_assistant.core.daily_quiet import CalendarQuietCache
        cache = CalendarQuietCache()
        now = datetime.datetime.now().astimezone()
        event = {"title": "m",
                 "start": now - datetime.timedelta(hours=1),
                 "end": now + datetime.timedelta(hours=1)}

        def fetch():
            cache.reset()
            return [event]

        cache.refresh(fetch)
        self.assertFalse(cache.is_in_meeting(now))


class NotifyCleanTests(unittest.TestCase):
    def test_garbage_shapes_refuse_not_coerce(self):
        from voice_assistant.core.skills_desktop_prefs import (
            _clean_toast_text)
        for value in (b"hi", bytearray(b"hi"), object(),
                      float("inf"), float("-inf")):
            self.assertEqual(_clean_toast_text(value, 120)[0], "")
        self.assertEqual(_clean_toast_text(123, 120)[0], "123")

    def test_release_only_removes_own_reservation(self):
        from voice_assistant.core import skills_desktop_prefs as prefs
        prefs._RECENT_TOASTS.clear()
        prefs._RECENT_TOAST_TIMES.clear()
        self.addCleanup(prefs._RECENT_TOASTS.clear)
        self.addCleanup(prefs._RECENT_TOAST_TIMES.clear)
        self.assertEqual(prefs._toast_reserve(("a",), 100.0), "")
        prefs._toast_release(("other",), 100.0)
        self.assertEqual(prefs._RECENT_TOAST_TIMES, [100.0])
        prefs._toast_release(("a",), 100.0)
        self.assertEqual(prefs._RECENT_TOAST_TIMES, [])


class WatcherGateTests(unittest.TestCase):
    def test_string_false_gate_holds_notice(self):
        from core.watchers import WatcherEngine
        delivered = []
        engine = WatcherEngine(
            on_event=lambda kind, message: delivered.append(message))
        with mock.patch(
                "core.w7_wiring.quiet_gate_for_watchers",
                return_value=("false", "quiet")):
            out = []
            result = engine._emit("battery_low", "low battery", out)
        self.assertFalse(result)
        self.assertEqual(delivered, [])


class ConfirmTrayNoticeTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_services_confirm import (
            ServicesConfirmMixin)

        class Host(ServicesConfirmMixin, QWidget):
            pass

        self.host = Host()
        self.addCleanup(self.host.close)

        class Tray:
            def __init__(self):
                self.msgs = []

            def supportsMessages(self):
                return True

            def isVisible(self):
                return True

            def showMessage(self, *args):
                self.msgs.append(args)

        self.tray = Tray()
        self.host.tray = self.tray

    def test_dedupe_flood_and_flatten(self):
        self.assertTrue(self.host._confirm_tray_notice(
            "VYUK\nneeded", "answer\nplease"))
        self.assertFalse(self.host._confirm_tray_notice(
            "VYUK needed", "answer please"))
        self.assertEqual(self.tray.msgs[0][0], "VYUK needed")
        for i in range(4):
            self.host._confirm_tray_notice("title", f"body {i}")
        self.assertEqual(len(self.tray.msgs), 3)

    def test_string_false_probe_refuses(self):
        self.tray.isVisible = lambda: "false"
        self.assertFalse(
            self.host._confirm_tray_notice("title", "body"))
        self.assertEqual(self.tray.msgs, [])


if __name__ == "__main__":
    unittest.main()
