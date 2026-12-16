from __future__ import annotations

import json
import os
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QAbstractButton, QLabel
    _QT = True
except Exception:
    _QT = False

from tests.test_chat_ui import WindowBase, _QT as _CHAT_QT


class ExecDialogCleanupTests(unittest.TestCase):
    def test_every_exec_dialog_site_schedules_delete(self):
        offenders = []
        for path in sorted((ROOT / "gui").rglob("*.py")):
            lines = path.read_text(errors="ignore").splitlines()
            for index, line in enumerate(lines):
                if ".exec()" not in line:
                    continue
                if line.strip().startswith("#"):
                    continue
                if "menu.exec" in line:
                    window = "\n".join(lines[index:index + 4])
                else:
                    window = "\n".join(
                        lines[max(0, index - 25):index + 4])
                if "deleteLater" not in window:
                    offenders.append(
                        f"{path.relative_to(ROOT)}:{index + 1}")
        self.assertEqual(offenders, [])


@unittest.skipUnless(_QT and _CHAT_QT, "Qt unavailable")
class GuiExhaustiveWindowTests(WindowBase):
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

    def test_icon_only_controls_have_accessible_names(self):
        self.window.resize(900, 600)
        self.window.show()
        self.app.processEvents()
        self.window._show_page(4)
        for button in self.window.nav_buttons:
            self.assertTrue(button.accessibleName())
        for name, button in self.window.theme_buttons.items():
            if name != "Custom":
                self.assertEqual(
                    button.accessibleName(), f"{name} theme")
        self.assertEqual(
            self.window.btn_wake.accessibleName(), "Wake word")
        self.assertEqual(
            self.window._w9_pack_combo.accessibleName(),
            "Saved theme pack")

    def test_saved_theme_pack_selection_applies(self):
        window = self.window
        window._show_page(4)
        self.app.processEvents()
        window.settings.setValue("theme_pack/name", "Round5")
        window.settings.setValue(
            "theme_pack/tokens",
            json.dumps({"accent": "#35D6FF"}))
        window.settings.setValue("theme", "Cyan")
        window.settings.setValue("appearance/custom_hex", "")
        combo = window._w9_pack_combo
        combo.clear()
        combo.addItem("Round5")
        combo.setCurrentIndex(0)
        combo.activated.emit(0)
        self.app.processEvents()
        self.assertEqual(
            str(window.settings.value("theme", "")), "Custom")
        self.assertEqual(
            str(window.settings.value(
                "appearance/custom_hex", "")), "#35D6FF")
        self.assertIn("Round5", window._w9_pack_status.text())

    def test_cost_and_today_dialogs_build_and_cycle_flat(self):
        import gc
        from PySide6.QtCore import QEvent, QObject, QTimer
        from voice_assistant.gui.window_cost import build_cost_dialog
        from voice_assistant.gui.window_today import build_today_dialog
        window = self.window

        def pump():
            self.app.processEvents()
            self.app.sendPostedEvents(
                None, QEvent.Type.DeferredDelete)
            self.app.processEvents()
            gc.collect()
            self.app.sendPostedEvents(
                None, QEvent.Type.DeferredDelete)
            self.app.processEvents()

        window._wait_home_fetch_workers(15000)
        pump()
        for builder in (build_cost_dialog, build_today_dialog):
            dialog, _widgets = builder(window)
            dialog.finished.connect(dialog.deleteLater)
            QTimer.singleShot(10, dialog.reject)
            dialog.exec()
            pump()
            before = len(window.findChildren(QObject))
            for _ in range(3):
                dialog, _widgets = builder(window)
                dialog.finished.connect(dialog.deleteLater)
                QTimer.singleShot(10, dialog.reject)
                dialog.exec()
                pump()
            self.assertLessEqual(
                len(window.findChildren(QObject)), before + 2)

    def test_pages_render_without_button_overlap_at_sizes(self):
        window = self.window
        for width, height in ((900, 600), (1280, 720),
                              (1920, 1080)):
            window.resize(width, height)
            window.show()
            self.app.processEvents()
            for index in range(window.pages.count()):
                window._show_page(index)
                self.app.processEvents()
                page = window.pages.currentWidget()
                labels = [
                    item for item in page.findChildren(QLabel)
                    if item.isVisible() and item.text().strip()]
                self.assertTrue(labels, (width, height, index))
                rects = []
                for button in page.findChildren(QAbstractButton):
                    if not button.isVisible() or button.width() <= 0:
                        continue
                    top_left = button.mapTo(
                        window, button.rect().topLeft())
                    rect = (top_left.x(), top_left.y(),
                            button.width(), button.height())
                    if rect[0] + rect[2] <= 0 or rect[1] + rect[3] <= 0:
                        continue
                    if rect[0] >= width or rect[1] >= height:
                        continue
                    rects.append((button, rect))
                for first in range(len(rects)):
                    for second in range(first + 1, len(rects)):
                        left, a = rects[first]
                        right, b = rects[second]
                        if left.isAncestorOf(right):
                            continue
                        if right.isAncestorOf(left):
                            continue
                        overlap_x = max(
                            0, min(a[0] + a[2], b[0] + b[2])
                            - max(a[0], b[0]))
                        overlap_y = max(
                            0, min(a[1] + a[3], b[1] + b[3])
                            - max(a[1], b[1]))
                        self.assertLessEqual(
                            overlap_x * overlap_y,
                            0.25 * min(a[2] * a[3], b[2] * b[3]),
                            (width, height, index, a, b))


@unittest.skipUnless(_QT and _CHAT_QT, "Qt unavailable")
class LightThemeTextTests(WindowBase):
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

    def tearDown(self):
        pass

    def test_card_empty_error_follow_light_theme(self):
        from gui.design_system.cards import Card
        from gui.design_system.empty import EmptyState
        from gui.design_system.error_state import ErrorState
        from gui.style import TEXT, THEMES, _resolve_theme
        resolved = _resolve_theme(THEMES["Light"])
        for widget in (Card(title="T", state_word="ok",
                            state_severity="success"),
                       EmptyState(headline="H", sentence="S"),
                       ErrorState(headline="E", sentence="S")):
            widget.set_theme(resolved)
            sheet = widget.styleSheet().lower()
            self.assertIn(resolved["text"].lower(), sheet)
            self.assertNotIn(TEXT.lower(), sheet)
            widget.deleteLater()

    def test_inline_house_text_rewrites_and_restores(self):
        from gui.style import TEXT, THEMES, _resolve_theme
        label = QLabel("probe", self.window)
        label.setStyleSheet("color: %s; background: transparent;" % TEXT)
        light = _resolve_theme(THEMES["Light"])
        self.window._refresh_inline_house_text(light)
        self.assertIn(light["text"].lower(),
                      label.styleSheet().lower())
        dark = _resolve_theme(THEMES["Cyan"])
        self.window._refresh_inline_house_text(dark)
        self.assertIn(TEXT.lower(), label.styleSheet().lower())
        label.deleteLater()


if __name__ == "__main__":
    unittest.main()
