"""Run #27 regression: the phantom Dictate / Share-screen buttons
must never cover the Home window.

Root cause (2026-12-08, real PC, run #26): the Home layout dump
showed a ``squareBtn QPushButton`` at (0, 0, 640, 480) — exactly
the dark panel in the screenshot, pencil icon at its centre. That
button is ``_btn_dictate``: parented to the main window, in no
layout, with no fixed size, so it kept Qt's 640x480 default size;
the narrow rule's ``setVisible(True)`` made it paint despite
``WA_DontShowOnScreen``. ``btn_screen`` is the same kind of
phantom (42x42 at (0, 0)) and would show once Dictate was gone.
Fix: park both off-screen and hide them at creation. The narrow
rule still measures Dictate by sizeHint and ``.click()`` still
works for the overflow menu.
"""
import unittest
from pathlib import Path

ASSISTANT = Path(__file__).resolve().parents[1] / "gui" / "window_shell_assistant.py"


def _source():
    return ASSISTANT.read_text(encoding="utf-8")


class TestRun27PhantomPanel(unittest.TestCase):
    def test_dictate_parked_offscreen_and_hidden(self):
        src = _source()
        self.assertIn("self._btn_dictate.move(-1000, -1000)", src)
        self.assertIn("self._btn_dictate.hide()", src)

    def test_screen_parked_offscreen_and_hidden(self):
        src = _source()
        self.assertIn("self.btn_screen.move(-1000, -1000)", src)
        self.assertIn("self.btn_screen.hide()", src)

    def test_parking_after_parenting(self):
        # move/hide must come after setParent(self): the park is
        # relative to the main window, and the attribute alone did
        # not stop the paint.
        src = _source()
        for name in ("_btn_dictate", "btn_screen"):
            parent = src.index(f"self.{name}.setParent(self)")
            move = src.index(f"self.{name}.move(-1000, -1000)")
            hide = src.index(f"self.{name}.hide()")
            self.assertLess(parent, move)
            self.assertLess(move, hide)

    def test_dont_show_on_screen_kept(self):
        # Belt and braces: the attribute stays; the park is what
        # actually stops the paint. Count the setAttribute calls,
        # not the word — the comments mention it too.
        src = _source()
        self.assertEqual(
            src.count("setAttribute(\n            Qt.WidgetAttribute.WA_DontShowOnScreen)"), 2,
            "both phantoms must keep WA_DontShowOnScreen")


if __name__ == "__main__":
    unittest.main()
