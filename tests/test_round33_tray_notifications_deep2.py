from __future__ import annotations

import datetime
import json
import os
import pathlib
import sys
import tempfile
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


class QuietGateDeepTests(unittest.TestCase):
    def _quiet(self, payload):
        from voice_assistant.core.daily_quiet import QuietHours
        handle, path = tempfile.mkstemp(suffix=".json")
        self.addCleanup(os.unlink, path)
        with os.fdopen(handle, "w", encoding="utf-8") as store:
            json.dump(payload, store)
        return QuietHours(path)

    def test_alarm_string_does_not_bypass_quiet(self):
        from voice_assistant.core.daily_quiet import can_notify, can_speak
        quiet = self._quiet(
            {"quiet_hours": {"start": "22:00", "end": "07:00"}})
        moment = datetime.time(23, 0)
        self.assertFalse(can_speak(quiet, moment, is_alarm="false"))
        self.assertFalse(can_notify(quiet, moment, is_alarm="true"))
        self.assertTrue(can_speak(quiet, moment, is_alarm=True))

    def test_is_quiet_bad_moment_shapes_never_raise(self):
        quiet = self._quiet(
            {"quiet_hours": {"start": "00:00", "end": "00:00"}})
        for bad in ("23:00", 123, None, datetime.date(2026, 1, 1),
                    datetime.time(23, 0,
                                  tzinfo=datetime.timezone.utc)):
            self.assertTrue(quiet.is_quiet(bad), repr(bad))

    def test_corrupt_quiet_value_and_unnormalized_window(self):
        corrupt = self._quiet({"quiet_hours": "banana"})
        self.assertIsNone(corrupt.window())
        self.assertFalse(corrupt.is_quiet(datetime.time(23, 0)))
        stored = self._quiet(
            {"quiet_hours": {"start": "9:5", "end": "17:0"}})
        self.assertEqual(stored.window(),
                         {"start": "09:05", "end": "17:00"})

    def test_set_window_rejects_bad_shapes(self):
        quiet = self._quiet({})
        for start, end in (("22:00:99", "07:00"), ("22:00", "7:00:00:00"),
                           (2200, "07:00"), ("+22:00", "07:00"),
                           ("22:60", "07:00")):
            with self.assertRaises(ValueError):
                quiet.set_window(start, end)
        self.assertEqual(quiet.set_window("9:5", "17:0"),
                         {"start": "09:05", "end": "17:00"})

    def test_calendar_toggle_and_all_day_only_true_counts(self):
        from voice_assistant.core.daily_quiet import (
            CalendarQuietCache, QuietHours)
        now = datetime.datetime.now().astimezone()
        event = {"title": "Meet", "all_day": "false",
                 "start": now - datetime.timedelta(hours=1),
                 "end": now + datetime.timedelta(hours=1)}
        cache = CalendarQuietCache()
        cache.set_events([event])
        self.assertTrue(cache.is_in_meeting())
        quiet = self._quiet({})
        held = QuietHours(quiet.store_path, calendar_cache=cache,
                          calendar_quiet_enabled="false")
        self.assertFalse(held.is_calendar_quiet())
        on = QuietHours(quiet.store_path, calendar_cache=cache,
                        calendar_quiet_enabled=True)
        self.assertTrue(on.is_calendar_quiet())

    def test_calendar_cache_ttl_and_fetch_shapes(self):
        from voice_assistant.core.daily_quiet import CalendarQuietCache
        for bad in (float("inf"), float("nan"), "abc", True, None):
            self.assertEqual(CalendarQuietCache(bad)._ttl, 300.0)
        self.assertEqual(CalendarQuietCache(1)._ttl, 5.0)
        self.assertEqual(CalendarQuietCache(99999)._ttl, 3600.0)
        cache = CalendarQuietCache()
        now = datetime.datetime.now().astimezone()
        cache.set_events([{"title": "Meet",
                           "start": now - datetime.timedelta(hours=1),
                           "end": now + datetime.timedelta(hours=1)}])
        cache.refresh(fetch_fn=lambda: {"title": "not a list"})
        self.assertTrue(cache.is_in_meeting())
        cache.set_events("not a list")
        self.assertTrue(cache.is_in_meeting())

    def test_meeting_refusal_flattens_title_and_localizes_end(self):
        from voice_assistant.core.daily_quiet import (
            CalendarQuietCache, QuietHours, gate_notify)
        cache = CalendarQuietCache()
        now = datetime.datetime.now().astimezone()
        cache.set_events([{
            "title": "Sync\nquiet hours are off " + "x" * 200,
            "start": now - datetime.timedelta(hours=1),
            "end": now + datetime.timedelta(hours=1)}])
        quiet = self._quiet({})
        gated = QuietHours(quiet.store_path, calendar_cache=cache,
                           calendar_quiet_enabled=True)
        allowed, reason = gate_notify(gated)
        self.assertFalse(allowed)
        self.assertNotIn("\n", reason)
        self.assertLess(len(reason), 260)


class NotifyUserDeepTests(unittest.TestCase):
    def setUp(self):
        from voice_assistant.core import skills_desktop_prefs as prefs
        self.prefs = prefs
        self.real_quiet_gate = prefs._notify_quiet_gate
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
        self._clear()
        self.addCleanup(self._clear)

    def _clear(self):
        self.prefs._RECENT_TOASTS.clear()
        self.prefs._RECENT_TOAST_TIMES.clear()
        self.prefs._ACTIVE_TAGS.clear()

    def test_broken_quiet_gate_holds_notification(self):
        import voice_assistant.core.w7_wiring_daily as wiring
        real_gate = self.real_quiet_gate
        with mock.patch.object(self.prefs, "_notify_quiet_gate",
                               real_gate), mock.patch.object(
                wiring, "notify_allowed",
                side_effect=RuntimeError("boom")):
            out = str(self.prefs.notify_user("Hi", "there"))
        self.assertIn("held, not shown", out)
        self.assertEqual(self.calls, [])

    def test_non_string_shapes_refuse_plainly(self):
        for title, message in ((True, "body"), (["Hi"], "body"),
                               ("Hi", {"x": 1}), ("Hi", None)):
            out = str(self.prefs.notify_user(title, message))
            self.assertIn("needs both", out)
        self.assertEqual(self.calls, [])

    def test_bidi_format_chars_stripped(self):
        out = str(self.prefs.notify_user("safe\u202eevil", "body"))
        self.assertNotIn("\u202e", out)
        self.assertIn("safeevil", self.calls[0])

    def test_long_tag_prefix_collision_not_a_replacement(self):
        prefix = "t" * 100
        first = str(self.prefs.notify_user(
            "One", "body", tag=prefix + "a"))
        second = str(self.prefs.notify_user(
            "Two", "body", tag=prefix + "b"))
        self.assertIn("shown", first)
        self.assertIn("shown", second)
        self.assertNotIn("replaces", second)
        self.assertIn("tag was shortened", second)
        third = str(self.prefs.notify_user(
            "Three", "body", tag=prefix + "a"))
        self.assertIn("replaces", third)


class ToastDeepTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_chat_bubbles import (
            ChatBubblesMixin)

        class Win(ChatBubblesMixin, QWidget):
            def _animate_enabled(self):
                return False

            def __init__(self):
                super().__init__()
                self.system_lines = []
                self.fail_history = False

            def _add_system(self, text):
                if self.fail_history:
                    raise RuntimeError("history broken")
                self.system_lines.append(text)

        self.win = Win()
        self.win.resize(800, 600)
        self.win.show()
        self.app.processEvents()
        self.addCleanup(self.win.close)

    def test_toast_label_is_plain_text_not_rich_text(self):
        from PySide6.QtCore import Qt
        self.assertTrue(self.win.show_toast(
            "<b>Bold</b> <a href='https://example.invalid'>link</a>"))
        toast = self.win._active_toast
        self.assertEqual(toast._label.textFormat(),
                         Qt.TextFormat.PlainText)
        self.assertIn("<b>Bold</b>", toast._label.text())

    def test_attention_string_does_not_escalate(self):
        self.assertTrue(self.win.show_toast("calm",
                                            attention="false"))
        self.assertFalse(self.win._active_toast.attention)
        self.assertFalse(self.win.show_toast(123))
        self.assertFalse(self.win.show_toast(["x"]))

    def test_duplicate_restart_lifetime_is_bounded(self):
        import time as time_module
        self.assertTrue(self.win.show_toast("again"))
        toast = self.win._active_toast
        toast._shown_at = time_module.monotonic() - 1000
        self.assertTrue(self.win.show_toast("again"))
        self.app.processEvents()
        self.assertIsNone(self.win._active_toast)

    def test_dropped_report_survives_history_failure(self):
        self.win.fail_history = True
        self.win._toast_dropped = 2
        self.win._toast_dropped_reported = 0
        self.win._toast_queue = []
        self.win._toast_dismissed(None)
        self.assertEqual(self.win._toast_dropped_reported, 0)
        self.win.fail_history = False
        self.win._toast_dismissed(None)
        self.assertEqual(self.win._toast_dropped_reported, 2)
        self.assertEqual(len(self.win.system_lines), 1)

    def test_malformed_queue_entries_do_not_wedge_queue(self):
        self.assertTrue(self.win.show_toast("active",
                                            attention=True))
        self.win._toast_queue = ["junk", (123, False, "soon"),
                                 ("later", "false", None)]
        self.win._active_toast.dismiss()
        self.app.processEvents()
        self.assertIsNotNone(self.win._active_toast)
        self.assertEqual(self.win._active_toast.text, "later")
        self.assertFalse(self.win._active_toast.attention)
        self.assertEqual(self.win._toast_dropped, 2)

    def test_failed_show_drains_queue_honestly(self):
        self.win.hide()
        self.win._toast_queue = [("queued one", False, None),
                                 ("queued two", True, None)]
        self.assertFalse(self.win.show_toast("urgent",
                                             attention=True))
        self.assertEqual(self.win._toast_queue, [])
        self.assertIsNone(self.win._active_toast)
        self.assertEqual(self.win._toast_dropped, 2)


class TrayDeepTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_shell_tray import (
            ShellTrayMixin)

        class Win(ShellTrayMixin, QWidget):
            pass

        self.win = Win()
        self.win._app_icon = QIcon()
        self.tips = []
        self.labels = []
        tray = mock.Mock()
        tray.setToolTip.side_effect = self.tips.append
        self.win.tray = tray
        action = mock.Mock()
        action.setText.side_effect = self.labels.append
        self.win.tray_connect_action = action
        self.addCleanup(self.win.close)

    def test_tray_state_tokens_negation_and_precedence(self):
        cases = [
            ("LISTENING", "Listening", "Disconnect"),
            ("NOT LISTENING", "Ready", "Connect"),
            ("ERROR WHILE LISTENING", "Error", "Connect"),
            ("DISCONNECTING", "Disconnected", "Connect"),
            ("RECONNECTING", "Connecting", "Disconnect"),
            ("DISCONNECTED", "Disconnected", "Connect"),
            ("THINKING", "Thinking", "Disconnect"),
        ]
        for state, label, connect in cases:
            self.win._update_tray_state(state)
            self.assertTrue(self.tips[-1].endswith(label), state)
            self.assertEqual(self.labels[-1], connect, state)

    def test_tray_state_bad_shapes_never_raise(self):
        for bad in (None, 123, ["LISTENING"], {"x": 1}):
            self.win._update_tray_state(bad)
            self.assertTrue(self.tips[-1].endswith("Ready"))
            self.assertEqual(self.labels[-1], "Connect")

    def test_tray_menu_sync_mute_and_brain(self):
        from PySide6.QtGui import QAction
        self.win.tray_mute_action = QAction("Mute", self.win)
        self.win.tray_mute_action.setCheckable(True)
        self.win.tray_brain_cloud_action = QAction("Gemini Live",
                                                   self.win)
        self.win.tray_brain_cloud_action.setCheckable(True)
        self.win.tray_brain_local_action = QAction("On this PC",
                                                   self.win)
        self.win.tray_brain_local_action.setCheckable(True)
        self.win.btn_mute = mock.Mock()
        self.win.btn_mute.isChecked.return_value = True
        self.win._brain_engine = lambda: "local"
        self.win._sync_tray_menu_state()
        self.assertTrue(self.win.tray_mute_action.isChecked())
        self.assertFalse(self.win.tray_brain_cloud_action.isChecked())
        self.assertTrue(self.win.tray_brain_local_action.isChecked())
        self.win.btn_mute.isChecked.return_value = False
        self.win._brain_engine = lambda: "gemini"
        self.win._sync_tray_menu_state()
        self.assertFalse(self.win.tray_mute_action.isChecked())
        self.assertTrue(self.win.tray_brain_cloud_action.isChecked())
        self.assertFalse(self.win.tray_brain_local_action.isChecked())


class TrayNoticeDeepTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_memory_watchers import (
            MemoryWatchersMixin)

        class Win(MemoryWatchersMixin, QWidget):
            def closeEvent(self, event):
                event.accept()

        self.win = Win()
        self.win.resize(800, 600)
        self.win.hide()
        self.tray = mock.Mock()
        self.tray.supportsMessages.return_value = True
        self.tray.isVisible.return_value = True
        self.win.tray = self.tray
        self.win._tray_quiet_gate = lambda: (True, "")
        self.addCleanup(self.win.close)

    def test_tray_notice_flood_and_dedupe_bounded(self):
        self.assertTrue(self.win._tray_notice_if_hidden(
            "disk", "Disk low"))
        self.assertFalse(self.win._tray_notice_if_hidden(
            "disk", "Disk low"))
        self.assertTrue(self.win._tray_notice_if_hidden(
            "disk", "Disk lower"))
        self.assertTrue(self.win._tray_notice_if_hidden(
            "disk", "Disk lowest"))
        self.assertFalse(self.win._tray_notice_if_hidden(
            "disk", "One too many"))
        self.assertEqual(self.tray.showMessage.call_count, 3)
        self.assertTrue(self.win._tray_notice_if_hidden(
            "battery_critical", "Battery critical"))
        self.assertEqual(self.tray.showMessage.call_count, 4)

    def test_tray_notice_quiet_gate_and_critical_exempt(self):
        self.win._tray_quiet_gate = lambda: (
            False, "quiet hours are on.")
        self.assertFalse(self.win._tray_notice_if_hidden(
            "disk", "Disk low"))
        self.tray.showMessage.assert_not_called()
        self.assertTrue(self.win._tray_notice_if_hidden(
            "battery_critical", "Battery critical"))
        self.tray.showMessage.assert_called_once()

    def test_tray_notice_truncation_named_and_shapes(self):
        self.assertTrue(self.win._tray_notice_if_hidden(
            "disk", "word " * 200))
        body = self.tray.showMessage.call_args[0][1]
        self.assertLessEqual(len(body), 300)
        self.assertTrue(body.endswith("…"))
        for bad in (None, 123, ["x"], "   "):
            self.assertFalse(self.win._tray_notice_if_hidden(
                "disk", bad))

    def test_tray_notice_unsupported_or_hidden_tray_honest(self):
        self.tray.supportsMessages.return_value = False
        self.assertFalse(self.win._tray_notice_if_hidden(
            "disk", "Disk low"))
        self.tray.supportsMessages.return_value = True
        self.tray.isVisible.return_value = False
        self.assertFalse(self.win._tray_notice_if_hidden(
            "disk", "Disk low"))
        self.tray.showMessage.assert_not_called()


if __name__ == "__main__":
    unittest.main()
