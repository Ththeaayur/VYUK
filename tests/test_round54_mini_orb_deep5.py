import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import sys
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
    from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QUrl
    from PySide6.QtGui import QDropEvent, QKeyEvent, QMouseEvent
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

    def key(self, kind, key, modifiers=Qt.KeyboardModifier.NoModifier,
            repeat=False):
        return QKeyEvent(kind, key, modifiers, "", repeat, 1)

    def drop_event(self):
        self._mime = QMimeData()
        self._mime.setUrls([QUrl.fromLocalFile("/tmp/a.txt")])
        return QDropEvent(
            QPointF(10, 10), Qt.DropAction.CopyAction, self._mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)


class KeyboardReachTests(OrbCase):
    def test_arrow_autorepeat_moves_activation_autorepeat_ignored(self):
        start = self.orb.pos()
        with mock.patch.object(self.mo, "qsettings_set_noted"):
            self.orb.keyPressEvent(
                self.key(QEvent.Type.KeyPress, Qt.Key.Key_Right))
            self.orb.keyPressEvent(self.key(
                QEvent.Type.KeyPress, Qt.Key.Key_Right, repeat=True))
            self.orb.keyPressEvent(self.key(
                QEvent.Type.KeyPress, Qt.Key.Key_Right, repeat=True))
        self.assertEqual(self.orb.pos(), start + QPoint(30, 0))
        self.orb.keyPressEvent(self.key(
            QEvent.Type.KeyPress, Qt.Key.Key_Space, repeat=True))
        self.assertIsNone(self.orb._press_global)
        self.assertEqual(self.events, [])

    def test_accessible_description_hints_and_hud(self):
        self.assertIn("Hold Space to talk",
                      self.orb.accessibleDescription())
        self.assertIn("Arrow keys move", self.orb.accessibleDescription())
        self.orb.set_hud(heard="open chrome", step="Opening Chrome",
                         timer_label="Tea in 5 min")
        desc = self.orb.accessibleDescription()
        self.assertIn("open chrome", desc)
        self.assertIn("Opening Chrome", desc)
        self.assertIn("Tea in 5 min", desc)
        self.orb.clear_hud()
        self.assertNotIn("Opening Chrome",
                         self.orb.accessibleDescription())

    def test_menu_close_restores_keyboard_focus(self):
        self.orb.setFocus()
        self.app.processEvents()
        self.assertTrue(self.orb.hasFocus())
        menu = mock.Mock()
        menu.exec.side_effect = lambda pos: self.orb.clearFocus()
        with mock.patch.object(self.orb, "build_context_menu",
                               return_value=menu):
            self.orb._open_context_menu(QPoint(200, 200))
        self.assertTrue(self.orb.hasFocus())

    def test_shift_activation_does_not_talk_keypad_enter_does(self):
        for key in (Qt.Key.Key_Space, Qt.Key.Key_Return,
                    Qt.Key.Key_Enter):
            self.orb.keyPressEvent(self.key(
                QEvent.Type.KeyPress, key,
                Qt.KeyboardModifier.ShiftModifier))
            self.orb.keyReleaseEvent(self.key(
                QEvent.Type.KeyRelease, key,
                Qt.KeyboardModifier.ShiftModifier))
            self.assertIsNone(self.orb._press_global)
        self.assertEqual(self.events, [])
        self.orb.keyPressEvent(self.key(
            QEvent.Type.KeyPress, Qt.Key.Key_Enter,
            Qt.KeyboardModifier.KeypadModifier))
        self.assertIsNotNone(self.orb._press_global)
        self.orb.keyReleaseEvent(self.key(
            QEvent.Type.KeyRelease, Qt.Key.Key_Enter,
            Qt.KeyboardModifier.KeypadModifier))
        self.assertEqual(self.events, ["on_click"])

    def test_arrow_move_cancels_pending_tap(self):
        self.orb.mousePressEvent(self.mouse(QEvent.Type.MouseButtonPress))
        self.orb.mouseReleaseEvent(
            self.mouse(QEvent.Type.MouseButtonRelease))
        self.assertTrue(self.orb._tap_timer.isActive())
        with mock.patch.object(self.mo, "qsettings_set_noted"):
            self.orb.keyPressEvent(
                self.key(QEvent.Type.KeyPress, Qt.Key.Key_Right))
        self.assertFalse(self.orb._tap_timer.isActive())
        self.assertEqual(self.events, [])


class LabelAndAnnounceTests(OrbCase):
    def test_hidden_characters_stripped_from_labels(self):
        self.orb.set_nudge(True, "pay\u202eevil\u200bnow\x85line")
        self.assertNotIn("\u202e", self.orb.toolTip())
        self.assertNotIn("\u200b", self.orb.accessibleName())
        self.assertIn("payevilnow line", self.orb.toolTip())
        self.orb.flash_status_note("hi\u202ethere\u200b\x07you")
        self.assertEqual(self.orb.toolTip(), "VYUK \u2014 hithere you")
        self.orb.set_pointer_target({"title": "Bank\u202eevil"})
        self.assertNotIn("\u202e", self.orb.toolTip())

    def test_pointer_target_announces_only_on_change(self):
        with mock.patch.object(self.mo, "announce") as ann:
            self.orb.set_pointer_target(None)
            self.orb.set_pointer_target({"title": "Bank"})
            self.orb.set_pointer_target({"title": "Bank"})
            self.orb.set_pointer_target(None)
            self.orb.set_pointer_target(None)
        said = [call.args[0] for call in ann.call_args_list]
        self.assertEqual(
            said, ["VYUK: Watching Bank", "VYUK: No longer watching"])


class HudTruthTests(OrbCase):
    def test_timer_fired_announced_once_and_new_timer_clears_it(self):
        with mock.patch.object(self.mo, "announce") as ann:
            self.orb.set_hud_timer_fired("tea")
            self.orb.set_hud_timer_fired("tea")
        self.assertEqual(len(ann.call_args_list), 1)
        self.assertIn("tea", ann.call_args_list[0].args[0])
        self.assertTrue(self.orb.visualizer.hud_timer_fired)
        self.orb.set_hud(timer_label=None, timer_frac=None)
        self.assertTrue(self.orb.visualizer.hud_timer_fired)
        self.orb.set_hud(timer_label="5 min left", timer_frac=0.5)
        self.assertFalse(self.orb.visualizer.hud_timer_fired)
        self.assertFalse(self.orb._hud_fired_clear_timer.isActive())

    def test_clear_hud_stops_fired_clear_timer(self):
        self.orb.set_hud_timer_fired("tea")
        self.assertTrue(self.orb._hud_fired_clear_timer.isActive())
        self.orb.clear_hud()
        self.assertFalse(self.orb._hud_fired_clear_timer.isActive())
        self.assertFalse(self.orb.visualizer.hud_timer_fired)

    def test_collapse_during_hold_defers_move_until_release(self):
        self.orb.set_hud(heard="hello")
        self.orb.move(700, 200)
        self.orb.expand_hud()
        self.assertEqual(self.orb.pos(), QPoint(500, 200))
        self.orb.keyPressEvent(
            self.key(QEvent.Type.KeyPress, Qt.Key.Key_Space))
        self.orb._on_hold_timeout()
        self.orb.collapse_hud()
        self.assertEqual(self.orb.pos(), QPoint(500, 200))
        self.assertTrue(self.orb._holding)
        self.orb.keyReleaseEvent(
            self.key(QEvent.Type.KeyRelease, Qt.Key.Key_Space))
        self.assertEqual(self.orb.pos(), QPoint(700, 200))
        self.assertEqual(self.events, ["on_ptt_press", "on_ptt_release"])

    def test_expand_during_press_defers_fit_until_release(self):
        self.orb.set_hud(heard="hello")
        self.orb.move(700, 200)
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress, 710, 210))
        self.orb.expand_hud()
        self.assertEqual(self.orb.pos(), QPoint(700, 200))
        self.assertTrue(self.orb.is_hud_expanded())
        self.orb.mouseReleaseEvent(
            self.mouse(QEvent.Type.MouseButtonRelease, 710, 210))
        self.assertEqual(self.orb.pos(), QPoint(500, 200))
        self.orb.collapse_hud()
        self.assertEqual(self.orb.pos(), QPoint(700, 200))


class GestureConflictTests(OrbCase):
    def test_drop_cancels_pending_tap_and_refused_during_hold(self):
        drops = []
        self.orb.on_drop_files = lambda paths: drops.append(paths)
        self.orb.mousePressEvent(self.mouse(QEvent.Type.MouseButtonPress))
        self.orb.mouseReleaseEvent(
            self.mouse(QEvent.Type.MouseButtonRelease))
        self.assertTrue(self.orb._tap_timer.isActive())
        self.orb.dropEvent(self.drop_event())
        self.assertEqual(drops, [["/tmp/a.txt"]])
        self.assertFalse(self.orb._tap_timer.isActive())
        self.orb.mousePressEvent(self.mouse(QEvent.Type.MouseButtonPress))
        self.orb._on_hold_timeout()
        self.orb.dropEvent(self.drop_event())
        self.assertEqual(drops, [["/tmp/a.txt"]])
        self.assertTrue(self.orb._holding)
        self.orb.mouseReleaseEvent(
            self.mouse(QEvent.Type.MouseButtonRelease))
        self.assertEqual(self.events, ["on_ptt_press", "on_ptt_release"])


class StateHonestyTests(OrbCase):
    def test_canvas_partial_failure_rolls_back_to_disconnected(self):
        def bad(state):
            self.orb.visualizer.state = state
            raise RuntimeError("canvas boom")

        with mock.patch.object(self.orb.visualizer, "set_state", bad):
            self.orb.set_state("LISTENING")
        self.assertEqual(self.orb._state, "UNKNOWN")
        self.assertEqual(self.orb.visualizer.state, "DISCONNECTED")
        self.assertIn("Unknown", self.orb.toolTip())

    def test_muted_private_reduced_exact_true_only(self):
        canvas = self.orb.visualizer
        canvas.set_muted("false")
        self.assertFalse(canvas.is_muted())
        canvas.set_private_mode("false")
        self.assertFalse(canvas.is_private_mode())
        canvas.set_reduced_motion("false")
        self.assertFalse(canvas._reduced_motion)
        canvas.set_muted(True)
        self.assertTrue(self.orb.is_muted())
        canvas.is_muted = lambda: "false"
        self.assertFalse(self.orb.is_muted())
        self.orb._refresh_status_text()
        self.assertNotIn("muted", self.orb.toolTip())


if __name__ == "__main__":
    unittest.main()
