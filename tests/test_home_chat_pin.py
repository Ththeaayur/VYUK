"""Option A (2026-12-02) — pin the chat dock, let the centre expand.

Regression tests for the Home empty-space fix the owner chose
from the two screenshots (chat clipped / mic half off-screen in
the first, chat anchored bottom-right and fully inside in the
second):

- the chat panel is a FIXED §5 width (230 at 1280, 345 at 1920),
  not a floor a drag can move — the splitter handle is disabled
  and any move snaps back in _fix_chat_width;
- the centre column is Expanding with the §5 width as its
  MINIMUM, so on a window wider than its tier it absorbs the
  spare width instead of leaving a black void;
- the composer fits at the pinned 345 px chat: the screen
  button hides below 420 px, so the mic can never be pushed
  off the window edge again.

Source tests are Qt-free (AST over gui/window_home_hud.py);
window tests use the real MainWindow offscreen via the chat-ui
WindowBase harness (skipped where Qt is unavailable).
"""

from __future__ import annotations

import ast
import os
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent

try:
    import PySide6  # noqa: F401 — availability probe only
    from tests.test_chat_ui import WindowBase  # noqa: E402
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    WindowBase = object  # type: ignore[assignment]
    _QT = False


def _hud_source():
    return (ROOT / "gui" / "window_home_hud.py").read_text(
        encoding="utf-8")


def _func(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name == name:
            return node
    raise AssertionError(f"function {name!r} not found")


class TestHomeChatPinSource(unittest.TestCase):
    def test_centre_is_expanding_not_fixed(self):
        src = _hud_source()
        tree = ast.parse(src)
        func = _func(tree, "_build_home_columns")
        segment = ast.get_source_segment(src, func)
        self.assertIn("QSizePolicy.Expanding", segment,
                      "centre must expand into spare stage width")
        # The centre's own build must not pin it Fixed — check
        # only the centre block (after the "# Centre" comment),
        # not the rail above it, which stays Fixed.
        centre_block = segment.split("# Centre", 1)[1].split(
            "# Right column.", 1)[0]
        self.assertIn(
            "centre.setSizePolicy(QSizePolicy.Expanding,",
            centre_block)
        self.assertNotIn(
            "centre.setSizePolicy(QSizePolicy.Fixed",
            centre_block, "centre must not be Fixed")

    def test_tier_sets_centre_minimum_and_chat_fixed(self):
        src = _hud_source()
        tree = ast.parse(src)
        func = _func(tree, "_apply_breakpoint_tier")
        segment = ast.get_source_segment(src, func)
        self.assertIn("centre.setMinimumWidth(centre_w)", segment)
        self.assertIn("chat_panel.setFixedWidth(hud_chat_for(width))",
                      segment)
        # 640 tier exception: vertical splitter, chat is a
        # minimum only there, never a fixed 400 px width.
        self.assertIn("if narrow:", segment)

    def test_fix_chat_width_clears_dragged_width(self):
        src = _hud_source()
        tree = ast.parse(src)
        func = _func(tree, "_fix_chat_width")
        segment = ast.get_source_segment(src, func)
        self.assertIn("self._chat_width_user_set = False", segment)
        self.assertIn("self._pin_chat_splitter()", segment)

    def test_splitter_pin_disables_handle_and_snaps_back(self):
        src = _hud_source()
        tree = ast.parse(src)
        func = _func(tree, "_pin_chat_splitter")
        segment = ast.get_source_segment(src, func)
        self.assertIn("handle.setEnabled(False)", segment)
        self.assertIn("splitterMoved.connect", segment)
        self.assertIn("setChildrenCollapsible(False)", segment)
        func = _func(tree, "_on_home_splitter_moved")
        segment = ast.get_source_segment(src, func)
        self.assertIn("_fix_chat_width", segment)
        self.assertIn("_fixing_chat_width", segment)

    def test_screen_button_hides_below_420(self):
        src = _hud_source()
        tree = ast.parse(src)
        func = _func(tree, "_apply_dock_narrow_rule")
        segment = ast.get_source_segment(src, func)
        self.assertIn("screen.setVisible(w >= 420)", segment)
        self.assertNotIn("screen.setVisible(w >= 300)", segment)


@unittest.skipUnless(_QT, "Qt unavailable")
class TestHomeChatPinWindow(WindowBase):
    def _show_home(self, width=1280, height=800):
        try:
            self.window._skip_boot_sequence()
        except Exception:  # noqa: BLE001 — boot may already be skipped
            pass
        self.window.resize(width, height)
        self.window.show()
        self.app.processEvents()
        self.window._fix_chat_width()
        self.app.processEvents()

    def test_chat_pinned_to_230_at_1280(self):
        self._show_home(1280, 800)
        panel = self.window.chat_panel
        self.assertEqual(panel.minimumWidth(), 230)
        self.assertEqual(panel.maximumWidth(), 230)
        self.assertEqual(panel.width(), 230)

    def test_centre_expands_past_its_minimum(self):
        # 1400 px is past the 1280 tier's exact sum
        # (170 + 868 + 230 = 1268 + handle), so the spare width
        # must land in the centre (min 494), not in a void and
        # not in the chat.
        self._show_home(1400, 900)
        centre = self.window._home_centre
        self.assertGreater(centre.width(), 494,
                           "centre did not absorb the spare width")
        self.assertEqual(self.window.chat_panel.width(), 230,
                         "chat must stay pinned while centre grows")
        from PySide6.QtWidgets import QSizePolicy
        self.assertEqual(
            centre.sizePolicy().horizontalPolicy(),
            QSizePolicy.Policy.Expanding)

    def test_composer_and_mic_fully_inside_window(self):
        self._show_home(1280, 800)
        mic = self.window.btn_mic
        top_left = mic.mapTo(self.window, mic.rect().topLeft())
        bottom_right = mic.mapTo(self.window, mic.rect().bottomRight())
        self.assertGreaterEqual(top_left.x(), 0)
        self.assertLessEqual(bottom_right.x(), self.window.width(),
                             "mic is clipped off the window edge")
        # Composer pill is the last item of the chat layout —
        # chips above it, transcript scroll above them.
        layout = self.window.chat_panel.layout()
        last = layout.itemAt(layout.count() - 1)
        self.assertIsNotNone(last)
        self.assertIs(last.widget(),
                      getattr(self.window, "composer_pill", None))

    def test_splitter_handle_is_disabled(self):
        self._show_home(1280, 800)
        split = getattr(self.window, "_home_split", None)
        self.assertIsNotNone(split)
        handle = split.handle(1)
        if handle is not None:
            self.assertFalse(handle.isEnabled(),
                             "chat splitter handle must stay disabled")


if __name__ == "__main__":
    unittest.main()
