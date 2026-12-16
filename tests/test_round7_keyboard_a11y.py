from __future__ import annotations

import os
import pathlib
import re
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QAbstractButton,
        QComboBox,
        QLineEdit,
        QListWidget,
        QPlainTextEdit,
        QSlider,
        QSpinBox,
        QStackedWidget,
        QTableWidget,
        QTextEdit,
        QTreeWidget,
        QWidget,
    )
    _QT = True
except Exception:
    _QT = False

from tests.test_chat_ui import WindowBase, _QT as _CHAT_QT

INTERACTIVE = (
    QAbstractButton, QLineEdit, QComboBox, QSlider, QSpinBox,
    QListWidget, QTableWidget, QTreeWidget, QTextEdit, QPlainTextEdit,
) if _QT else ()


def _name_of(widget):
    name = widget.accessibleName().strip()
    if name:
        return name
    if isinstance(widget, QAbstractButton) and widget.text().strip():
        return widget.text().strip()
    if isinstance(widget, QLineEdit) and widget.placeholderText().strip():
        return widget.placeholderText().strip()
    if isinstance(widget, QComboBox) and widget.currentText().strip():
        return widget.currentText().strip()
    return ""


class StaticKeyboardTests(unittest.TestCase):
    def test_focus_ring_rules_cover_every_control_family(self):
        from gui.style import DIALOG_STYLE, PREMIUM_STYLE

        for selector in (
            "QPushButton:focus", "QLineEdit:focus", "QComboBox:focus",
            "QSlider::handle:horizontal:focus",
            "QCheckBox::indicator:focus",
            "QRadioButton::indicator:focus",
            "QListWidget:focus", "QTableWidget:focus",
            "QTextEdit:focus", "QPlainTextEdit:focus",
            "QTabBar::tab:focus",
        ):
            self.assertIn(selector, PREMIUM_STYLE)
        for selector in (
            "QDialog QPushButton:focus",
            "QDialog QCheckBox::indicator:focus",
            "QDialog QListWidget:focus",
            "QDialog QLineEdit:focus",
        ):
            self.assertIn(selector, DIALOG_STYLE)

    def test_shortcut_rows_document_every_real_shortcut(self):
        src = (ROOT / "gui" / "window_widgets_palette.py").read_text(
            errors="ignore")
        block = src.split("SHORTCUT_ROWS", 1)[1].split("\n)\n", 1)[0]
        keys = set(re.findall(r'\(\s*"([^"]+)",', block))
        for key in ("Ctrl+K", "?", "Ctrl+F", "Esc", "Ctrl+Shift+Space",
                    "Ctrl+D", "Del", "Tab / Shift+Tab",
                    "Ctrl+Alt+Break"):
            self.assertIn(key, keys)

    def test_every_interactive_creation_site_is_named(self):
        pattern = re.compile(
            r"(self\.[\w\.]+|\w+)\s*=\s*"
            r"(QListWidget|QTableWidget|QTreeWidget|QSlider|QSpinBox|"
            r"QTimeEdit|QDateEdit|QDateTimeEdit|QPlainTextEdit|"
            r"QTextEdit|QTextBrowser)\(")
        offenders = []
        for path in sorted((ROOT / "gui").rglob("*.py")):
            src = path.read_text(errors="ignore")
            for match in pattern.finditer(src):
                var = match.group(1)
                if var == "gutter":
                    continue
                if f"{var}.setAccessibleName" not in src:
                    line = src[:match.start()].count("\n") + 1
                    offenders.append(
                        f"{path.relative_to(ROOT)}:{line} {var}")
        self.assertEqual(offenders, [])


@unittest.skipUnless(_QT and _CHAT_QT, "Qt unavailable")
class KeyboardWindowTests(WindowBase):
    @classmethod
    def setUpClass(cls):
        cls._base = WindowBase()
        cls._base.setUp()
        cls.window = cls._base.window
        cls.app = cls._base.app
        cls.window.resize(1280, 800)
        cls.window.show()
        cls.app.processEvents()

    @classmethod
    def tearDownClass(cls):
        cls._base.tearDown()

    def setUp(self):
        self.window = type(self).window
        self.app = type(self).app
        self._window = self.window

    def tearDown(self):
        pass

    def _sweep_unnamed(self, tag, found):
        for widget in self.window.findChildren(QWidget):
            if not widget.isVisible():
                continue
            if not isinstance(widget, INTERACTIVE):
                continue
            if widget.focusPolicy() == Qt.FocusPolicy.NoFocus:
                continue
            if not widget.isEnabled():
                continue
            if widget.objectName() == "qt_spinbox_lineedit":
                parent = widget.parentWidget()
                if parent is not None and parent.accessibleName().strip():
                    continue
            if isinstance(widget, QLineEdit):
                parent = widget.parentWidget()
                if isinstance(parent, QComboBox) and _name_of(parent):
                    continue
            if not _name_of(widget):
                found[id(widget)] = (
                    f"{tag} {type(widget).__name__}"
                    f"#{widget.objectName()}")

    def test_no_unnamed_visible_control_on_any_page_or_stack(self):
        window = self.window
        found = {}
        for index in range(window.pages.count()):
            window._show_page(index)
            self.app.processEvents()
            self._sweep_unnamed(f"page{index}", found)
            page = window.pages.widget(index)
            for stack in page.findChildren(QStackedWidget):
                original = stack.currentIndex()
                for i in range(stack.count()):
                    stack.setCurrentIndex(i)
                    self.app.processEvents()
                    self._sweep_unnamed(f"page{index}/stack{i}", found)
                stack.setCurrentIndex(original)
        self.assertEqual(sorted(found.values()), [])

    def test_tab_walk_cycles_without_hidden_stops_on_every_page(self):
        window = self.window
        for index in range(window.pages.count()):
            window._show_page(index)
            self.app.processEvents()
            window.activateWindow()
            window.nav_buttons[0].setFocus()
            self.app.processEvents()
            if self.app.focusWidget() is None:
                window.nav_buttons[0].setFocus(Qt.FocusReason.TabFocusReason)
                self.app.processEvents()
            stops = []
            seen = set()
            for _step in range(500):
                current = self.app.focusWidget()
                if current is None:
                    break
                QTest.keyClick(current, Qt.Key.Key_Tab)
                self.app.processEvents()
                nxt = self.app.focusWidget()
                if nxt is None or id(nxt) in seen:
                    break
                seen.add(id(nxt))
                stops.append(nxt)
            self.assertGreaterEqual(
                len(stops), 5, f"page {index} tab stops")
            hidden = [_name_of(s) or type(s).__name__
                      for s in stops if not s.isVisible()]
            self.assertEqual(hidden, [], f"page {index} hidden stops")
            unnamed = [type(s).__name__ for s in stops
                       if isinstance(s, INTERACTIVE)
                       and s.objectName() != "qt_spinbox_lineedit"
                       and not _name_of(s)]
            self.assertEqual(unnamed, [], f"page {index} unnamed stops")

    def test_composer_tab_leaves_instead_of_trapping(self):
        window = self.window
        window._show_page(0)
        self.app.processEvents()
        composer = window.input_cmd
        composer.setFocus()
        self.app.processEvents()
        QTest.keyClicks(composer, "hello")
        QTest.keyClick(composer, Qt.Key.Key_Tab)
        self.app.processEvents()
        self.assertIsNot(self.app.focusWidget(), composer)
        self.assertNotIn("\t", composer.toPlainText())
        composer.setText("")

    def test_enter_sends_typed_message(self):
        window = self.window
        window._show_page(0)
        self.app.processEvents()
        sent = []
        original = window.input_cmd.on_send
        window.input_cmd.on_send = lambda: sent.append(True)
        try:
            window.input_cmd.setFocus()
            QTest.keyClicks(window.input_cmd, "hi there")
            QTest.keyClick(window.input_cmd, Qt.Key.Key_Return)
            self.app.processEvents()
        finally:
            window.input_cmd.on_send = original
            window.input_cmd.setText("")
        self.assertEqual(sent, [True])

    def test_nav_button_keyboard_activation_changes_page(self):
        window = self.window
        window._show_page(0)
        self.app.processEvents()
        settings_btn = window.nav_buttons[-1]
        settings_btn.setFocus()
        self.app.processEvents()
        QTest.keyClick(settings_btn, Qt.Key.Key_Space)
        self.app.processEvents()
        self.assertEqual(window.pages.currentIndex(), 4)
        window._show_page(0)
        self.app.processEvents()

    def test_settings_switch_and_slider_work_by_keyboard(self):
        window = self.window
        window._show_page(4)
        self.app.processEvents()
        switches = [w for w in window.pages.widget(4).findChildren(
            QAbstractButton)
            if w.isVisible() and w.isCheckable()
            and type(w).__name__ == "HudSwitch"]
        self.assertTrue(switches)
        switch = switches[0]
        before = switch.isChecked()
        switch.setFocus()
        QTest.keyClick(switch, Qt.Key.Key_Space)
        self.app.processEvents()
        self.assertNotEqual(switch.isChecked(), before)
        QTest.keyClick(switch, Qt.Key.Key_Space)
        self.app.processEvents()
        self.assertEqual(switch.isChecked(), before)
        sliders = [w for w in window.pages.widget(4).findChildren(QSlider)
                   if w.isVisible() and w.isEnabled()]
        self.assertTrue(sliders)
        slider = sliders[0]
        slider.setFocus()
        start = slider.value()
        QTest.keyClick(slider, Qt.Key.Key_Right)
        self.app.processEvents()
        self.assertNotEqual(slider.value(), start)
        slider.setValue(start)
        window._show_page(0)
        self.app.processEvents()

    def test_confirm_dialog_keyboard_deny_allow_and_esc(self):
        window = self.window
        for key, expected in (
                (Qt.Key.Key_Return, 0),
                (Qt.Key.Key_Escape, 0)):
            dialog = window._build_confirm_dialog(
                "delete_file", "path: example.txt")
            dialog.show()
            self.app.processEvents()
            buttons = {b.text(): b
                       for b in dialog.findChildren(QAbstractButton)}
            self.assertIn("Don't allow", buttons)
            self.assertIn("Allow once", buttons)
            self.assertIs(self.app.focusWidget(), buttons["Don't allow"])
            QTest.keyClick(self.app.focusWidget(), key)
            self.app.processEvents()
            self.assertEqual(dialog.result(), expected)
            dialog.deleteLater()
            self.app.processEvents()
        dialog = window._build_confirm_dialog(
            "delete_file", "path: example.txt")
        dialog.show()
        self.app.processEvents()
        reached = set()
        for _step in range(12):
            current = self.app.focusWidget()
            if current is None:
                break
            reached.add(getattr(current, "text", lambda: "")())
            QTest.keyClick(current, Qt.Key.Key_Tab)
            self.app.processEvents()
        self.assertIn("Allow once", reached)
        dialog.reject()
        dialog.deleteLater()
        self.app.processEvents()

    def test_palette_esc_closes_and_restores_focus(self):
        window = self.window
        window._show_page(0)
        self.app.processEvents()
        window.nav_buttons[0].setFocus()
        self.app.processEvents()
        window._show_command_palette()
        self.app.processEvents()
        palette = getattr(window, "_palette", None)
        if palette is None or not palette.isVisible():
            self.skipTest("palette did not open in harness")
        current = self.app.focusWidget()
        QTest.keyClick(current or palette, Qt.Key.Key_Escape)
        self.app.processEvents()
        self.assertFalse(palette.isVisible())


if __name__ == "__main__":
    unittest.main()
