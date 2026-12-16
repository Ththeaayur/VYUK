from __future__ import annotations

import os
import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    from PySide6.QtWidgets import QApplication as _QA
    _QT = True
except Exception:  # noqa: BLE001
    _QA = None
    _QT = False

from gui.window_widgets_bubble import ChatBubble  # noqa: E402
from tests.test_chat_ui import WindowBase  # noqa: E402


def _app():
    return _QA.instance() or _QA([])


@unittest.skipUnless(_QT, "Qt unavailable")
class Bug4StreamingWidthTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()

    def test_streaming_bubble_widens_as_words_arrive(self):
        msg = ("I'm afraid I didn't quite catch that. "
               "How may I assist you today?")
        bubble = ChatBubble("VYUK", "", False)
        bubble.start_streaming()
        words = msg.split(" ")
        widths = []
        for i in range(len(words)):
            revealed = " ".join(words[: i + 1])
            bubble.update_stream(revealed, revealed)
            widths.append(bubble.width())
            self.assertEqual(bubble.property("content_w"),
                             bubble.width())
        for earlier, later in zip(widths, widths[1:]):
            self.assertLessEqual(earlier, later)
        self.assertGreater(widths[-1], 150)
        bubble.finish_stream(msg)
        self.assertEqual(widths[-1], bubble.width())

    def test_streaming_bubble_matches_finished_width_mid_stream(self):
        msg = ("I'm afraid I didn't quite catch that. "
               "How may I assist you today?")
        bubble = ChatBubble("VYUK", "", False)
        bubble.start_streaming()
        bubble.update_stream(msg, msg)
        finished = ChatBubble("VYUK", msg, False)
        self.assertEqual(bubble.width(), finished.width())
        self.assertEqual(bubble.property("content_w"),
                         finished.property("content_w"))


@unittest.skipUnless(_QT, "Qt unavailable")
class Bug5SkillsDrawerPillsTests(WindowBase):
    def test_detail_drawer_action_buttons_are_never_squeezed(self):
        self.window._show_page(3)
        drawer = self.window.skills_detail_drawer
        drawer.setVisible(True)
        self.app.processEvents()
        pin = self.window.btn_skills_detail_pin
        ask = self.window.btn_skills_detail_ask
        close = self.window.btn_skills_detail_close
        self.assertEqual(
            [pin.text(), ask.text(), close.text()],
            ["Pin to Home", "Ask with this", "Close"])
        for btn in (pin, ask, close):
            self.assertGreaterEqual(btn.width(), btn.sizeHint().width())
        self.assertEqual(pin.y(), ask.y())
        self.assertGreater(close.y(), pin.y())
        self.assertEqual(drawer.width(), 280)
