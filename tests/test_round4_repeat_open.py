"""Repeat-open accumulation: cycling surfaces must not stack objects."""

from __future__ import annotations

import gc
import os
import pathlib
import sys
import threading
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import QEvent, QObject, QTimer
    from PySide6.QtWidgets import QApplication, QDialog, QMenu, QWidget
    from PySide6.QtCore import QParallelAnimationGroup, QPropertyAnimation
    _QT = True
except Exception:
    _QT = False

from tests.test_chat_ui import WindowBase, _QT as _CHAT_QT


@unittest.skipUnless(_QT and _CHAT_QT, "Qt unavailable")
class RepeatOpenWindowTests(WindowBase):
    @classmethod
    def setUpClass(cls):
        cls._base = WindowBase()
        cls._base.setUp()
        cls.window = cls._base.window
        cls.app = cls._base.app

    @classmethod
    def tearDownClass(cls):
        cls._base.tearDown()

    def setUp(self):
        self.window = type(self).window
        self.app = type(self).app
        self._window = self.window

    def tearDown(self):
        pass

    def _pump(self):
        self.app.processEvents()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        gc.collect()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()

    def _count(self, kind):
        return len(self.window.findChildren(kind))

    def _fds(self):
        try:
            return len(os.listdir("/proc/self/fd"))
        except Exception:
            return -1

    def test_page_cycles_do_not_stack_animations_or_widgets(self):
        for index in range(15):
            self.window._show_page(index)
        self._pump()
        groups = self._count(QParallelAnimationGroup)
        widgets = self._count(QWidget)
        timers = self._count(QTimer)
        threads = threading.active_count()
        fds = self._fds()
        for _round in range(2):
            for index in range(15):
                self.window._show_page(index)
            self.window._show_chat_page()
            self.window._show_home_page()
        self._pump()
        self.assertLessEqual(
            self._count(QParallelAnimationGroup), groups + 1)
        self.assertLessEqual(self._count(QWidget), widgets + 25)
        self.assertLessEqual(self._count(QTimer), timers + 2)
        self.assertLessEqual(threading.active_count(), threads + 2)
        if fds >= 0:
            self.assertLessEqual(self._fds(), fds + 4)

    def test_palette_shortcuts_summon_cycles_stay_flat(self):
        from voice_assistant.gui.w9_wiring_summon import (
            show_summon_window)
        self.window._show_command_palette()
        self._pump()
        self.window._palette.close()
        self.window._show_shortcuts_sheet()
        self._pump()
        self.window._shortcuts_sheet.close()
        summon = show_summon_window(self.window)
        self._pump()
        summon.hide()
        self._pump()
        objects = self._count(QObject)
        palette_anims = len(
            self.window._palette.findChildren(QPropertyAnimation))
        for _round in range(10):
            self.window._show_command_palette()
            self.app.processEvents()
            self.window._palette.close()
            self.window._show_shortcuts_sheet()
            self.app.processEvents()
            self.window._shortcuts_sheet.close()
            summon = show_summon_window(self.window)
            self.app.processEvents()
            summon.hide()
        self._pump()
        self.assertLessEqual(
            len(self.window._palette.findChildren(
                QPropertyAnimation)),
            palette_anims + 1)
        self.assertLessEqual(self._count(QObject), objects + 30)

    def test_menu_cycles_do_not_stack_menus(self):
        self._pump()
        menus = self._count(QMenu)

        def _close_popup():
            popup = QApplication.activePopupWidget()
            if popup is not None:
                popup.close()

        for _round in range(5):
            for name in ("_show_header_overflow_menu",
                         "_show_composer_overflow_menu",
                         "_show_voice_chip_menu"):
                QTimer.singleShot(30, _close_popup)
                getattr(self.window, name)()
        self._pump()
        self.assertLessEqual(self._count(QMenu), menus + 1)

    def test_open_dialog_cycles_do_not_stack_dialogs(self):
        from voice_assistant.gui.always_allow_dialog import (
            open_always_allow_dialog)
        from voice_assistant.gui.browser_connect_dialog import (
            open_browser_connect_dialog)
        for opener, attr in (
                (open_always_allow_dialog, "_always_allow_dialog"),
                (open_browser_connect_dialog,
                 "_browser_connect_dialog")):
            opener(self.window)
            self._pump()
            dialog = getattr(self.window, attr, None)
            if dialog is not None:
                dialog.close()
            self._pump()
        dialogs = self._count(QDialog)
        for _round in range(8):
            for opener, attr in (
                    (open_always_allow_dialog,
                     "_always_allow_dialog"),
                    (open_browser_connect_dialog,
                     "_browser_connect_dialog")):
                opener(self.window)
                self.app.processEvents()
                dialog = getattr(self.window, attr, None)
                if dialog is not None:
                    dialog.close()
                self.app.processEvents()
        self._pump()
        self.assertLessEqual(self._count(QDialog), dialogs + 1)

    def test_exec_dialog_cycles_do_not_stack_dialogs(self):
        from voice_assistant.gui.design_system.dialogs import HudDialog
        from voice_assistant.gui.pending_question import (
            present_question_dialog)
        pending = {"tool": "write_file", "label": "write",
                   "question": "Which file?", "options": []}
        result = present_question_dialog(
            self.window, pending, timeout_s=0.02)
        self.assertEqual(result["outcome"], "timeout")
        self._pump()
        dialogs = self._count(QDialog)
        for _round in range(8):
            result = present_question_dialog(
                self.window, pending, timeout_s=0.02)
            self.assertEqual(result["outcome"], "timeout")
        for _round in range(8):
            def _reject():
                for widget in QApplication.topLevelWidgets():
                    if isinstance(widget, QDialog) \
                            and widget.isVisible():
                        widget.reject()
            QTimer.singleShot(30, _reject)
            self.assertFalse(HudDialog.confirm(
                self.window, "Repeat open", "Close me"))
        self._pump()
        self.assertLessEqual(self._count(QDialog), dialogs + 1)

    def test_mini_orb_and_status_strip_toggles_stay_flat(self):
        self.window._set_mini_orb_visible(True)
        self.window._set_status_strip_visible(True)
        self._pump()
        objects = self._count(QObject)
        timers = self._count(QTimer)
        for _round in range(20):
            self.window._set_mini_orb_visible(False)
            self.window._set_status_strip_visible(False)
            self.window._set_mini_orb_visible(True)
            self.window._set_status_strip_visible(True)
        self._pump()
        self.assertLessEqual(self._count(QObject), objects + 10)
        self.assertLessEqual(self._count(QTimer), timers + 1)
        strip = getattr(self.window, "vitals_strip", None)
        if strip is not None:
            self.window._set_status_strip_visible(False)
            self._pump()
            timer = getattr(strip, "_timer", None)
            if timer is not None:
                self.assertFalse(timer.isActive())
            self.window._set_status_strip_visible(True)
            self._pump()


if __name__ == "__main__":
    unittest.main()
