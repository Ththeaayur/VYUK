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


class QuietStoreFailClosedTests(unittest.TestCase):
    def _path(self, raw):
        handle = tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False, encoding="utf-8")
        handle.write(raw)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_corrupt_store_holds_notifications(self):
        from voice_assistant.core.daily_quiet import (
            QuietHours, can_notify, can_speak, gate_notify)
        path = self._path(
            '{"quiet_hours": {"start": "22:00", "end": "07:00"},'
            ' "alarms": [')
        quiet = QuietHours(path)
        self.assertTrue(quiet.is_quiet(datetime.time(23, 0)))
        self.assertFalse(can_notify(quiet, datetime.time(23, 0)))
        self.assertFalse(can_speak(quiet, datetime.time(23, 0)))
        self.assertTrue(can_notify(
            quiet, datetime.time(23, 0), is_alarm=True))
        allowed, reason = gate_notify(quiet, datetime.time(23, 0))
        self.assertFalse(allowed)
        self.assertIn("quiet hours are on", reason)

    def test_oversized_and_binary_store_unreadable(self):
        from voice_assistant.core.daily_quiet import QuietHours
        path = self._path(
            '{"quiet_hours": {"start": "22:00", "end": "07:00"},'
            ' "pad": "' + "x" * 1_100_000 + '"}')
        self.assertTrue(
            QuietHours(path).is_quiet(datetime.time(12, 0)))
        handle = tempfile.NamedTemporaryFile(
            "wb", suffix=".json", delete=False)
        handle.write(b'{"quiet_hours": "\xff\xfe"}')
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        self.assertTrue(
            QuietHours(handle.name).is_quiet(datetime.time(12, 0)))

    def test_missing_and_empty_store_not_quiet(self):
        from voice_assistant.core.daily_quiet import QuietHours
        missing = os.path.join(
            tempfile.gettempdir(), "vyuk-no-such-store-54.json")
        self.assertFalse(
            QuietHours(missing).is_quiet(datetime.time(23, 0)))
        self.assertFalse(QuietHours(self._path("")).is_quiet(
            datetime.time(23, 0)))
        self.assertFalse(QuietHours(self._path("{}")).is_quiet(
            datetime.time(23, 0)))

    def test_broken_gate_object_holds(self):
        from voice_assistant.core.daily_quiet import (
            can_notify, gate_notify)
        self.assertFalse(can_notify(None, datetime.time(12, 0)))
        self.assertTrue(can_notify(
            None, datetime.time(12, 0), is_alarm=True))
        allowed, _reason = gate_notify(None, datetime.time(12, 0))
        self.assertFalse(allowed)

        class JunkQuiet:
            def is_quiet(self, moment=None):
                return "false"

        self.assertFalse(can_notify(
            JunkQuiet(), datetime.time(12, 0)))

        class BoomQuiet:
            def is_quiet(self, moment=None):
                raise RuntimeError("boom")

        self.assertFalse(can_notify(
            BoomQuiet(), datetime.time(12, 0)))

    def test_non_ascii_digits_refuse(self):
        from voice_assistant.core.daily_quiet import (
            QuietHours, _strict_time)
        self.assertIsNone(_strict_time("٢٢:٠٠"))
        self.assertIsNone(_strict_time("２２:００"))
        self.assertIsNone(_strict_time("22:0٠"))
        self.assertEqual(
            _strict_time("22:00"), datetime.time(22, 0))
        quiet = QuietHours(self._path("{}"))
        with self.assertRaises(ValueError):
            quiet.set_window("٢٢:٠٠", "07:00")


class CalendarCacheTests(unittest.TestCase):
    def test_ttl_overflow_and_event_copy(self):
        from voice_assistant.core.daily_quiet import (
            CalendarQuietCache, _valid_ttl)
        self.assertEqual(_valid_ttl(10 ** 400), 300.0)
        cache = CalendarQuietCache(ttl_seconds=10 ** 400)
        now = datetime.datetime.now().astimezone()
        cache.set_events([{
            "title": "meet",
            "start": now - datetime.timedelta(minutes=5),
            "end": now + datetime.timedelta(minutes=30)}])
        got = cache.current_event(now)
        got["end"] = now - datetime.timedelta(minutes=1)
        got["title"] = "poisoned"
        self.assertTrue(cache.is_in_meeting(now))
        self.assertEqual(cache.current_event(now)["title"], "meet")

    def test_refresh_iteration_bounded(self):
        from voice_assistant.core.daily_quiet import (
            CalendarQuietCache)
        cache = CalendarQuietCache()
        pulled = []

        def gen():
            for i in range(100000):
                pulled.append(i)
                yield {"title": str(i)}

        cache.refresh(gen)
        self.assertLessEqual(len(pulled), 1001)
        self.assertLessEqual(len(cache._events), 1000)


class NotifyUserShapeTests(unittest.TestCase):
    def test_overflow_shapes_refuse_not_raise(self):
        from voice_assistant.core import skills_desktop_prefs as prefs
        self.assertEqual(
            prefs._clean_toast_text(10 ** 100000, 120), ("", False))
        self.assertIsNone(prefs._valid_toast_now(10 ** 400))
        prefs._RECENT_TOASTS.clear()
        prefs._RECENT_TOAST_TIMES.clear()
        self.addCleanup(prefs._RECENT_TOASTS.clear)
        self.addCleanup(prefs._RECENT_TOAST_TIMES.clear)
        prefs._RECENT_TOASTS[("a", "b", "", "")] = 10 ** 400
        prefs._RECENT_TOAST_TIMES[:] = [10 ** 400]
        self.assertEqual(
            prefs._toast_flood_check(("x", "y", "", ""), 1000.0), "")
        self.assertEqual(prefs._RECENT_TOASTS, {})
        self.assertEqual(prefs._RECENT_TOAST_TIMES, [])

    def test_error_detail_cleaned(self):
        from voice_assistant.core import skills_desktop_prefs as prefs
        with mock.patch.object(prefs, "_is_windows",
                               return_value=True), \
                mock.patch.object(
                    prefs, "_notify_quiet_gate",
                    return_value=(True, "")), \
                mock.patch.object(
                    prefs, "_run",
                    return_value=(1, "", "bad\u202e line\nsecond")):
            result = prefs.notify_user("Title", "Body")
        self.assertNotIn("\u202e", result)
        self.assertIn("bad line second", result)

    def test_hidden_characters_stripped(self):
        from voice_assistant.core import skills_desktop_prefs as prefs
        text, _cut = prefs._clean_toast_text(
            "a\u206ab\u180ec\U000e0001d", 120)
        self.assertEqual(text, "abcd")


class WatcherKindTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_memory_watchers import (
            MemoryWatchersMixin)

        class Host(MemoryWatchersMixin, QWidget):
            def closeEvent(self, event):
                event.accept()

        self.host = Host()
        self.addCleanup(self.host.close)

    def test_kind_normalised_at_event_gate(self):
        import voice_assistant.gui.window_memory_watchers as wmw
        added = []
        self.host.settings = object()
        self.host._add_system = added.append
        self.host._maybe_speak_watcher_notice = \
            lambda kind, message: False
        self.host._tray_notice_if_hidden = \
            lambda kind, message: False
        gates = {"watchers/enabled": True, "watchers/battery": False}
        with mock.patch.object(
                wmw, "qsettings_get",
                lambda key, settings=None: gates[key]):
            self.host._on_watcher_event(
                " Battery_Critical ", "Battery dying.")
        self.assertEqual(added, [])

    def test_junk_kind_and_message_shapes(self):
        added = []
        self.host.settings = object()
        self.host._add_system = added.append
        self.host._maybe_speak_watcher_notice = \
            lambda kind, message: False
        self.host._tray_notice_if_hidden = \
            lambda kind, message: False
        self.host._on_watcher_event(123, {"x": 1})
        self.host._on_watcher_event("battery_low", 456)
        self.assertEqual(added, [])

    def test_critical_speech_kind_and_empty_message(self):
        host = self.host
        earcons = types.SimpleNamespace(
            n=0, alert=lambda: setattr(earcons, "n", earcons.n + 1))
        host.earcons = earcons
        host._connected = True
        host.worker = types.SimpleNamespace(loop=object())
        host._in_call = lambda: True
        queued = []
        host._queue_call_notice = \
            lambda kind, message: queued.append((kind, message))
        self.assertTrue(host._maybe_speak_watcher_notice(
            " Battery_Critical ", "Battery dying"))
        self.assertEqual(earcons.n, 1)
        self.assertEqual(queued, [("battery_critical",
                                   "Battery dying")])
        self.assertFalse(host._maybe_speak_watcher_notice(
            "battery_critical", "\u202e\u200b"))
        self.assertEqual(earcons.n, 1)


class ToastQueueTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_chat_bubbles import (
            ChatBubblesMixin)

        class FakeToast:
            def __init__(self, text, attention=False):
                self.text = text
                self.attention = attention
                self._dismissed = False
                self.on_dismiss = None
                self._shown_at = time.monotonic()

            def dismiss(self):
                self._dismissed = True

            def restart(self):
                pass

        class Host(ChatBubblesMixin, QWidget):
            def __init__(self):
                QWidget.__init__(self)
                self._toast_queue = []
                self._active_toast = None
                self.shown = []

            def _show_toast_now(self, text, attention):
                toast = FakeToast(text, attention)
                self._active_toast = toast
                self.shown.append((text, attention))
                return True

            def _animate_enabled(self):
                return False

        self.host = Host()
        self.host.show()
        self.addCleanup(self.host.close)

    def test_attention_upgrade_drops_queued_duplicate(self):
        host = self.host
        self.assertTrue(host.show_toast("same"))
        host._toast_queue.append(("same", False, time.monotonic()))
        self.assertTrue(host.show_toast("same", attention=True))
        self.assertEqual(host._toast_queue, [])
        self.assertEqual(
            host.shown, [("same", False), ("same", True)])

    def test_preempt_preserves_original_stamp(self):
        host = self.host
        self.assertTrue(host.show_toast("calm one"))
        old = time.monotonic() - 100
        host._active_toast._shown_at = old
        self.assertTrue(host.show_toast("urgent", attention=True))
        self.assertEqual(len(host._toast_queue), 1)
        self.assertEqual(host._toast_queue[0][0], "calm one")
        self.assertEqual(host._toast_queue[0][2], old)

    def test_dropped_report_without_surface(self):
        host = self.host
        host._toast_dropped = 3
        host._add_system = None
        host._toast_dismissed(None)
        self.assertEqual(host._toast_dropped_reported, 3)


class TrayStateAndSyncTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_shell_tray import (
            ShellTrayMixin)

        class Host(ShellTrayMixin, QWidget):
            def closeEvent(self, event):
                event.accept()

        self.host = Host()
        self.host.settings = object()
        self.addCleanup(self.host.close)

    def test_state_tokens_clauses_and_negation(self):
        tips = []
        self.host.tray = types.SimpleNamespace(
            setIcon=lambda icon: None, setToolTip=tips.append)
        self.host._tray_state_icon = lambda color: color
        cases = [
            ("NOT CONNECTED", "Disconnected"),
            ("aren't listening", "Ready"),
            ("not error, listening", "Listening"),
            ("error but listening", "Error"),
            ("NOT REALLY LISTENING", "Ready"),
            ("LISTENING", "Listening"),
        ]
        for state, label in cases:
            self.host._update_tray_state(state)
            self.assertTrue(
                tips[-1].endswith(label), (state, tips[-1]))

    def test_sync_raising_actions_do_not_raise(self):
        class Boom:
            def isChecked(self):
                return True

            def setChecked(self, value):
                raise RuntimeError("boom")

            def setText(self, text):
                raise RuntimeError("boom")

        self.host.tray_mute_action = Boom()
        self.host.btn_mute = None
        self.host.tray_brain_cloud_action = Boom()
        self.host.tray_brain_local_action = Boom()
        self.host._brain_engine = lambda: "local"
        self.host._sync_tray_menu_state()


class ConfirmAndToastTextTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.window_services_confirm import (
            ServicesConfirmMixin)

        class Host(ServicesConfirmMixin, QWidget):
            def closeEvent(self, event):
                event.accept()

        self.host = Host()
        self.host.hide()
        self.addCleanup(self.host.close)

    def test_confirm_history_capped_and_hidden_stripped(self):
        host = self.host
        host.tray = _Tray()
        now = time.monotonic()
        host._confirm_tray_history = [
            (now, "t%d" % i, "b") for i in range(5000)]
        self.assertFalse(host._confirm_tray_notice("new", "body"))
        self.assertLessEqual(len(host._confirm_tray_history), 100)
        host._confirm_tray_history = []
        self.assertTrue(host._confirm_tray_notice(
            "Ti\u206atle", "Bo\U000e0001dy\ud800"))
        self.assertEqual(host.tray.msgs[-1][0], "Title")
        self.assertEqual(host.tray.msgs[-1][1], "Body")

    def test_toast_plain_text_hidden_stripped(self):
        from voice_assistant.gui.design_system.toasts import (
            _plain_text, display_text)
        self.assertEqual(
            _plain_text("a\u206ab\u180ec\U000e0001d\ud800e"),
            "abcde")
        self.assertEqual(display_text("ok\u206a"), "ok")


if __name__ == "__main__":
    unittest.main()
