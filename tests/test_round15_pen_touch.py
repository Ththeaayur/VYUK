import os
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
TREE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TREE))
_ADDED_VA_MODULES = []


def setUpModule():
    import types

    for key, path in (("voice_assistant", TREE),
                      ("voice_assistant.core", TREE / "core"),
                      ("voice_assistant.gui", TREE / "gui")):
        if key not in sys.modules:
            module = types.ModuleType(key)
            module.__path__ = [str(path)]
            sys.modules[key] = module
            _ADDED_VA_MODULES.append(key)


def tearDownModule():
    for key in _ADDED_VA_MODULES:
        sys.modules.pop(key, None)
    _ADDED_VA_MODULES.clear()


def _drive_touch(body, cursor=(100, 200), size=(1920, 1080)):
    from core import companion as comp
    from core.desktop import cursor_input as ci

    calls = []

    def fake_funnel(name, args):
        calls.append((name, dict(args)))
        return {"result": "ok"}, 200

    handler = comp._CompanionHandler.__new__(comp._CompanionHandler)
    session = type("S", (), {"frame_size": size,
                             "frame_rect": (0, 0, size[0], size[1])})()
    handler.server = type("Srv", (), {"session": session})()
    handler._require_session = lambda: object()
    handler._read_json = lambda: body
    sent = {}
    handler._send_json = lambda payload, status=200, headers=None: sent.update(
        payload=payload, status=status)
    with mock.patch.object(comp, "_funnel_call", fake_funnel), \
            mock.patch.object(ci, "_read_cursor_position",
                              lambda: cursor):
        handler._post_touch()
    return sent, calls


class CompanionTouchServerTests(unittest.TestCase):
    def test_tap_clicks_at_cursor_not_screen_centre(self):
        sent, calls = _drive_touch({"action": "click"})
        self.assertEqual(sent["status"], 200)
        self.assertEqual(calls, [("mouse_control",
                                  {"action": "click", "x": 100, "y": 200})])

    def test_right_and_double_click_at_cursor(self):
        for action in ("right_click", "double_click"):
            with self.subTest(action=action):
                _sent, calls = _drive_touch({"action": action})
                self.assertEqual(calls[0][1],
                                 {"action": action, "x": 100, "y": 200})

    def test_move_without_target_refused(self):
        for action in ("move", "drag"):
            with self.subTest(action=action):
                sent, calls = _drive_touch({"action": action})
                self.assertEqual(sent["status"], 400)
                self.assertEqual(calls, [])

    def test_relative_click_keeps_its_action(self):
        _sent, calls = _drive_touch(
            {"action": "click", "dx": 10, "dy": 5})
        self.assertEqual(calls, [("mouse_control",
                                  {"action": "click", "x": 110, "y": 205})])

    def test_relative_move_not_clamped_to_primary_screen(self):
        _sent, calls = _drive_touch(
            {"action": "move", "dx": 50, "dy": 0}, cursor=(2500, 300))
        self.assertEqual(calls[0][1]["x"], 2550)

    def test_drag_routes_to_cursor_drag(self):
        _sent, calls = _drive_touch({"action": "drag", "dx": 50, "dy": -20})
        self.assertEqual(calls, [("cursor_control",
                                  {"action": "drag", "x": 150, "y": 180,
                                   "coords": "pixels"})])

    def test_scroll_direction_and_zero(self):
        _sent, calls = _drive_touch({"action": "scroll", "amount": -5})
        self.assertEqual(calls[0][1]["amount"], -5)
        for amount in (0, "x", True, float("nan")):
            with self.subTest(amount=amount):
                sent, calls = _drive_touch(
                    {"action": "scroll", "amount": amount})
                self.assertEqual(sent["status"], 400)
                self.assertEqual(calls, [])

    def test_scroll_at_fraction_point(self):
        _sent, calls = _drive_touch(
            {"action": "scroll", "amount": 2, "fx": 0.5, "fy": 0.5})
        self.assertEqual(calls[0][1],
                         {"action": "scroll", "amount": 2,
                          "x": 960, "y": 540})

    def test_ambiguous_and_partial_targets_refused(self):
        bodies = [
            {"action": "click", "fx": 0.25},
            {"action": "click", "fy": 0.25},
            {"action": "click", "fx": 2.0, "fy": 0.5},
            {"action": "click", "fx": -0.1, "fy": 0.5},
            {"action": "click", "fx": 0.5, "fy": 0.5, "dx": 1},
            {"action": "scroll", "amount": 1, "dx": 5},
            {"action": "move", "dx": "x"},
            {"action": "pinch"},
        ]
        for body in bodies:
            with self.subTest(body=body):
                sent, calls = _drive_touch(body)
                self.assertEqual(sent["status"], 400)
                self.assertEqual(calls, [])

    def test_cursor_unreadable_is_honest_503(self):
        sent, calls = _drive_touch({"action": "click"}, cursor=None)
        self.assertEqual(sent["status"], 503)
        self.assertEqual(calls, [])


class CompanionTouchClientTests(unittest.TestCase):
    def _client(self):
        from core.companion_client import CompanionClient

        client = CompanionClient.__new__(CompanionClient)
        self.sent = []
        client._call = lambda method, path, body: (
            self.sent.append(body) or (True, {"result": "ok"}))
        return client

    def test_bad_numbers_refuse_without_raising(self):
        client = self._client()
        for kwargs in ({"fx": "x"}, {"dx": float("nan")},
                       {"amount": True}, {"fy": float("inf")},
                       {"fx": 0.5}, {"fx": 1.5, "fy": 0.5}):
            with self.subTest(kwargs=kwargs):
                ok, reason = client.touch("click", **kwargs)
                self.assertFalse(ok)
                self.assertTrue(reason)
        self.assertEqual(self.sent, [])

    def test_drag_and_plain_click_send(self):
        client = self._client()
        ok, _ = client.touch("drag", dx=40, dy=10)
        self.assertTrue(ok)
        ok, _ = client.touch("click")
        self.assertTrue(ok)
        self.assertEqual(self.sent, [{"action": "drag", "dx": 40, "dy": 10},
                                     {"action": "click"}])

    def test_unknown_action_refused_locally(self):
        client = self._client()
        ok, reason = client.touch("pinch")
        self.assertFalse(ok)
        self.assertIn("pinch", reason)
        self.assertEqual(self.sent, [])


class PhonePageGestureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from core.companion import _PHONE_HTML

        cls.html = _PHONE_HTML

    def test_pad_gesture_shapes_present(self):
        for needle in ("touchcancel", "twoFinger", "holding",
                       "padAction('drag'", "padAction('right_click')",
                       "padAction('scroll'", "contextmenu",
                       "Math.hypot(t.clientX-startX", "scrolled=moved",
                       "cancelled=true"):
            self.assertIn(needle, self.html)

    def test_zoom_not_disabled_and_targets_44px(self):
        self.assertNotIn("user-scalable=no", self.html)
        self.assertNotIn("maximum-scale", self.html)
        self.assertIn("min-height:44px", self.html)
        self.assertIn("-webkit-touch-callout:none", self.html)

    def test_screen_long_press_and_drag_suppress_click(self):
        for needle in ("imgRight", "imgDragged",
                       "action:'right_click',fx:at.fx,fy:at.fy"):
            self.assertIn(needle, self.html)


class GuiTouchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            raise unittest.SkipTest("PySide6 unavailable")
        cls.app = QApplication.instance() or QApplication([])

    def test_touch_scrolling_enabled_once_per_area(self):
        from PySide6.QtWidgets import QListWidget, QScrollArea, QWidget
        from gui.touch_scroll import enable_touch_scrolling

        root = QWidget()
        area = QScrollArea(root)
        listing = QListWidget(root)
        self.assertEqual(enable_touch_scrolling(root), 2)
        self.assertTrue(area.viewport().property("vyuk_touch_scroll"))
        self.assertTrue(listing.viewport().property("vyuk_touch_scroll"))
        self.assertEqual(enable_touch_scrolling(root), 0)

    def test_help_button_target_at_least_24px(self):
        from gui.style_sheet import PREMIUM_STYLE

        self.assertIn("min-width: 24px", PREMIUM_STYLE)
        self.assertIn("min-height: 24px", PREMIUM_STYLE)

    def _orb(self):
        from gui.mini_orb import MiniOrb

        orb = MiniOrb()
        orb.show()
        self.app.processEvents()
        self.addCleanup(orb.close)
        return orb

    def _press(self, orb):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtGui import QMouseEvent

        event = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress, QPoint(46, 46),
            orb.mapToGlobal(QPoint(46, 46)), Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        orb.mousePressEvent(event)

    def test_orb_hide_ends_push_to_talk(self):
        orb = self._orb()
        released = []
        orb.on_ptt_release = lambda: released.append(True)
        self._press(orb)
        orb._on_hold_timeout()
        self.assertTrue(orb._holding)
        orb.hide()
        self.assertEqual(released, [True])
        self.assertIsNone(orb._press_global)

    def test_orb_move_without_buttons_cancels_press(self):
        from PySide6.QtCore import QPoint, Qt
        from PySide6.QtGui import QMouseEvent

        orb = self._orb()
        released = []
        orb.on_ptt_release = lambda: released.append(True)
        self._press(orb)
        orb._on_hold_timeout()
        event = QMouseEvent(
            QMouseEvent.Type.MouseMove, QPoint(50, 46),
            orb.mapToGlobal(QPoint(50, 46)), Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier)
        orb.mouseMoveEvent(event)
        self.assertEqual(released, [True])
        self.assertIsNone(orb._press_global)
        self.assertFalse(orb._hold_timer.isActive())

    def test_canvas_move_without_buttons_clears_press(self):
        from PySide6.QtCore import QPointF, Qt
        from PySide6.QtGui import QMouseEvent
        from gui.memory_web_canvas2d import MemoryWeb2DCanvas

        canvas = MemoryWeb2DCanvas()
        self.addCleanup(canvas.close)
        canvas._press_pos = QPointF(10, 10)
        canvas._press_node = "node"
        canvas._drag_node = "node"
        canvas._panning = True
        event = QMouseEvent(
            QMouseEvent.Type.MouseMove, QPointF(12, 10),
            Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier)
        canvas.mouseMoveEvent(event)
        self.assertIsNone(canvas._press_pos)
        self.assertIsNone(canvas._drag_node)
        self.assertFalse(canvas._panning)


if __name__ == "__main__":
    unittest.main()
