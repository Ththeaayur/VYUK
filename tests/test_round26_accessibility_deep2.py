from __future__ import annotations

import os
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_pkg = types.ModuleType("voice_assistant")
_pkg.__path__ = [str(ROOT)]
sys.modules.setdefault("voice_assistant", _pkg)
_core = types.ModuleType("voice_assistant.core")
_core.__path__ = [str(ROOT / "core")]
sys.modules.setdefault("voice_assistant.core", _core)

try:
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QApplication, QLineEdit, QPushButton, QVBoxLayout, QWidget)
    _QT = True
except Exception:
    _QT = False


def _app():
    return QApplication.instance() or QApplication([])


@unittest.skipUnless(_QT, "Qt unavailable")
class DialogFocusTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        from gui.accessibility import install_accessibility

        install_accessibility(self.app)
        self.parent = QWidget()
        self.parent.setWindowTitle("Main")
        layout = QVBoxLayout(self.parent)
        self.first = QPushButton("First")
        self.second = QPushButton("Second")
        layout.addWidget(self.first)
        layout.addWidget(self.second)
        self.parent.show()
        self.app.processEvents()
        self.second.setFocus()
        self.app.processEvents()

    def tearDown(self):
        self.parent.close()
        self.app.processEvents()

    def test_confirm_focus_returns_to_opener(self):
        from gui.design_system.dialogs import HudDialog

        seen = {}

        def close_it():
            try:
                widget = self.app.focusWidget()
                seen["text"] = widget.text() if widget else None
            finally:
                QTest.keyClick(self.app.focusWidget(),
                               Qt.Key.Key_Escape)

        QTimer.singleShot(400, close_it)
        result = HudDialog.confirm(self.parent, "Delete?", "Sure?")
        self.assertEqual(seen.get("text"), "No")
        self.app.processEvents()
        self.assertFalse(result)
        self.assertIs(self.app.focusWidget(), self.second)

    def test_prompt_focuses_field_not_ok(self):
        from gui.design_system.dialogs import HudDialog

        seen = {}

        def probe():
            try:
                widget = self.app.focusWidget()
                seen["type"] = type(widget)
                seen["name"] = widget.accessibleName()
            finally:
                self.app.activeWindow().reject()

        QTimer.singleShot(400, probe)
        HudDialog.prompt(self.parent, "PIN", "Enter PIN",
                         placeholder="PIN", masked=True)
        self.app.processEvents()
        self.assertIs(seen["type"], QLineEdit)
        self.assertEqual(seen["name"], "PIN")
        self.assertIs(self.app.focusWidget(), self.second)

    def test_prompt_tab_chain_field_show_ok_cancel(self):
        from gui.design_system.dialogs import HudDialog

        order = []

        def probe():
            try:
                for _ in range(4):
                    widget = self.app.focusWidget()
                    order.append(
                        widget.accessibleName() or widget.text()
                        if hasattr(widget, "text") else "")
                    QTest.keyClick(widget, Qt.Key.Key_Tab)
                    self.app.processEvents()
            finally:
                self.app.activeWindow().reject()

        QTimer.singleShot(400, probe)
        HudDialog.prompt(self.parent, "PIN", "Enter PIN",
                         placeholder="PIN", masked=True)
        self.assertEqual(order, ["PIN", "Show", "OK", "Cancel"])

    def test_prompt_confirm_error_announced(self):
        from gui.accessibility import last_announcement
        from gui.design_system.dialogs import HudDialog

        seen = {}

        def probe():
            dialog = self.app.activeModalWidget() or \
                self.app.activeWindow()
            try:
                dialog._prompt_confirm_first.setText("abc")
                dialog._prompt_confirm_second.setText("xyz")
                dialog._buttons["ok"].click()
                self.app.processEvents()
                seen["error_visible"] = \
                    dialog._prompt_confirm_error.isVisible()
            finally:
                dialog.reject()

        QTimer.singleShot(400, probe)
        HudDialog.prompt_confirm(self.parent, "Set PIN", "Choose",
                                 "Type it again")
        self.assertTrue(seen.get("error_visible"))
        message, assertive = last_announcement()
        self.assertIn("They did not match", message)
        self.assertTrue(assertive)

    def test_details_toggle_before_ok_in_tab_chain(self):
        from gui.accessibility import last_announcement
        from gui.design_system.dialogs import HudDialog

        order = []

        def probe():
            try:
                for _ in range(2):
                    widget = self.app.focusWidget()
                    order.append(widget.text())
                    QTest.keyClick(widget, Qt.Key.Key_Tab)
                    self.app.processEvents()
                toggle = next(
                    b for b in self.app.activeWindow().findChildren(
                        QPushButton) if b.text() == "Details")
                toggle.click()
                self.app.processEvents()
            finally:
                self.app.activeWindow().reject()

        QTimer.singleShot(400, probe)
        HudDialog.details(self.parent, "Error", "Failed", "trace")
        self.assertEqual(order, ["OK", "Details"])
        self.assertEqual(last_announcement()[0], "Details shown")

    def test_pick_color_swatches_named_checkable(self):
        from gui.design_system.dialogs import HudDialog

        seen = {}

        def probe():
            dialog = self.app.activeModalWidget() or \
                self.app.activeWindow()
            try:
                seen["focus_type"] = type(self.app.focusWidget())
                seen["focus_name"] = \
                    self.app.focusWidget().accessibleName()
                seen["buttons"] = dict(dialog._pick_color_buttons)
            finally:
                dialog.reject()

        QTimer.singleShot(400, probe)
        HudDialog.pick_color(self.parent, "Accent")
        self.assertIs(seen["focus_type"], QLineEdit)
        self.assertEqual(seen["focus_name"], "Hex colour")
        for name, (_hex, button) in seen["buttons"].items():
            self.assertEqual(button.text(), "")
            self.assertEqual(button.accessibleName(), f"{name} accent")
            self.assertTrue(button.isCheckable())
        checked = [name for name, (_h, b) in seen["buttons"].items()
                   if b.isChecked()]
        self.assertEqual(checked, ["Cyan"])

    def test_countdown_announces_and_describes(self):
        from gui.accessibility import last_announcement
        from gui.design_system.dialogs import HudDialog

        dialog = HudDialog(self.parent, title="Approve?")
        dialog.add_body("Allow it?")
        dialog.add_buttons([("no", "No", "reject", True, False)])
        dialog.attach_countdown(9, "this is denied")
        self.app.processEvents()
        self.assertEqual(
            dialog._countdown_bar.accessibleDescription(),
            "this is denied")
        message, assertive = last_announcement()
        self.assertIn("seconds left", message)
        self.assertIn("this is denied", message)
        self.assertTrue(assertive)
        dialog.stop_countdown()
        dialog.close()

    def test_plan_dialog_tab_chain_and_focus_return(self):
        from gui.plan_approval_dialog import build_plan_approval_dialog

        dialog = build_plan_approval_dialog(
            self.parent, "task",
            {"approvable": [{"index": 0, "tool": "x",
                             "label": "Open app", "summary": ""}],
             "still_individual": [], "no_ask": 0})
        dialog.show()
        self.app.processEvents()
        self.assertEqual(self.app.focusWidget().text(),
                         "Ask me each time")
        order = []
        for _ in range(3):
            widget = self.app.focusWidget()
            order.append(widget.text() if hasattr(widget, "text")
                         and widget.text() else type(widget).__name__)
            QTest.keyClick(widget, Qt.Key.Key_Tab)
            self.app.processEvents()
        self.assertEqual(
            order,
            ["Ask me each time", "Approve these steps", "QListWidget"])
        dialog.close()
        self.app.processEvents()
        self.assertIs(self.app.focusWidget(), self.second)


@unittest.skipUnless(_QT, "Qt unavailable")
class ContrastTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()

    def test_readable_helpers_reach_floor(self):
        from gui.design_system.palette import (
            contrast_ratio, ink_on, readable_on)
        from gui.theme import ACCENT_CHOICES

        for _name, accent, _a2 in ACCENT_CHOICES:
            for surface in ("#FFFFFF", "#04090E", "#132C3E"):
                fixed = readable_on(accent, surface)
                self.assertGreaterEqual(
                    contrast_ratio(fixed, surface), 4.5,
                    (accent, surface, fixed))
                ink = ink_on(accent, "#04090E", "#FFFFFF")
                self.assertGreaterEqual(
                    contrast_ratio(ink, accent), 4.5, (accent, ink))

    def test_badge_readable_named_and_mouse_transparent(self):
        from gui.design_system.palette import contrast_ratio
        from gui.sidebar_badges import make_badge, set_badge

        button = QPushButton("Activity")
        button.resize(220, 40)
        button.show()
        badge = make_badge(button, accent="#1D6FE0",
                           on_accent="#04090E")
        set_badge(badge, button, 3, False, accent="#1D6FE0",
                  on_accent="#04090E", label="pending approvals")
        self.app.processEvents()
        self.assertEqual(badge.accessibleName(),
                         "3 pending approvals")
        self.assertTrue(badge.testAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        sheet = badge.styleSheet()
        colours = [part.strip().rstrip(";").split()[-1]
                   for part in sheet.split(";")
                   if "background:" in part or "color:" in part]
        self.assertEqual(len(colours), 2)
        self.assertGreaterEqual(
            contrast_ratio(colours[0], colours[1]), 4.5, sheet)
        set_badge(badge, button, 0, False)
        self.assertEqual(badge.accessibleName(), "")
        self.assertFalse(badge.isVisible())
        button.close()

    def test_toast_light_theme_border_and_label_name(self):
        from gui.design_system.palette import contrast_ratio
        from gui.design_system.toasts import HudToast

        parent = QWidget()
        parent.show()
        toast = HudToast(parent, "word " * 100, attention=True)
        toast.set_theme({"surface_l2": "#FFFFFF", "text": "#EEEEEE"})
        sheet = toast.styleSheet()
        border = sheet.split("border: 1px solid ")[1].split(";")[0]
        self.assertGreaterEqual(
            contrast_ratio(border, "#FFFFFF"), 3.0, sheet)
        colour = sheet.split("; color: ")[1].split(";")[0]
        self.assertGreaterEqual(
            contrast_ratio(colour, "#FFFFFF"), 4.5, sheet)
        self.assertEqual(toast._label.accessibleName(), toast.text)
        self.assertGreater(len(toast._label.accessibleName()),
                           len(toast._label.text()))
        toast.dismiss()
        parent.close()

    def test_dialog_default_button_ink_readable_in_light(self):
        from gui.design_system.dialogs import HudDialog
        from gui.design_system.palette import contrast_ratio
        from gui.theme import resolve_theme

        theme = resolve_theme("Cyan", mode="Light")
        dialog = HudDialog(None, title="Sure?")
        dialog.set_theme(theme.tokens())
        sheet = dialog.styleSheet()
        rule = sheet.split("QPushButton#hudDefaultBtn {")[1]
        rule = rule.split("}")[0]
        background = rule.split("background-color: ")[1].split(";")[0]
        colour = rule.split("; color: ")[1].split(";")[0]
        self.assertGreaterEqual(
            contrast_ratio(colour, background), 4.5, rule)
        dialog.close()

    def test_error_state_fix_ink_readable_in_light(self):
        from gui.design_system.error_state import ErrorState
        from gui.design_system.palette import contrast_ratio

        state = ErrorState(headline="Failed", sentence="Try again")
        state.set_theme({"accent": "#35D6FF", "bg": "#FFFFFF",
                         "text": "#111111",
                         "text_muted": "#444444"})
        sheet = state.styleSheet()
        rule = sheet.split("QPushButton#errorFix {")[1].split("}")[0]
        background = rule.split("background-color: ")[1].split(";")[0]
        colour = rule.split("; color: ")[1].split(";")[0]
        self.assertGreaterEqual(
            contrast_ratio(colour, background), 4.5, rule)
        inline = sheet.split(
            "ErrorState[inline='true'] QPushButton#errorFix {")[1]
        inline_colour = inline.split("; color: ")[1].split(";")[0]
        self.assertGreaterEqual(
            contrast_ratio(inline_colour, "#FFFFFF"), 4.5, inline)


@unittest.skipUnless(_QT, "Qt unavailable")
class DynamicContentTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()

    def test_status_pill_name_follows_text_and_severity(self):
        from gui.accessibility import last_announcement
        from gui.design_system.pills import StatusPill

        pill = StatusPill(text="Working", severity="info")
        pill.show()
        self.app.processEvents()
        self.assertEqual(pill.accessibleName(), "Working")
        pill.set_text("Failed")
        self.assertEqual(pill.accessibleName(), "Failed")
        pill.set_severity("danger")
        self.assertEqual(last_announcement()[0], "Failed")
        pill.close()

    def test_always_allow_status_announced(self):
        from gui.accessibility import last_announcement
        from gui.always_allow_dialog import AlwaysAllowDialog

        dialog = AlwaysAllowDialog(None, settings={})
        dialog._set_status("Removed sending email")
        self.assertEqual(last_announcement()[0],
                         "Removed sending email")
        dialog.close()


if __name__ == "__main__":
    unittest.main()
