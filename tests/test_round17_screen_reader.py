from __future__ import annotations

import collections
import os
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QAccessible
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import (
        QAbstractButton,
        QApplication,
        QComboBox,
        QDateTimeEdit,
        QDial,
        QDoubleSpinBox,
        QLineEdit,
        QListWidget,
        QPlainTextEdit,
        QProgressBar,
        QPushButton,
        QScrollArea,
        QSlider,
        QSpinBox,
        QTableWidget,
        QTextEdit,
        QToolButton,
        QTreeWidget,
        QWidget,
    )
    _QT = True
except Exception:
    _QT = False

from tests.test_chat_ui import WindowBase, _QT as _CHAT_QT

INTERACTIVE = (
    QAbstractButton, QLineEdit, QComboBox, QSlider, QSpinBox,
    QDoubleSpinBox, QListWidget, QTableWidget, QTreeWidget,
    QTextEdit, QPlainTextEdit, QDateTimeEdit, QDial, QProgressBar,
) if _QT else ()

PAGES = (
    "Home", "Activity", "Memory", "Skills", "Settings", "Pulse",
    "Senses", "Doctor", "Calendar", "Inbox", "Contacts", "Calls",
    "Notes", "Finance", "Devices",
)


def _effective(widget):
    iface = QAccessible.queryAccessibleInterface(widget)
    if iface is None:
        return "", ""
    return (
        iface.text(QAccessible.Text.Name) or "",
        iface.text(QAccessible.Text.Description) or "",
    )


def _visible_chain(widget):
    current = widget
    while current is not None:
        if not current.isVisible():
            return False
        current = current.parentWidget()
    return True


@unittest.skipUnless(_QT, "Qt unavailable")
class AccessibleNameFilterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])
        from gui.accessibility import install_accessibility

        install_accessibility(cls.app)

    def _shown(self, widget):
        self.addCleanup(widget.close)
        self.addCleanup(widget.deleteLater)
        widget.show()
        self.app.processEvents()
        return widget

    def test_placeholder_becomes_edit_name(self):
        edit = self._shown(QLineEdit())
        edit.setPlaceholderText("Search memory…")
        edit.hide()
        edit.show()
        self.app.processEvents()
        self.assertEqual(_effective(edit)[0], "Search memory")

    def test_explicit_edit_name_wins_over_placeholder(self):
        edit = QLineEdit()
        edit.setAccessibleName("Your name")
        edit.setPlaceholderText("e.g. Aayur")
        self._shown(edit)
        self.assertEqual(_effective(edit)[0], "Your name")

    def test_glyph_button_named_from_tooltip(self):
        button = QToolButton()
        button.setText("▾")
        button.setToolTip("Expand / collapse briefing")
        self._shown(button)
        self.assertEqual(
            _effective(button)[0], "Expand / collapse briefing")

    def test_icon_only_button_named_from_tooltip(self):
        button = QPushButton()
        button.setToolTip("Attach a file")
        self._shown(button)
        self.assertEqual(_effective(button)[0], "Attach a file")

    def test_text_button_keeps_its_text_name(self):
        button = QPushButton("Save")
        button.setToolTip("Save the note to disk")
        self._shown(button)
        self.assertEqual(_effective(button)[0], "Save")

    def test_combo_label_reaches_description(self):
        combo = QComboBox()
        combo.addItems(["Charon", "Aoede"])
        combo.setAccessibleName("Voice")
        self._shown(combo)
        name, description = _effective(combo)
        self.assertEqual(name, "Charon")
        self.assertEqual(description, "Voice")

    def test_combo_tooltip_label_reaches_description(self):
        combo = QComboBox()
        combo.addItems(["All kinds"])
        combo.setToolTip("Timeline kind filter")
        self._shown(combo)
        self.assertEqual(
            _effective(combo)[1], "Timeline kind filter")

    def test_progress_bar_named_from_object_name(self):
        bar = QProgressBar()
        bar.setObjectName("homeDownloadBar")
        self._shown(bar)
        self.assertEqual(_effective(bar)[0], "Home Download Bar")

    def test_scroll_area_tab_stop_is_named(self):
        area = QScrollArea()
        area.setWidget(QWidget())
        self._shown(area)
        self.assertTrue(_effective(area)[0])

    def test_spinbox_inner_edit_inherits_name(self):
        spin = QSpinBox()
        spin.setAccessibleName("Briefing hour")
        self._shown(spin)
        inner = spin.findChild(QLineEdit)
        self.assertIsNotNone(inner)
        self.assertEqual(_effective(inner)[0], "Briefing hour")

    def test_window_named_from_title(self):
        window = QWidget()
        window.setWindowTitle("VYUK — confirm a critical action")
        self._shown(window)
        self.assertEqual(
            window.accessibleName(),
            "VYUK — confirm a critical action")


@unittest.skipUnless(_QT, "Qt unavailable")
class AnnouncementTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_announce_records_and_delivers_polite(self):
        from gui.accessibility import announce, last_announcement

        delivered = []
        original = QAccessible.updateAccessibility
        QAccessible.updateAccessibility = delivered.append
        try:
            host = QWidget()
            host.show()
            self.assertTrue(announce("Saved your note", widget=host))
            host.close()
            host.deleteLater()
        finally:
            QAccessible.updateAccessibility = original
        self.assertEqual(last_announcement(), ("Saved your note", False))
        self.assertEqual(len(delivered), 1)
        self.assertEqual(delivered[0].message(), "Saved your note")
        self.assertEqual(
            delivered[0].politeness(),
            QAccessible.AnnouncementPoliteness.Polite)

    def test_announce_assertive_and_empty_refused(self):
        from gui.accessibility import announce, last_announcement

        delivered = []
        original = QAccessible.updateAccessibility
        QAccessible.updateAccessibility = delivered.append
        try:
            host = QWidget()
            host.show()
            self.assertFalse(announce("   ", widget=host))
            self.assertTrue(announce(
                "Something waits", assertive=True, widget=host))
            host.close()
            host.deleteLater()
        finally:
            QAccessible.updateAccessibility = original
        self.assertEqual(last_announcement(), ("Something waits", True))
        self.assertEqual(len(delivered), 1)
        self.assertEqual(
            delivered[0].politeness(),
            QAccessible.AnnouncementPoliteness.Assertive)

    def test_toast_named_and_announced(self):
        from gui.accessibility import last_announcement
        from gui.design_system import HudToast

        parent = QWidget()
        parent.resize(800, 600)
        parent.show()
        toast = HudToast(parent, "Saved your note", animate=False)
        toast.show_at_parent_corner()
        self.app.processEvents()
        self.assertEqual(toast.accessibleName(), "Saved your note")
        self.assertEqual(last_announcement(), ("Saved your note", False))
        toast.close()
        toast.deleteLater()
        parent.close()
        parent.deleteLater()

    def test_attention_toast_announces_assertive(self):
        from gui.accessibility import last_announcement
        from gui.design_system import HudToast

        parent = QWidget()
        parent.resize(800, 600)
        parent.show()
        toast = HudToast(
            parent, "Download failed", attention=True, animate=False)
        toast.show_at_parent_corner()
        self.app.processEvents()
        self.assertEqual(last_announcement(), ("Download failed", True))
        toast.close()
        toast.deleteLater()
        parent.close()
        parent.deleteLater()


@unittest.skipUnless(_QT and _CHAT_QT, "Qt unavailable")
class ScreenReaderWindowTests(WindowBase):
    @classmethod
    def setUpClass(cls):
        cls._base = WindowBase()
        cls._base.setUp()
        cls.window = cls._base.window
        cls.app = cls._base.app
        cls.window.resize(1200, 800)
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

    def test_every_page_visible_control_named(self):
        offenders = []
        for index, page in enumerate(PAGES):
            self.window._show_page(index)
            self.app.processEvents()
            for widget in self.window.findChildren(QWidget):
                if not isinstance(widget, INTERACTIVE):
                    continue
                if not _visible_chain(widget):
                    continue
                name, _description = _effective(widget)
                if not name.strip() or not any(
                        ch.isalnum() for ch in name):
                    offenders.append(
                        f"{page}: {type(widget).__name__}/"
                        f"{widget.objectName()} name={name!r}")
        self.assertEqual(offenders, [])

    def test_every_visible_combo_carries_its_label(self):
        offenders = []
        for index, page in enumerate(PAGES):
            self.window._show_page(index)
            self.app.processEvents()
            for widget in self.window.findChildren(QComboBox):
                if not _visible_chain(widget):
                    continue
                _name, description = _effective(widget)
                if not description.strip():
                    offenders.append(
                        f"{page}: combo value={widget.currentText()!r}")
        self.assertEqual(offenders, [])

    def test_no_duplicate_focusable_names_per_page(self):
        offenders = []
        for index, page in enumerate(PAGES):
            self.window._show_page(index)
            self.app.processEvents()
            counts = collections.Counter()
            for widget in self.window.findChildren(QWidget):
                if not isinstance(widget, INTERACTIVE):
                    continue
                if not _visible_chain(widget):
                    continue
                if widget.focusPolicy() == Qt.FocusPolicy.NoFocus:
                    continue
                if widget.objectName() == "qt_spinbox_lineedit":
                    continue
                name, _description = _effective(widget)
                if name.strip():
                    counts[name.strip().lower()] += 1
            for name, count in counts.items():
                if count > 1:
                    offenders.append(f"{page}: {name!r} x{count}")
        self.assertEqual(offenders, [])

    def test_home_tab_stops_named_and_visible(self):
        self.window._show_page(0)
        QTest.qWait(600)
        self.window.activateWindow()
        self.window.raise_()
        self.app.processEvents()
        nav = self.window.nav_buttons[0]
        nav.setFocus(Qt.FocusReason.TabFocusReason)
        self.app.processEvents()
        offenders = []
        for _step in range(45):
            focused = self.app.focusWidget() or self.window
            QTest.keyClick(focused, Qt.Key.Key_Tab)
            self.app.processEvents()
            stop = self.app.focusWidget()
            if stop is None:
                offenders.append("focus lost")
                break
            if not _visible_chain(stop):
                offenders.append(
                    f"hidden stop {type(stop).__name__}/"
                    f"{stop.objectName()}")
            name, _description = _effective(stop)
            if isinstance(stop, INTERACTIVE) and (
                    not name.strip()
                    or not any(ch.isalnum() for ch in name)):
                offenders.append(
                    f"unnamed stop {type(stop).__name__}/"
                    f"{stop.objectName()} name={name!r}")
        self.assertEqual(offenders, [])

    def test_confirm_dialog_names_its_consequence(self):
        dialog = self.window._build_confirm_dialog(
            "send_email", "to a@b.c subject Hi")
        self.addCleanup(dialog.close)
        self.addCleanup(dialog.deleteLater)
        dialog.show()
        self.app.processEvents()
        self.assertTrue(dialog.accessibleName().strip())
        self.assertIn("Don't allow", dialog.accessibleDescription())
        focused = self.app.focusWidget()
        self.assertIsNotNone(focused)
        self.assertEqual(_effective(focused)[0], "Don't allow")

    def test_notify_announces(self):
        from voice_assistant.gui.accessibility import (
            last_announcement)

        self.window._notify("Your reminder is set")
        self.app.processEvents()
        self.assertEqual(
            last_announcement(), ("Your reminder is set", False))

    def test_mini_orb_name_and_nudge_announcement(self):
        from voice_assistant.gui.accessibility import (
            last_announcement)
        from voice_assistant.gui.mini_orb import MiniOrb

        orb = MiniOrb()
        self.addCleanup(orb.close)
        self.addCleanup(orb.deleteLater)
        orb.set_state("LISTENING")
        self.assertIn("Listening", orb.accessibleName())
        orb.set_nudge(True, "an approval")
        self.assertIn("something waits", orb.accessibleName())
        self.assertEqual(
            last_announcement(),
            ("VYUK: something waits: an approval", True))
        orb.set_nudge(True, "an approval")
        self.assertEqual(
            last_announcement(),
            ("VYUK: something waits: an approval", True))


    def test_status_strip_name_carries_word(self):
        strip = self.window.vitals_strip
        strip._render()
        word = strip.word_button.text()
        self.assertEqual(
            strip.word_button.accessibleName(),
            f"System status: {word}")
        self.assertEqual(
            strip.dot_button.focusPolicy(), Qt.FocusPolicy.NoFocus)


@unittest.skipUnless(_QT, "Qt unavailable")
class BubbleDescriptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_bubble_description_carries_content(self):
        from gui.window_widgets_bubble import ChatBubble

        bubble = ChatBubble("VYUK", "The meeting moved to Friday.", False)
        self.addCleanup(bubble.close)
        self.addCleanup(bubble.deleteLater)
        self.assertEqual(bubble.accessibleName(), "Message from VYUK")
        self.assertEqual(
            bubble.accessibleDescription(),
            "The meeting moved to Friday.")
        bubble.set_text("Actually, Saturday.")
        self.assertEqual(
            bubble.accessibleDescription(), "Actually, Saturday.")


if __name__ == "__main__":
    unittest.main()
