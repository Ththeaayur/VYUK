"""P2 Shell / Home layout (UI master plan §5, §6, §8) — probe tests.

Source tests are Qt-free; window tests use the real MainWindow
offscreen via the chat-ui WindowBase harness (skipped where Qt
is unavailable). Each test pins one P2 behaviour:

- header shedding becomes a "more" menu (shed controls reappear
  there, never silently disappear; the overflow button itself
  never hides);
- every Home tile does something (Notes -> Notes page, Money ->
  Cost ledger; the Home tile is gone);
- the brand lockup is the orb mark, not a typed "V";
- the docked status strip's popover is themed (no white box)
  and its dot is a painted circle (no "●" glyph);
- the sidebar footer (Settings / wake / privacy) is pinned
  outside the scroll area, so it is reachable at short heights;
- the summon window is styled: orb mark + pill input, grouped
  icon + title + description rows, Esc closes it.

Deliberately NOT pinned here: deleting either status strip.
The two strips have distinct jobs and their agreement is pinned
elsewhere — test_r3ef102 asserts the docked strip's word matches
the HUD pill for every session label, and test_hunt_fix item 11
pins the HUD strip's status_label as the one brain-source line.
A deletion needs the alias web re-pointed and those invariants
rewritten; that is a P6/P9 job, not a P2 change.
"""

from __future__ import annotations

import os
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = Path(__file__).resolve().parent.parent

try:
    import PySide6  # noqa: F401 — availability probe only
    from tests.test_chat_ui import WindowBase  # noqa: E402
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    WindowBase = object  # type: ignore[assignment]
    _QT = False


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


@unittest.skipUnless(_QT, "Qt unavailable")
class _P2WindowBase(WindowBase):
    """WindowBase plus the resize/pump helpers P2 probes need."""

    def _pump(self, n=14, ms=50):
        import time as _time
        for _ in range(n):
            self.app.processEvents()
            _time.sleep(ms / 1000.0)
            self.app.processEvents()

    def _resize_show(self, width, height):
        try:
            self.window._skip_boot_sequence()
        except Exception:  # noqa: BLE001 — boot may already be skipped
            pass
        self.window.resize(width, height)
        self.window.show()
        self._pump()


class TestP2MoreMenuSource(unittest.TestCase):
    """The shed controls reappear in the more menu (§5.1)."""

    def test_more_menu_covers_every_shed_control(self):
        src = _src("gui/window_home_hud.py")
        self.assertIn("def _show_home_more_menu", src)
        for entry in ("Permissions", "Connect", "Mute microphone",
                      "Status: %s", "Export chat", "Conversations",
                      "Share screen", "Voice & language"):
            self.assertIn(entry, src, f"more menu lacks {entry!r}")
        # Only while hidden — a visible control needs no duplicate.
        self.assertIn('if _hidden("home_permissions_pill")', src)
        self.assertIn('if _hidden("btn_connect")', src)
        self.assertIn('if _hidden("home_mute_pill")', src)
        self.assertIn('if _hidden("home_conn_dots")', src)

    def test_overflow_button_never_hides(self):
        src = _src("gui/window_home_hud.py")
        self.assertIn(
            "overflow.clicked.connect(self._show_home_more_menu)", src)
        self.assertNotIn("btn_header_overflow.hide()", src)
        self.assertNotIn("btn_header_overflow.setVisible(False)", src)


class TestP2TilesSource(unittest.TestCase):
    """Every Home tile does something; none is dead (§5.1)."""

    def test_no_dead_tiles_and_home_tile_gone(self):
        src = _src("gui/window_home_hud.py")
        body = src[src.index("def _fill_home_tiles_body"):]
        body = body[:body.index("def ", 10)]
        self.assertNotIn('"page", None', body,
                         "a tile still has no destination")
        self.assertNotIn('("Notes", "note", None)', body)
        self.assertNotIn('("Home"', body,
                         "the Home tile navigates to the page it is on")
        self.assertIn('("Notes", "note", "page", 12)', body)
        self.assertIn('("Money", "currency-dollar", "cost", None)', body)
        self.assertIn("_open_cost_ledger", body)


class TestP2BrandSource(unittest.TestCase):
    """The brand lockup is the orb mark, not a typed "V" (§5.1)."""

    def test_no_typed_v_brand_mark(self):
        for rel in ("gui/window_shell_sidebar.py",
                    "gui/window_shell_frame.py"):
            src = _src(rel)
            self.assertNotIn('QLabel("V")', src, rel)
            self.assertIn("OrbMark(", src, rel)

    def test_orb_mark_paints_from_the_one_triple(self):
        src = _src("gui/orb_mark.py")
        self.assertIn("orb_triple", src)
        self.assertIn("class OrbMark", src)


class TestP2StripSource(unittest.TestCase):
    """Popover themed, dot painted — no white box, no glyph (§5.1)."""

    def test_popover_is_l2_not_near_white(self):
        src = _src("gui/status_strip.py")
        self.assertIn("SURFACE_L2", src)
        self.assertNotIn("background: {TEXT}", src)
        self.assertIn("def set_theme", src)

    def test_dot_is_a_painted_circle(self):
        src = _src("gui/status_strip.py")
        self.assertNotIn('QPushButton("●")', src)
        self.assertIn("border-radius: 6px", src)


class TestP2FooterSource(unittest.TestCase):
    """The sidebar footer lives outside the scroll area (§5.1)."""

    def test_footer_pinned_below_the_scroll_area(self):
        import re
        src = _src("gui/window_shell_sidebar.py")
        self.assertIn("shell_layout.addWidget(footer)", src)
        # INTENTIONAL UPDATE (UI P6, 2026-12-06): Settings is
        # nav_buttons[5] now (six primaries).
        self.assertIn("footer_layout.addWidget(self.nav_buttons[5])",
                      src)
        self.assertIn("footer_layout.addWidget(self.btn_wake)", src)
        self.assertIn("footer_layout.addWidget(privacy)", src)
        # The inner (scroll-area) layout must not hold the wake
        # button any more — the lookbehind excludes the footer
        # layout, whose name ends in "layout".
        self.assertIsNone(
            re.search(r"(?<!footer_)layout\.addWidget\(self\.btn_wake\)",
                      src))


class TestP2SummonSource(unittest.TestCase):
    """The summon window is styled (§5.7)."""

    def test_summon_has_orb_pill_sections_and_esc(self):
        src = _src("gui/summon_window.py")
        self.assertIn("OrbMark(24)", src)
        self.assertIn("summonSearch", src)
        for header in ("RECENT", "TOOLS", "SCREENS"):
            self.assertIn(header, src)
        self.assertIn("Qt.Key.Key_Escape", src)
        self.assertIn("if item is None", src)  # headers cannot dispatch


@unittest.skipUnless(_QT, "Qt unavailable")
class TestP2TilesWindow(_P2WindowBase):
    """The Money tile opens the Cost ledger (§5.1)."""

    def test_money_tile_opens_cost_ledger(self):
        from PySide6.QtWidgets import QPushButton
        calls = []
        self.window._open_cost_ledger = lambda: calls.append(True)
        self._resize_show(1280, 800)
        self.window._show_page(0)
        self._pump(n=6)
        tile = self.window.findChild(QPushButton, "homeTile-money")
        self.assertIsNotNone(tile, "the Money tile was not built")
        tile.click()
        self.assertEqual(calls, [True])

    def test_notes_tile_goes_to_the_notes_page(self):
        from PySide6.QtWidgets import QPushButton
        seen = []
        self._resize_show(1280, 800)
        self.window._show_page(0)
        self._pump(n=6)
        self.window._show_page = lambda p: seen.append(p)
        tile = self.window.findChild(QPushButton, "homeTile-notes")
        self.assertIsNotNone(tile, "the Notes tile was not built")
        tile.click()
        self.assertEqual(seen, [12])


@unittest.skipUnless(_QT, "Qt unavailable")
class TestP2MoreMenuWindow(_P2WindowBase):
    """At narrow widths every shed control is in the menu (§5.1)."""

    def test_shed_controls_reappear_in_more_menu(self):
        from PySide6.QtWidgets import QMenu
        self._resize_show(900, 750)
        self.window._show_page(0)
        self._pump(n=6)
        overflow = getattr(self.window, "btn_header_overflow", None)
        self.assertIsNotNone(overflow)
        self.assertTrue(overflow.isVisible(),
                        "the overflow button itself must never hide")

        def _hidden(name):
            w = getattr(self.window, name, None)
            return w is not None and not w.isVisible()

        captured = []

        class _CapturingMenu(QMenu):
            def exec(self, *args):
                captured.append(self)
                return None

        with mock.patch("voice_assistant.gui.window_home_hud.QMenu",
                        _CapturingMenu):
            self.window._show_home_more_menu()
        self.assertEqual(len(captured), 1)
        texts = [a.text() for a in captured[0].actions()]
        # A hidden control must appear; a visible one must not
        # be duplicated in the menu.
        for name, label in (("home_permissions_pill", "Permissions"),
                            ("btn_connect", "Connect")):
            if _hidden(name):
                self.assertIn(label, texts, f"{name} shed but not in menu")
            else:
                self.assertNotIn(label, texts,
                                 f"{name} visible but duplicated in menu")
        if _hidden("home_mute_pill"):
            self.assertTrue(any("microphone" in t for t in texts),
                            "mute pill shed but not in menu")
        if _hidden("home_conn_dots"):
            self.assertTrue(any(t.startswith("Status:") for t in texts),
                            "connection dot shed but not in menu")
        for always in ("Export chat", "Conversations…",
                       "Share screen", "Voice & language…"):
            self.assertIn(always, texts)


@unittest.skipUnless(_QT, "Qt unavailable")
class TestP2FooterWindow(_P2WindowBase):
    """The footer is reachable at short heights (§5.1)."""

    def test_footer_visible_at_short_height(self):
        self._resize_show(1108, 480)
        wake = getattr(self.window, "btn_wake", None)
        privacy = getattr(self.window, "_sidebar_privacy_card", None)
        self.assertIsNotNone(wake)
        self.assertIsNotNone(privacy)
        self.assertTrue(wake.isVisible(),
                        "wake toggle must stay reachable, not scroll away")
        self.assertTrue(privacy.isVisible(),
                        "privacy card must stay reachable, not scroll away")


@unittest.skipUnless(_QT, "Qt unavailable")
class TestP2BrandWindow(_P2WindowBase):
    """Two orb marks (30 px sidebar, 20 px titlebar) (§5.1)."""

    def test_orb_marks_replace_typed_v(self):
        from PySide6.QtWidgets import QWidget
        from voice_assistant.gui.orb_mark import OrbMark
        self._resize_show(1280, 800)
        marks = self.window.findChildren(QWidget, "brandMark")
        self.assertEqual(len(marks), 2,
                         "sidebar + titlebar marks, nothing else")
        for mark in marks:
            self.assertIsInstance(mark, OrbMark)
        self.assertEqual(sorted(m.width() for m in marks), [20, 30])


@unittest.skipUnless(_QT, "Qt unavailable")
class TestP2StripWindow(_P2WindowBase):
    """Popover themed, dot painted (§5.1/§3.5)."""

    def test_popover_themed_and_dot_painted(self):
        from gui.status_strip import SURFACE_L2, _StripPopover
        self._resize_show(1280, 800)
        strip = getattr(self.window, "vitals_strip", None)
        self.assertIsNotNone(strip, "the docked strip was not built")
        self.assertEqual(strip.dot_button.text(), "",
                         "the dot is painted, not a text glyph")
        self.assertIn("border-radius: 6px",
                      strip.dot_button.styleSheet())
        pop = _StripPopover()
        self.assertIn(SURFACE_L2.lower(), pop.styleSheet().lower())
        self.assertNotIn("#e6fbff", pop.styleSheet().lower(),
                         "the popover must not paint near-white")
        pop.set_theme({"surface_l2": "#0C1E2B"})
        self.assertIn("#0c1e2b", pop.styleSheet().lower())
        strip.set_theme({"text": "#FFFFFF", "surface_l2": "#0C1E2B"})
        self.assertEqual(strip._resolved_theme.get("surface_l2"),
                         "#0C1E2B")


@unittest.skipUnless(_QT, "Qt unavailable")
class TestP2SummonWindow(_P2WindowBase):
    """The summon window: grouped rows, icons, Esc closes (§5.7)."""

    def test_summon_grouped_rows_and_esc(self):
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QWidget
        from gui.summon_window import (SummonItem, SummonModel,
                                       SummonWindow)
        model = SummonModel(
            tools=[SummonItem("tool", "Open calendar", "Calendar",
                              "open-calendar")],
            recents=[SummonItem("recent", "Yesterday's note", "Notes",
                                "open-note")],
            screens=[SummonItem("screen", "Main display", "1920×1080",
                                "screen-0")])
        win = SummonWindow(model, parent=self.window)
        win.show()
        self._pump(n=6)
        texts = [win.list_widget.item(i).text()
                 for i in range(win.list_widget.count())]
        for header in ("RECENT", "TOOLS", "SCREENS"):
            self.assertIn(header, texts)
        tool_rows = []
        for i in range(win.list_widget.count()):
            item = win.list_widget.item(i)
            data = item.data(Qt.ItemDataRole.UserRole)
            if data is not None and data.kind == "tool":
                tool_rows.append(item)
        self.assertEqual(len(tool_rows), 1)
        self.assertFalse(tool_rows[0].icon().isNull(),
                         "a tool row carries its kind icon")
        self.assertEqual(len(win.findChildren(QWidget, "brandMark")), 1)
        self.assertIn("Esc", win.search.placeholderText())
        win.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress,
                                    Qt.Key.Key_Escape,
                                    Qt.KeyboardModifier.NoModifier))
        self.assertFalse(win.isVisible(), "Esc must close the summon")
        win.deleteLater()


if __name__ == "__main__":
    unittest.main()
