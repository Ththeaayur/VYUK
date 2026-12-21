import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys
import time
import types
import unittest
from pathlib import Path
from unittest import mock

TREE = Path(__file__).resolve().parent.parent
_ADDED = []


def setUpModule():
    for key, path in (
        ("voice_assistant", str(TREE)),
        ("voice_assistant.core", str(TREE / "core")),
        ("voice_assistant.gui", str(TREE / "gui")),
    ):
        if key not in sys.modules:
            pkg = types.ModuleType(key)
            pkg.__path__ = [path]
            sys.modules[key] = pkg
            _ADDED.append(key)


def tearDownModule():
    for key in _ADDED:
        if not any(name.startswith(key + ".") for name in sys.modules):
            sys.modules.pop(key, None)
    _ADDED.clear()


try:
    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QFocusEvent, QKeyEvent, QMouseEvent
    from PySide6.QtWidgets import QApplication
    QT_AVAILABLE = True
except Exception:
    QT_AVAILABLE = False


@unittest.skipUnless(QT_AVAILABLE, "PySide6 not available")
class OrbCase(unittest.TestCase):
    def setUp(self):
        self.app = QApplication.instance() or QApplication([])
        from voice_assistant.gui import mini_orb as mo
        self.mo = mo
        self.orb = mo.MiniOrb()
        self.orb.move(200, 200)
        self.orb.show()
        self.app.processEvents()
        self.events = []
        for name in ("on_click", "on_double_click", "on_ptt_press",
                     "on_ptt_release"):
            setattr(self.orb, name,
                    lambda name=name: self.events.append(name))
        self.addCleanup(self._close)

    def _close(self):
        self.orb.close()
        self.orb.deleteLater()
        self.app.processEvents()

    def mouse(self, kind, x=210, y=210):
        buttons = Qt.MouseButton.NoButton \
            if kind == QEvent.Type.MouseButtonRelease \
            else Qt.MouseButton.LeftButton
        return QMouseEvent(
            kind, QPointF(10, 10), QPointF(x, y),
            Qt.MouseButton.LeftButton, buttons,
            Qt.KeyboardModifier.NoModifier)

    def key(self, kind, key, modifiers=Qt.KeyboardModifier.NoModifier):
        return QKeyEvent(kind, key, modifiers)


class FocusLossTests(OrbCase):
    def test_focus_out_releases_push_to_talk(self):
        self.orb.keyPressEvent(
            self.key(QEvent.Type.KeyPress, Qt.Key.Key_Space))
        self.orb._on_hold_timeout()
        self.orb.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        self.assertFalse(self.orb._holding)
        self.assertEqual(self.events, ["on_ptt_press", "on_ptt_release"])
        self.orb.keyReleaseEvent(
            self.key(QEvent.Type.KeyRelease, Qt.Key.Key_Space))
        self.assertEqual(self.events, ["on_ptt_press", "on_ptt_release"])

    def test_focus_out_cancels_pending_tap_and_drag(self):
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress))
        self.orb.mouseReleaseEvent(
            self.mouse(QEvent.Type.MouseButtonRelease))
        self.assertTrue(self.orb._tap_timer.isActive())
        self.orb.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        self.assertFalse(self.orb._tap_timer.isActive())
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress, 210, 210))
        self.orb.mouseMoveEvent(
            self.mouse(QEvent.Type.MouseMove, 300, 210))
        self.assertTrue(self.orb._dragging)
        with mock.patch.object(self.mo, "qsettings_set_noted") as save:
            self.orb.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut))
        self.assertFalse(self.orb._dragging)
        save.assert_called()


class KeyIdentityTests(OrbCase):
    def test_other_key_release_does_not_end_hold(self):
        self.orb.keyPressEvent(
            self.key(QEvent.Type.KeyPress, Qt.Key.Key_Space))
        self.orb._on_hold_timeout()
        self.orb.keyPressEvent(
            self.key(QEvent.Type.KeyPress, Qt.Key.Key_Return))
        self.orb.keyReleaseEvent(
            self.key(QEvent.Type.KeyRelease, Qt.Key.Key_Return))
        self.assertTrue(self.orb._holding)
        self.assertEqual(self.events, ["on_ptt_press"])
        self.orb.keyReleaseEvent(
            self.key(QEvent.Type.KeyRelease, Qt.Key.Key_Space))
        self.assertEqual(self.events, ["on_ptt_press", "on_ptt_release"])

    def test_modified_activation_keys_do_not_talk(self):
        for modifier in (Qt.KeyboardModifier.ControlModifier,
                         Qt.KeyboardModifier.AltModifier,
                         Qt.KeyboardModifier.MetaModifier):
            self.orb.keyPressEvent(self.key(
                QEvent.Type.KeyPress, Qt.Key.Key_Space, modifier))
            self.orb.keyReleaseEvent(self.key(
                QEvent.Type.KeyRelease, Qt.Key.Key_Space, modifier))
            self.assertIsNone(self.orb._press_global)
        self.assertEqual(self.events, [])


class CrossDeviceTests(OrbCase):
    def test_mouse_cannot_hijack_key_press(self):
        self.orb.keyPressEvent(
            self.key(QEvent.Type.KeyPress, Qt.Key.Key_Space))
        press_at = self.orb._press_global
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress, 500, 500))
        self.assertEqual(self.orb._press_global, press_at)
        self.orb.mouseReleaseEvent(
            self.mouse(QEvent.Type.MouseButtonRelease, 500, 500))
        self.assertEqual(self.events, [])
        self.orb.keyReleaseEvent(
            self.key(QEvent.Type.KeyRelease, Qt.Key.Key_Space))
        self.assertEqual(self.events, ["on_click"])

    def test_mouse_press_during_key_hold_keeps_talking(self):
        self.orb.keyPressEvent(
            self.key(QEvent.Type.KeyPress, Qt.Key.Key_Space))
        self.orb._on_hold_timeout()
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress, 500, 500))
        self.orb.mouseDoubleClickEvent(
            self.mouse(QEvent.Type.MouseButtonDblClick, 500, 500))
        self.assertTrue(self.orb._holding)
        self.assertEqual(self.events, ["on_ptt_press"])
        self.orb.keyReleaseEvent(
            self.key(QEvent.Type.KeyRelease, Qt.Key.Key_Space))
        self.assertEqual(self.events, ["on_ptt_press", "on_ptt_release"])

    def test_key_cannot_hijack_mouse_drag(self):
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress, 210, 210))
        self.orb.mouseMoveEvent(
            self.mouse(QEvent.Type.MouseMove, 300, 210))
        self.orb.keyPressEvent(
            self.key(QEvent.Type.KeyPress, Qt.Key.Key_Space))
        self.orb.keyReleaseEvent(
            self.key(QEvent.Type.KeyRelease, Qt.Key.Key_Space))
        self.assertTrue(self.orb._dragging)
        self.assertEqual(self.events, [])


class DoubleClickTests(OrbCase):
    def test_double_click_during_hold_releases_first(self):
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress))
        self.orb._on_hold_timeout()
        self.orb.mouseDoubleClickEvent(
            self.mouse(QEvent.Type.MouseButtonDblClick))
        self.assertEqual(
            self.events,
            ["on_ptt_press", "on_ptt_release", "on_double_click"])
        self.orb.mouseReleaseEvent(
            self.mouse(QEvent.Type.MouseButtonRelease))
        self.assertEqual(len(self.events), 3)

    def test_double_click_during_drag_persists_move_first(self):
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress, 210, 210))
        self.orb.mouseMoveEvent(
            self.mouse(QEvent.Type.MouseMove, 300, 210))
        with mock.patch.object(self.mo, "qsettings_set_noted") as save:
            self.orb.mouseDoubleClickEvent(
                self.mouse(QEvent.Type.MouseButtonDblClick, 300, 210))
        save.assert_called()
        self.assertFalse(self.orb._dragging)
        self.assertEqual(self.events, ["on_double_click"])


class PointerRowTests(OrbCase):
    def test_junk_target_and_candidate_clear_stale_rows(self):
        self.orb.set_pointer_target({"title": "Bank"})
        self.orb.set_pointer_target("junk")
        self.assertIsNone(self.orb.pointer_target)
        self.orb.set_pointer_candidate({"title": "Mail"})
        self.orb.set_pointer_candidate(123)
        self.assertIsNone(self.orb.pointer_candidate)
        menu = self.orb.build_context_menu()
        labels = [action.text() for action in menu.actions()]
        self.assertFalse(any("Look here" in label for label in labels))
        self.assertFalse(
            any("Stop watching" in label for label in labels))

    def test_future_candidate_stamp_expires(self):
        self.orb.set_pointer_candidate({"title": "Mail"})
        self.orb._pointer_candidate_at = time.monotonic() + 1000
        menu = self.orb.build_context_menu()
        labels = [action.text() for action in menu.actions()]
        self.assertFalse(any("Look here" in label for label in labels))
        self.assertIsNone(self.orb.pointer_candidate)


class RestoreTests(OrbCase):
    def test_raising_saved_position_still_constructs(self):
        class Bad:
            def x(self):
                raise RuntimeError("boom")

            def y(self):
                return 10

        with mock.patch.object(self.mo, "qsettings_get",
                               return_value=Bad()):
            orb = self.mo.MiniOrb()
        try:
            self.assertGreaterEqual(
                self.mo.orb_visible_fraction(
                    (orb.pos().x(), orb.pos().y()),
                    orb._screen_rects()), 0.5)
        finally:
            orb.close()
            orb.deleteLater()

    def test_raising_position_store_still_constructs(self):
        with mock.patch.object(
                self.mo, "qsettings_get",
                side_effect=RuntimeError("store boom")):
            orb = self.mo.MiniOrb()
        try:
            self.assertGreaterEqual(
                self.mo.orb_visible_fraction(
                    (orb.pos().x(), orb.pos().y()),
                    orb._screen_rects()), 0.5)
        finally:
            orb.close()
            orb.deleteLater()


class KeyboardReachTests(OrbCase):
    def test_arrow_keys_move_and_persist(self):
        start = self.orb.pos()
        with mock.patch.object(self.mo, "qsettings_set_noted") as save:
            self.orb.keyPressEvent(
                self.key(QEvent.Type.KeyPress, Qt.Key.Key_Right))
            self.orb.keyPressEvent(self.key(
                QEvent.Type.KeyPress, Qt.Key.Key_Down,
                Qt.KeyboardModifier.ShiftModifier))
        self.assertEqual(self.orb.pos(), start + QPoint(10, 50))
        self.assertEqual(save.call_count, 2)

    def test_arrow_keys_do_not_move_during_press(self):
        self.orb.keyPressEvent(
            self.key(QEvent.Type.KeyPress, Qt.Key.Key_Space))
        start = self.orb.pos()
        self.orb.keyPressEvent(
            self.key(QEvent.Type.KeyPress, Qt.Key.Key_Right))
        self.assertEqual(self.orb.pos(), start)

    def test_menu_key_opens_context_menu(self):
        with mock.patch.object(self.orb, "_open_context_menu") as open_menu:
            self.orb.keyPressEvent(
                self.key(QEvent.Type.KeyPress, Qt.Key.Key_Menu))
            self.orb.keyPressEvent(self.key(
                QEvent.Type.KeyPress, Qt.Key.Key_F10,
                Qt.KeyboardModifier.ShiftModifier))
        self.assertEqual(open_menu.call_count, 2)


class HudAndStateTests(OrbCase):
    def test_expand_with_no_content_stays_collapsed(self):
        self.orb.expand_hud()
        self.assertFalse(self.orb.is_hud_expanded())
        self.assertEqual(self.orb.width(), 92)
        self.orb.set_hud(heard="hello")
        self.orb.expand_hud()
        self.assertTrue(self.orb.is_hud_expanded())

    def test_canvas_state_failure_reads_unknown(self):
        with mock.patch.object(
                self.orb.visualizer, "set_state",
                side_effect=RuntimeError("canvas boom")):
            self.orb.set_state("LISTENING")
        self.assertEqual(self.orb._state, "UNKNOWN")
        self.assertIn("Unknown", self.orb.toolTip())
        self.assertAlmostEqual(self.orb.windowOpacity(), 0.55, places=2)


if __name__ == "__main__":
    unittest.main()
