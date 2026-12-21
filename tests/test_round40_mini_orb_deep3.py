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
        self.addCleanup(self._close)

    def _close(self):
        self.orb.close()
        self.orb.deleteLater()
        self.app.processEvents()

    def mouse(self, kind, x, y):
        return QMouseEvent(
            kind, QPointF(10, 10), QPointF(x, y),
            Qt.MouseButton.LeftButton, Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier)

    def key(self, kind, key):
        return QKeyEvent(kind, key, Qt.KeyboardModifier.NoModifier)


class StateHonestyTests(OrbCase):
    def test_unknown_state_string_is_unknown_and_dim(self):
        for value in ("BANANA", "LISTENING_NOW", "NOT_DISCONNECTED",
                      "CONNECTED"):
            self.orb.set_state(value)
            self.assertEqual(self.orb._state, "UNKNOWN", value)
            self.assertEqual(self.orb.visualizer.state, "DISCONNECTED")
            self.assertIn("Unknown", self.orb.toolTip())
            self.assertAlmostEqual(self.orb.windowOpacity(), 0.55, places=2)
        self.orb.set_state("listening")
        self.assertEqual(self.orb._state, "LISTENING")
        self.assertEqual(self.orb.windowOpacity(), 1.0)

    def test_watching_and_nudge_label_changes_announced(self):
        with mock.patch.object(self.mo, "announce") as announce:
            self.orb.set_watching(True)
            self.orb.set_watching(True)
            self.orb.set_watching(False)
            self.orb.set_nudge(True, label="Briefing")
            self.orb.set_nudge(True, label="Briefing")
            self.orb.set_nudge(True, label="Reminder")
            texts = [call.args[0] for call in announce.call_args_list]
        self.assertEqual(texts, [
            "VYUK is watching your screen",
            "VYUK stopped watching your screen",
            "VYUK: something waits: Briefing",
            "VYUK: something waits: Reminder",
        ])

    def test_flash_note_announced(self):
        with mock.patch.object(self.mo, "announce") as announce:
            self.orb.flash_status_note("Watching Notes")
        announce.assert_called_once()
        self.assertIn("Watching Notes", announce.call_args.args[0])


class PushToTalkTests(OrbCase):
    def test_repress_without_release_ends_hold_first(self):
        events = []
        self.orb.on_ptt_press = lambda: events.append("press")
        self.orb.on_ptt_release = lambda: events.append("release")
        self.orb.on_click = lambda: events.append("click")
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress, 210, 210))
        self.orb._on_hold_timeout()
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress, 210, 210))
        self.assertEqual(events, ["press", "release"])
        self.orb.mouseReleaseEvent(
            self.mouse(QEvent.Type.MouseButtonRelease, 210, 210))
        self.assertTrue(self.orb._tap_timer.isActive())
        self.orb._tap_timer.stop()
        self.assertEqual(events, ["press", "release"])

    def test_keyboard_tap_and_hold(self):
        events = []
        self.orb.on_ptt_press = lambda: events.append("press")
        self.orb.on_ptt_release = lambda: events.append("release")
        self.orb.on_click = lambda: events.append("click")
        self.assertEqual(
            self.orb.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        self.orb.keyPressEvent(
            self.key(QEvent.Type.KeyPress, Qt.Key.Key_Space))
        self.orb.keyReleaseEvent(
            self.key(QEvent.Type.KeyRelease, Qt.Key.Key_Space))
        self.assertEqual(events, ["click"])
        self.orb.keyPressEvent(
            self.key(QEvent.Type.KeyPress, Qt.Key.Key_Return))
        self.orb._on_hold_timeout()
        self.orb.mouseMoveEvent(
            self.mouse(QEvent.Type.MouseMove, 400, 400))
        self.orb.mouseReleaseEvent(
            self.mouse(QEvent.Type.MouseButtonRelease, 400, 400))
        self.assertEqual(events, ["click", "press"])
        self.orb.keyReleaseEvent(
            self.key(QEvent.Type.KeyRelease, Qt.Key.Key_Return))
        self.assertEqual(events, ["click", "press", "release"])

    def test_keyboard_escape_cancels_hold(self):
        events = []
        self.orb.on_ptt_press = lambda: events.append("press")
        self.orb.on_ptt_release = lambda: events.append("release")
        self.orb.keyPressEvent(
            self.key(QEvent.Type.KeyPress, Qt.Key.Key_Space))
        self.orb._on_hold_timeout()
        self.orb.keyPressEvent(
            self.key(QEvent.Type.KeyPress, Qt.Key.Key_Escape))
        self.assertEqual(events, ["press", "release"])
        self.assertIsNone(self.orb._press_global)


class HudJobTests(OrbCase):
    def test_new_job_after_end_does_not_auto_expand_on_old_clock(self):
        self.orb.set_hud(step="job", progress=0.5)
        self.orb._hud_job_started_at = time.monotonic() - 100
        self.orb.set_hud(progress=None)
        self.orb.collapse_hud()
        self.orb.set_hud(step="new job", progress=0.1)
        self.assertFalse(self.orb.is_hud_expanded())
        self.assertIsNone(self.orb._hud_job_ended_at)

    def test_invalid_progress_shape_does_not_restart_ended_job(self):
        self.orb.set_hud(step="job", progress=0.5)
        self.orb.set_hud(progress=None)
        ended = self.orb._hud_job_ended_at
        self.assertIsNotNone(ended)
        self.orb.set_hud(progress="0.9", timer_frac="bad")
        self.assertIsNone(self.orb.visualizer.hud_progress)
        self.assertIsNone(self.orb.visualizer.hud_timer_frac)
        self.assertEqual(self.orb._hud_job_ended_at, ended)
        self.assertFalse(self.orb.is_hud_expanded())


class GeometryRestoreTests(OrbCase):
    def test_collapse_heals_offscreen_pre_expand_place(self):
        self.orb.set_hud(step="x")
        self.orb.expand_hud()
        self.orb._hud_pre_expand_pos = QPoint(-5000, -5000)
        self.orb.collapse_hud()
        fraction = self.mo.orb_visible_fraction(
            (self.orb.pos().x(), self.orb.pos().y()),
            self.orb._screen_rects())
        self.assertGreaterEqual(fraction, 0.5)

    def test_drag_cancel_heals_and_persists(self):
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress, 210, 210))
        self.orb.mouseMoveEvent(
            self.mouse(QEvent.Type.MouseMove, 100000, 100000))
        self.assertTrue(self.orb._dragging)
        with mock.patch.object(
                self.mo, "qsettings_set_noted") as persist:
            self.orb._cancel_press()
        persist.assert_called_once()
        fraction = self.mo.orb_visible_fraction(
            (self.orb.pos().x(), self.orb.pos().y()),
            self.orb._screen_rects())
        self.assertGreaterEqual(fraction, 0.5)

    def test_restore_position_shapes(self):
        rects = self.orb._screen_rects()
        if not rects:
            self.skipTest("no screen")
        x, y, w, h = rects[0]
        target = (x + 40, y + 40)
        for stored in (target, list(target),
                       {"x": target[0], "y": target[1]},
                       "%d,%d" % target):
            with mock.patch.object(
                    self.mo, "qsettings_get", return_value=stored):
                self.orb._restore_position()
            self.assertEqual(
                (self.orb.pos().x(), self.orb.pos().y()), target,
                repr(stored))
        with mock.patch.object(
                self.mo, "qsettings_get",
                return_value=(10 ** 9, 10 ** 9)):
            self.orb._restore_position()
        fraction = self.mo.orb_visible_fraction(
            (self.orb.pos().x(), self.orb.pos().y()), rects)
        self.assertGreaterEqual(fraction, 0.5)


class PointerMenuTests(OrbCase):
    def test_expired_candidate_row_clears(self):
        self.orb.set_pointer_candidate({"title": "OldApp", "handle": 1})
        self.orb._pointer_candidate_at = time.monotonic() - 31
        menu = self.orb.build_context_menu()
        labels = [action.text() for action in menu.actions()]
        self.assertFalse(any("Look here" in label for label in labels))
        self.assertIsNone(self.orb.pointer_candidate)

    def test_candidate_and_target_rows_both_offered(self):
        self.orb.set_pointer_candidate({"title": "NewApp", "handle": 1})
        self.orb.set_pointer_target({"title": "OldApp", "handle": 2})
        menu = self.orb.build_context_menu()
        labels = [action.text() for action in menu.actions()]
        self.assertTrue(any("Look here: NewApp" in label
                            for label in labels))
        self.assertTrue(any("Stop watching OldApp" in label
                            for label in labels))

    def test_same_window_handle_shapes(self):
        same = self.mo.MiniOrb._same_window
        self.assertFalse(same({"handle": 0, "title": "A"},
                              {"handle": False, "title": "B"}))
        self.assertFalse(same({"handle": "", "title": "A"},
                              {"handle": "", "title": "B"}))
        self.assertFalse(same({"handle": "1", "title": "A"},
                              {"handle": 1, "title": "A"}))
        self.assertTrue(same({"handle": 7, "title": "A"},
                             {"handle": 7, "title": "B"}))


class DropOwnerTests(OrbCase):
    def drop_event(self):
        self._mime = QMimeData()
        self._mime.setUrls([QUrl.fromLocalFile("/tmp/a.txt")])
        return QDropEvent(
            QPointF(10, 10), Qt.DropAction.CopyAction, self._mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)

    def test_drop_without_owner_not_accepted(self):
        self.orb.on_drop_files = None
        event = self.drop_event()
        self.orb.dropEvent(event)
        self.assertFalse(event.isAccepted())

    def test_drop_with_owner_accepted(self):
        seen = []
        self.orb.on_drop_files = seen.append
        event = self.drop_event()
        self.orb.dropEvent(event)
        self.assertTrue(event.isAccepted())
        self.assertEqual(seen, [["/tmp/a.txt"]])


if __name__ == "__main__":
    unittest.main()
