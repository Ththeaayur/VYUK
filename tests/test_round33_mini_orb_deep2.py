import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import math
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
    from PySide6.QtGui import QDropEvent, QGuiApplication, QMouseEvent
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

    def mouse(self, kind, x, y, buttons=None):
        if buttons is None:
            buttons = Qt.MouseButton.LeftButton
        return QMouseEvent(
            kind, QPointF(10, 10), QPointF(x, y),
            Qt.MouseButton.LeftButton, buttons,
            Qt.KeyboardModifier.NoModifier)


class StatusCompositionTests(OrbCase):
    def test_refresh_never_wipes_watching_or_nudge(self):
        self.orb.set_state("IDLE")
        for _ in range(2):
            self.orb.set_watching(True)
            self.orb.set_nudge(True, label="Briefing")
        self.assertIn("watching your screen", self.orb.toolTip())
        self.assertIn("something waits: Briefing", self.orb.toolTip())
        self.assertIn("watching your screen",
                      self.orb.accessibleName())
        self.assertIn("something waits: Briefing",
                      self.orb.accessibleName())
        self.orb.set_nudge(False)
        self.assertIn("watching your screen", self.orb.toolTip())
        self.orb.set_state("SPEAKING")
        self.assertIn("watching your screen", self.orb.toolTip())
        self.orb.set_watching(False)
        self.assertEqual(self.orb.toolTip(), "VYUK \u2014 Speaking")

    def test_muted_and_private_named_in_status(self):
        self.orb.set_state("LISTENING")
        self.orb.set_muted(True)
        self.assertIn("muted", self.orb.toolTip())
        self.orb.set_muted(False)
        self.assertNotIn("muted", self.orb.toolTip())
        self.orb.set_private_mode(True)
        self.assertIn("private mode", self.orb.toolTip())


class TruthinessTests(OrbCase):
    def test_only_true_counts(self):
        self.orb.set_state("IDLE")
        self.orb.set_nudge("false")
        self.assertFalse(self.orb.nudge_waiting)
        self.orb.set_watching("false")
        self.assertFalse(self.orb.visualizer.watching)
        self.orb.set_fullscreen_dim("false")
        self.assertEqual(self.orb.windowOpacity(), 1.0)
        self.orb.set_muted("false")
        self.assertFalse(self.orb.is_muted())
        self.orb.set_private_mode("false")
        self.assertFalse(self.orb.visualizer.is_private_mode())
        self.orb.set_reduced_motion("false")
        self.assertFalse(self.orb.visualizer.is_reduced_motion())
        self.orb.set_nudge(1)
        self.assertFalse(self.orb.nudge_waiting)


class StateShapeTests(OrbCase):
    def test_invalid_state_is_unknown_and_dim(self):
        for value in (None, "", "   ", 123, True, ["IDLE"]):
            self.orb.set_state(value)
            self.assertEqual(self.orb._state, "UNKNOWN")
            self.assertEqual(self.orb.visualizer.state, "DISCONNECTED")
            self.assertAlmostEqual(self.orb.windowOpacity(), 0.55, places=2)
            self.assertIn("Unknown", self.orb.toolTip())

    def test_state_normalised_and_exact_disconnected(self):
        self.orb.set_state(" disconnected ")
        self.assertEqual(self.orb._state, "DISCONNECTED")
        self.assertAlmostEqual(self.orb.windowOpacity(), 0.55, places=2)
        self.orb.set_state("NOT_DISCONNECTED")
        self.assertEqual(self.orb._state, "UNKNOWN")
        self.assertAlmostEqual(self.orb.windowOpacity(), 0.55, places=2)
        self.orb.set_state("idle")
        self.assertEqual(self.orb.visualizer.state, "IDLE")


class HudShapeTests(OrbCase):
    def test_invalid_fractions_are_no_ring_not_full(self):
        self.orb.set_hud(progress=0.5)
        self.assertIsNotNone(self.orb._hud_job_started_at)
        for value in (math.nan, math.inf, True, "0.5"):
            self.orb.set_hud(progress=value, timer_frac=value)
            self.assertIsNone(self.orb.visualizer.hud_progress)
            self.assertIsNone(self.orb.visualizer.hud_timer_frac)
            self.assertIsNotNone(self.orb._hud_job_started_at)
            self.assertIsNone(self.orb._hud_job_ended_at)

    def test_omitted_text_kept_explicit_none_clears(self):
        self.orb.set_hud(heard="hello", step="working",
                         timer_label="Tea", timer_frac=0.5)
        self.orb.set_hud(progress=0.5)
        self.assertIn("hello", self.orb._hud_heard_label.text())
        self.assertEqual(self.orb._hud_step_label.text(), "working")
        self.orb.set_hud(heard=None, step=None, progress=None,
                         timer_label=None, timer_frac=None)
        self.assertEqual(self.orb._hud_heard_label.text(), "")
        self.assertEqual(self.orb._hud_step_label.text(), "")
        self.assertEqual(self.orb._hud_timer_label.text(), "")
        self.assertFalse(self.orb.has_hud_content())

    def test_labels_are_plain_text(self):
        self.orb.set_hud(heard="<b>bold</b>", step="<i>step</i>",
                         timer_label="<u>tea</u>")
        for label in (self.orb._hud_heard_label,
                      self.orb._hud_step_label,
                      self.orb._hud_timer_label):
            self.assertEqual(label.textFormat(),
                             Qt.TextFormat.PlainText)

    def test_fired_without_label_does_not_expand_empty_panel(self):
        self.orb.set_hud_timer_fired("")
        self.assertFalse(self.orb.is_hud_expanded())
        self.assertTrue(self.orb.visualizer.hud_timer_fired)
        self.orb.set_hud_timer_fired("Tea")
        self.assertTrue(self.orb.is_hud_expanded())
        self.assertIn("Tea", self.orb._hud_timer_label.text())

    def test_identical_feed_does_not_restart_collapse_clock(self):
        self.orb.set_hud(heard="hello")
        self.orb.expand_hud()
        with mock.patch.object(
                self.orb._hud_collapse_timer, "start",
                wraps=self.orb._hud_collapse_timer.start) as start:
            self.orb.set_hud(heard="hello")
            start.assert_not_called()
            self.orb.set_hud(heard="changed")
            start.assert_called_once_with(8000)

    def test_clearing_all_content_collapses_panel(self):
        self.orb.set_hud(heard="hello")
        self.orb.expand_hud()
        self.orb.set_hud(heard=None, step=None, progress=None,
                         timer_label=None, timer_frac=None)
        self.assertFalse(self.orb.is_hud_expanded())


class FlashNoteTests(OrbCase):
    def test_bad_ms_still_schedules_restore(self):
        captured = {}

        class FakeTimer:
            @staticmethod
            def singleShot(delay, callback):
                captured["delay"] = delay
                captured["callback"] = callback

        with mock.patch.object(self.mo, "QTimer", FakeTimer):
            self.orb.flash_status_note("first", ms="abc")
        self.assertEqual(captured["delay"], 2500)
        self.assertIn("first", self.orb.toolTip())
        captured["callback"]()
        self.assertNotIn("first", self.orb.toolTip())

    def test_newer_flash_survives_older_restore(self):
        captured = []

        class FakeTimer:
            @staticmethod
            def singleShot(delay, callback):
                captured.append(callback)

        self.orb.set_state("IDLE")
        with mock.patch.object(self.mo, "QTimer", FakeTimer):
            self.orb.flash_status_note("first", ms=500)
            self.orb.flash_status_note("<b>second</b>\nline", ms=30000)
        captured[0]()
        self.assertIn("&lt;b&gt;second&lt;/b&gt; line",
                      self.orb.toolTip())
        captured[1]()
        self.assertEqual(self.orb.toolTip(), "VYUK \u2014 Idle")


class PointerMenuTests(OrbCase):
    def test_invalid_pointer_shapes_refused_not_raised(self):
        self.orb.set_pointer_target({"title": "Editor"})
        self.orb.set_pointer_target("Editor")
        self.assertIsNone(self.orb.pointer_target)
        self.orb.set_pointer_candidate({"title": "Browser"})
        self.orb.set_pointer_candidate(123)
        self.assertIsNone(self.orb.pointer_candidate)
        self.orb.window_at_fn = lambda x, y: "Browser"
        self.assertIsNone(self.orb._window_under_centre())
        self.assertFalse(self.orb._same_window("a", {}))

    def test_menu_chain_truthiness_and_title_escaping(self):
        self.orb.chain_running_fn = lambda: "false"
        self.orb.set_pointer_candidate(
            {"title": "Save & Close\nnow"})
        menu = self.orb.build_context_menu()
        texts = [a.text() for a in menu.actions()]
        self.assertNotIn("Stop", texts)
        self.assertIn("Look here: Save && Close now", texts)

    def test_menu_row_enabled_only_true_and_callback_guarded(self):
        self.orb._menu_model = lambda: {
            "foreground": {},
            "rows": [{"id": "talk", "label": "Talk",
                      "enabled": "false"}]}
        menu = self.orb.build_context_menu()
        self.assertFalse(menu.actions()[0].isEnabled())
        self.orb._menu_model = lambda: None
        self.orb.set_pointer_candidate({"title": "Browser"})

        def boom():
            raise RuntimeError("nope")

        self.orb.on_pointer_confirm = boom
        menu = self.orb.build_context_menu()
        look = [a for a in menu.actions()
                if a.text().startswith("Look here")][0]
        look.trigger()


class GestureTests(OrbCase):
    def _wire(self):
        self.events = []
        for name in ("on_click", "on_double_click",
                     "on_ptt_press", "on_ptt_release"):
            setattr(self.orb, name,
                    (lambda n: lambda: self.events.append(n))(name))

    def test_double_click_press_never_drags(self):
        self._wire()
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress, 210, 210))
        self.orb.mouseReleaseEvent(self.mouse(
            QEvent.Type.MouseButtonRelease, 210, 210,
            buttons=Qt.MouseButton.NoButton))
        self.orb.mouseDoubleClickEvent(
            self.mouse(QEvent.Type.MouseButtonDblClick, 210, 210))
        self.orb.mouseMoveEvent(
            self.mouse(QEvent.Type.MouseMove, 320, 320))
        self.orb.mouseReleaseEvent(self.mouse(
            QEvent.Type.MouseButtonRelease, 320, 320,
            buttons=Qt.MouseButton.NoButton))
        self.assertEqual(self.orb.pos(), QPoint(200, 200))
        self.assertEqual(self.events, ["on_double_click"])

    def test_second_press_drag_never_moves_orb(self):
        self._wire()
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress, 210, 210))
        self.orb.mouseReleaseEvent(self.mouse(
            QEvent.Type.MouseButtonRelease, 210, 210,
            buttons=Qt.MouseButton.NoButton))
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress, 210, 210))
        self.orb.mouseMoveEvent(
            self.mouse(QEvent.Type.MouseMove, 320, 320))
        self.orb.mouseReleaseEvent(self.mouse(
            QEvent.Type.MouseButtonRelease, 320, 320,
            buttons=Qt.MouseButton.NoButton))
        self.assertEqual(self.orb.pos(), QPoint(200, 200))
        self.assertEqual(self.events, ["on_double_click"])

    def test_hold_never_moves_and_release_ends_turn(self):
        self._wire()
        self.orb.mousePressEvent(
            self.mouse(QEvent.Type.MouseButtonPress, 210, 210))
        self.orb._on_hold_timeout()
        self.orb.mouseMoveEvent(
            self.mouse(QEvent.Type.MouseMove, 500, 500))
        self.assertEqual(self.orb.pos(), QPoint(200, 200))
        self.orb.mouseReleaseEvent(self.mouse(
            QEvent.Type.MouseButtonRelease, 500, 500,
            buttons=Qt.MouseButton.NoButton))
        self.assertEqual(self.events,
                         ["on_ptt_press", "on_ptt_release"])


class PositionTests(OrbCase):
    def test_clamp_and_visible_shapes_never_raise(self):
        rects = [(0, 0, 800, 600)]
        self.assertEqual(
            self.mo.clamp_orb_pos((math.nan, 0), rects), (0, 0))
        self.assertEqual(
            self.mo.clamp_orb_pos((10, 10), [(0, 0, -5, -5)]),
            (10, 10))
        self.assertEqual(
            self.mo.orb_visible_fraction((0, 0), rects, size=0), 0.0)
        overlap = [(0, 0, 800, 800), (0, 0, 800, 800)]
        self.assertAlmostEqual(
            self.mo.orb_visible_fraction((-60, 0), overlap),
            32 / 92, places=3)

    def test_restore_accepts_tuple_list_and_pointf(self):
        for value in ((100, 100), [100, 100], QPointF(100, 100)):
            with mock.patch.object(
                    self.mo, "qsettings_get", lambda k, v=value: v):
                orb = self.mo.MiniOrb()
                try:
                    self.assertEqual(orb.pos(), QPoint(100, 100))
                finally:
                    orb.close()
                    orb.deleteLater()
            self.app.processEvents()

    def test_expand_fits_screen_and_collapse_restores_place(self):
        avail = QGuiApplication.primaryScreen().availableGeometry()
        start = QPoint(avail.right() - 92 - 24, avail.y() + 100)
        self.orb.move(start)
        self.orb.set_hud(heard="hello")
        self.orb.expand_hud()
        self.assertLessEqual(self.orb.pos().x() + self.orb.width(),
                             avail.x() + avail.width())
        self.orb.collapse_hud()
        self.assertEqual(self.orb.pos(), start)

    def test_heal_fits_expanded_panel(self):
        avail = QGuiApplication.primaryScreen().availableGeometry()
        self.orb.set_hud(heard="hello")
        self.orb.expand_hud()
        self.orb.move(avail.right() - 50, avail.y() + 100)
        self.orb._heal_position()
        self.assertLessEqual(self.orb.pos().x() + self.orb.width(),
                             avail.x() + avail.width())

    def test_always_on_top_tool_flags(self):
        flags = self.orb.windowFlags()
        self.assertTrue(flags & Qt.WindowType.WindowStaysOnTopHint)
        self.assertTrue(flags & Qt.WindowType.Tool)
        self.assertTrue(flags & Qt.WindowType.FramelessWindowHint)


class DropTests(OrbCase):
    def test_drop_dedupes_and_caps_with_named_flash(self):
        got = []
        self.orb.on_drop_files = lambda paths: got.append(list(paths))
        mime = QMimeData()
        mime.setUrls(
            [QUrl.fromLocalFile("/tmp/a.txt")] * 3
            + [QUrl.fromLocalFile("/tmp/f%d" % i) for i in range(60)]
            + [QUrl("https://example.com/x")])
        event = QDropEvent(
            QPointF(10, 10), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        self.orb.dropEvent(event)
        self.assertEqual(len(got[0]), 50)
        self.assertEqual(got[0].count("/tmp/a.txt"), 1)
        self.assertIn("first 50 of 61", self.orb.toolTip())


class CanvasShapeTests(OrbCase):
    def test_degrade_and_energy_shapes(self):
        canvas = self.orb.visualizer
        canvas.set_degrade_level(2)
        self.assertEqual(canvas._watchdog.level, 2)
        for value in (math.inf, math.nan, True, 2.5, "1"):
            canvas.set_degrade_level(value)
            self.assertEqual(canvas._watchdog.level, 2)
        canvas._target_energy = math.nan
        self.assertEqual(canvas.target_energy, 0.0)
        canvas._energy = math.inf
        self.assertEqual(canvas.current_energy, 0.0)
        canvas._breathe = math.nan
        self.assertEqual(canvas.breathe_phase, 0.0)

    def test_audio_invalid_level_keeps_target(self):
        self.orb.set_audio(0.7)
        self.assertAlmostEqual(
            self.orb.visualizer.target_energy, 0.7)
        for value in (math.nan, math.inf, "loud", True, None):
            self.orb.set_audio(value)
            self.assertAlmostEqual(
                self.orb.visualizer.target_energy, 0.7)
        self.orb.set_audio(0.2, bands=["x"] * 16)
        self.assertAlmostEqual(
            self.orb.visualizer.target_energy, 0.2)


if __name__ == "__main__":
    unittest.main()
