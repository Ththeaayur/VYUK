"""Wide chat (2026-12-02, branch home-chat-wide) — Home
empty-space fix, done properly after Option A was reverted.

Option A failed because the old §5 rows summed exactly to the
window width (255 + 1300 + 345 at 1920), so centre-expanding
could only gain ~0-8 px. Measured from the owner's two
screenshots (both ~1911 px wide): screenshot 1 (current) has a
~300 px chat and its Ask bar clipped at the right edge;
screenshot 2 (wanted) has a ~618 px chat, Briefing ending at
~1290 px, and the Ask bar fully inside. The new §5 rows fund
the wide chat from the stage:

- 1920: sidebar 220, chat 620, rail 280, centre 600, right 180
  (stage 1060; 220 + 1060 + 620 + 12 handle = 1912)
- 1280: sidebar 170, chat 400, rail 200, centre 348, right 150
  (stage 698; 170 + 698 + 400 + 12 = 1280)

The chat is pinned fixed at its §5 width (splitter handle
disabled, drags snap back), the centre is Expanding with the
§5 width as its minimum, and the screen button hides below
420 px so the dock fits at 400 px and shows at 620 px.

Source tests are Qt-free (AST over gui/breakpoints.py and
gui/window_home_hud.py); window tests use the real MainWindow
offscreen via the chat-ui WindowBase harness (skipped where
Qt is unavailable).
"""

from __future__ import annotations

import ast
import importlib.util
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


def _load_breakpoints():
    spec = importlib.util.spec_from_file_location(
        "home_chat_wide_breakpoints", ROOT / "gui" / "breakpoints.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


BP = _load_breakpoints()


def _hud_source():
    return (ROOT / "gui" / "window_home_hud.py").read_text(
        encoding="utf-8")


def _func(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name == name:
            return node
    raise AssertionError(f"function {name!r} not found")


class TestWideChatBreakpoints(unittest.TestCase):
    def test_chat_is_wide_at_1920_and_1280(self):
        self.assertEqual(BP.hud_chat_for(1920), 620)
        self.assertEqual(BP.hud_chat_for(1280), 400)
        # Wider than the old rows (345 / 230) at both tiers.
        self.assertGreater(BP.hud_chat_for(1920), 600)
        self.assertGreater(BP.hud_chat_for(1280), 300)

    def test_columns_and_stage_at_1920(self):
        self.assertEqual(BP.hud_sidebar_for(1920), 220)
        self.assertEqual(BP.hud_columns_for(1920), (280, 600, 180))
        self.assertEqual(BP.hud_stage_min_for(1920), 1060)
        self.assertEqual(
            220 + BP.hud_stage_min_for(1920)
            + BP.hud_chat_for(1920) + 12, 1912)

    def test_columns_and_stage_at_1280(self):
        self.assertEqual(BP.hud_sidebar_for(1280), 170)
        self.assertEqual(BP.hud_columns_for(1280), (200, 348, 150))
        self.assertEqual(BP.hud_stage_min_for(1280), 698)
        self.assertEqual(
            170 + BP.hud_stage_min_for(1280)
            + BP.hud_chat_for(1280) + 12, 1280)

    def test_orb_still_fits_the_narrower_centre(self):
        # Orb 19.5% of width; rings are 1.22x the body.
        for width, centre in ((1920, 600), (1280, 348)):
            orb = BP.hud_orb_diameter_for(width)
            self.assertLessEqual(int(orb * 1.22) + 8, centre,
                                 f"orb rings overflow centre at {width}")

    def test_other_tiers_unchanged(self):
        self.assertEqual(BP.hud_chat_for(1024), 400)
        self.assertEqual(BP.hud_chat_for(900), 400)
        self.assertEqual(BP.hud_chat_for(640), 400)
        self.assertEqual(BP.hud_columns_for(640), (None, 176, 0))


class TestWideChatHudSource(unittest.TestCase):
    def test_centre_is_expanding_not_fixed(self):
        src = _hud_source()
        tree = ast.parse(src)
        func = _func(tree, "_build_home_columns")
        segment = ast.get_source_segment(src, func)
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

    def test_fix_chat_width_clears_dragged_width(self):
        src = _hud_source()
        tree = ast.parse(src)
        func = _func(tree, "_fix_chat_width")
        segment = ast.get_source_segment(src, func)
        self.assertIn("self._chat_width_user_set = False", segment)
        self.assertIn("self._pin_chat_splitter()", segment)

    def test_screen_button_hides_below_420(self):
        src = _hud_source()
        tree = ast.parse(src)
        func = _func(tree, "_apply_dock_narrow_rule")
        segment = ast.get_source_segment(src, func)
        self.assertIn("screen.setVisible(w >= 420)", segment)
        self.assertNotIn("screen.setVisible(w >= 300)", segment)


@unittest.skipUnless(_QT, "Qt unavailable")
class TestWideChatWindow(WindowBase):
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

    def _mic_right_edge(self):
        mic = self.window.btn_mic
        return mic.mapTo(
            self.window, mic.rect().bottomRight()).x()

    def _composer_right_edge(self):
        pill = getattr(self.window, "composer_pill", None)
        self.assertIsNotNone(pill, "composer pill is missing")
        return pill.mapTo(
            self.window, pill.rect().bottomRight()).x()

    def test_chat_pinned_400_at_1280(self):
        self._show_home(1280, 800)
        panel = self.window.chat_panel
        self.assertEqual(panel.minimumWidth(), 400)
        self.assertEqual(panel.maximumWidth(), 400)
        self.assertEqual(panel.width(), 400)
        centre = self.window._home_centre
        self.assertGreaterEqual(centre.width(), 348)

    def test_chat_pinned_620_at_1920(self):
        self._show_home(1920, 1000)
        if self.window.width() < 1920:
            self.skipTest(
                "offscreen screen clamped the window to %d px"
                % self.window.width())
        panel = self.window.chat_panel
        self.assertEqual(panel.width(), 620)
        self.assertEqual(panel.minimumWidth(), 620)
        self.assertEqual(panel.maximumWidth(), 620)
        centre = self.window._home_centre
        self.assertGreaterEqual(centre.width(), 600)
        # Briefing (right column) ends where the chat starts:
        # stage end ~= window - chat - handle.
        right = self.window._home_right_col
        right_end = right.mapTo(
            self.window, right.rect().bottomRight()).x()
        self.assertLessEqual(right_end, 1920 - 620)
        self.assertGreater(right_end, 1100)

    def test_centre_expands_between_tiers(self):
        # 1400 px uses the 1280 tier (chat 400, centre min 348)
        # with ~120 px of slack — the slack must land in the
        # centre, not in a void and not in the chat.
        self._show_home(1400, 900)
        self.assertEqual(self.window.chat_panel.width(), 400)
        self.assertGreater(self.window._home_centre.width(), 348)

    def test_mic_and_composer_fully_inside_at_1920_and_1280(self):
        for width, height in ((1280, 800), (1920, 1000)):
            self._show_home(width, height)
            if self.window.width() < width:
                continue
            self.assertLessEqual(
                self._mic_right_edge(), self.window.width(),
                f"mic clipped off the window edge at {width}")
            self.assertLessEqual(
                self._composer_right_edge(), self.window.width(),
                f"composer clipped off the window edge at {width}")
            # Composer pill is the last item of the chat layout —
            # chips above it, transcript scroll above them.
            layout = self.window.chat_panel.layout()
            last = layout.itemAt(layout.count() - 1)
            self.assertIsNotNone(last)
            self.assertIs(last.widget(),
                          getattr(self.window, "composer_pill", None))

    def test_screen_button_hidden_at_400_shown_at_620(self):
        self._show_home(1280, 800)
        self.assertFalse(self.window.btn_screen.isVisible(),
                         "screen must hide below 420 px")
        self._show_home(1920, 1000)
        if self.window.width() < 1920:
            self.skipTest("offscreen screen clamped the window")
        self.assertTrue(self.window.btn_screen.isVisible(),
                        "screen must show at the 620 px chat")

    def test_greeting_never_midword_clipped_at_1280(self):
        self._show_home(1280, 800)
        greeting = self.window.home_greeting
        text = greeting.text()
        full = getattr(self.window, "_greeting_full", None) or text
        # Either the full headline, or the designed short form —
        # never a mid-word stub like "ask me to adc".
        self.assertIn(text, (full, "Nothing scheduled today."))
        from PySide6.QtGui import QFontMetrics
        metrics = QFontMetrics(greeting.font())
        self.assertLessEqual(
            metrics.horizontalAdvance(text), greeting.width() + 2,
            "greeting text overflows its label")

    def test_splitter_handle_is_disabled(self):
        self._show_home(1280, 800)
        split = getattr(self.window, "_home_split", None)
        self.assertIsNotNone(split)
        handle = split.handle(1)
        if handle is not None:
            self.assertFalse(handle.isEnabled(),
                             "chat splitter handle must stay disabled")

    def test_640_keeps_vertical_splitter_and_unfixed_chat(self):
        self._show_home(640, 500)
        from PySide6.QtCore import Qt
        split = getattr(self.window, "_home_split", None)
        self.assertIsNotNone(split)
        self.assertEqual(split.orientation(), Qt.Vertical)
        # Chat is a minimum only in the vertical tier, never
        # pinned to a fixed 400 px width.
        self.assertGreater(
            self.window.chat_panel.maximumWidth(), 400)


class TestWideChatFrameDelegationSource(unittest.TestCase):
    """The frame's old 300-floor methods must delegate to the HUD
    pin once the HUD has built — an explicit call to them must
    never un-pin the wide chat (owner's Windows screenshot:
    wide-chat tier HAD run, chat ~300)."""

    def test_frame_methods_delegate_to_hud(self):
        src = (ROOT / "gui" / "window_shell_frame.py").read_text(
            encoding="utf-8")
        tree = ast.parse(src)
        for name in ("_apply_breakpoint_tier", "_fix_chat_width"):
            func = _func(tree, name)
            segment = ast.get_source_segment(src, func)
            self.assertIn("_hud_pin_owner", segment,
                          f"frame {name} must delegate to the HUD pin")
        self.assertIn("def _hud_pin_owner", src)


@unittest.skipUnless(_QT, "Qt unavailable")
class TestWideChatSettleWindow(WindowBase):
    """The failing path, reproduced: boot at the default size and
    resize/maximize the way a real user does, with NO test-side
    _fix_chat_width call — only the resize/show deferred paths
    may run. The old TestWideChatWindow._show_home called
    _fix_chat_width() by hand after every resize, which masked
    any bug in the deferred path itself."""

    def _pump(self, n=10, ms=50):
        import time as _time
        for _ in range(n):
            self.app.processEvents()
            _time.sleep(ms / 1000.0)
            self.app.processEvents()

    def _resize_only(self, width, height):
        try:
            self.window._skip_boot_sequence()
        except Exception:  # noqa: BLE001 — boot may already be skipped
            pass
        self.window.resize(width, height)
        self.window.show()
        self._pump()

    def test_maximize_from_default_without_manual_fix(self):
        # Boot lands at the default size; then the user maximizes
        # / resizes. No manual _fix_chat_width anywhere in this
        # test — the pin must land through resizeEvent + showEvent
        # + the settle check alone.
        for width, height, chat in (
                (1920, 1000, 620), (1536, 864, 400), (1896, 960, 620),
                (1280, 800, 400)):
            self._resize_only(width, height)
            panel = self.window.chat_panel
            self.assertEqual(panel.width(), chat,
                             f"chat not pinned at {width}")
            self.assertEqual(panel.minimumWidth(), chat)
            self.assertEqual(panel.maximumWidth(), chat)

    def test_narrow_excursion_repins(self):
        self._resize_only(1920, 1000)
        self.assertEqual(self.window.chat_panel.width(), 620)
        self._resize_only(640, 500)
        # 640 tier: chat is a minimum, not fixed.
        self.assertGreater(self.window.chat_panel.maximumWidth(), 400)
        self._resize_only(1920, 1000)
        panel = self.window.chat_panel
        self.assertEqual(panel.width(), 620)
        self.assertEqual(panel.minimumWidth(), 620)
        self.assertEqual(panel.maximumWidth(), 620)

    def test_frame_methods_cannot_unpin(self):
        from voice_assistant.gui.window_shell_frame import (
            ShellFrameMixin)
        self._resize_only(1920, 1000)
        self.assertEqual(self.window.chat_panel.width(), 620)
        # An explicit call to the frame's old methods must
        # delegate to the HUD pin, not restore the 300 floor.
        ShellFrameMixin._apply_breakpoint_tier(self.window)
        ShellFrameMixin._fix_chat_width(self.window)
        self._pump()
        panel = self.window.chat_panel
        self.assertEqual(panel.width(), 620,
                         "frame _fix_chat_width un-pinned the chat")
        self.assertEqual(panel.minimumWidth(), 620)
        self.assertEqual(panel.maximumWidth(), 620)

    def test_home_chat_diag(self):
        self._resize_only(1920, 1000)
        diag = self.window._home_chat_diag()
        self.assertEqual(diag["window"], 1920)
        self.assertEqual(diag["tier_chat"], 620)
        self.assertEqual(diag["chat"], 620)
        self.assertEqual(diag["chat_min_max"], (620, 620))
        self.assertEqual(diag["fix_owner"], "HomeHudMixin")
        self.assertEqual(diag["tier_owner"], "HomeHudMixin")
        self.assertTrue(diag["split_is_chat_splitter"])


if __name__ == "__main__":
    unittest.main()
