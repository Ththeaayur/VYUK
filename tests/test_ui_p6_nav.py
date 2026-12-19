"""UI P6 — Navigation + Settings structure (2026-12-06).

Six primaries (D-NAV: Home, Chat, Activity, Memory, Skills,
Settings); the other nine pages grouped under them or in Ctrl+K,
never unreachable. Settings regrouped from ~40 cards on one scroll
into eight sections behind a left rail, with a dedicated search
results view that never moves a card. The Advanced drawer is gone
— Advanced is the last rail item, a first-class section holding
ONLY the local brain, diagnostics, updates, and BYOK (+ Help /
About, which are support/meta and have no other home).

Named test_ui_p6_nav.py, not test_ui_p6.py — that file is the
older Phase 6 suite (motion / geometry / contrast, 2026-11-27)
and must not be overwritten.

Source tests are Qt-free (AST over the shell + settings files);
window tests use the real MainWindow offscreen via the chat-ui
WindowBase harness. Field proof on real Windows is still owed
(plan §9): 1280/1920/maximised x 100/125/200% x Dark/Light x
fresh/existing — P6 stays UNVERIFIED until then.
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


def _gui_source(name):
    return (ROOT / "gui" / name).read_text(encoding="utf-8")


def _func(tree, name):
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name == name:
            return node
    raise AssertionError(f"function {name!r} not found")


def _assign_value(func_node, name):
    for node in ast.walk(func_node):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    return node.value
                if isinstance(target, ast.Attribute) \
                        and target.attr == name:
                    return node.value
    raise AssertionError(f"assignment {name!r} not found")


PRIMARIES = ["Home", "Chat", "Activity", "Memory", "Skills", "Settings"]

SECTIONS = ["Voice & language", "Privacy & permissions", "Appearance",
            "Notifications", "Connections", "Usage & cost", "Devices",
            "Advanced"]

# The ONLY cards Advanced may hold (plan §8 P6): the local brain,
# BYOK, diagnostics, updates — plus Help / About, which are
# support/meta and have no other home.
ADVANCED_CARDS = {"Local brain", "Your own model keys", "System status",
                  "Doctor", "Report a problem", "Help",
                  "Models & storage", "What's new", "About",
                  "Settings store"}


class TestP6NavSource(unittest.TestCase):
    def test_six_primaries(self):
        src = _gui_source("window_shell_sidebar.py")
        tree = ast.parse(src)
        func = _func(tree, "_build_sidebar")
        defs = ast.literal_eval(_assign_value(func, "_nav_defs"))
        self.assertEqual([label for label, _, _ in defs], PRIMARIES)
        self.assertEqual([page for _, _, page in defs],
                         [0, 0, 1, 2, 3, 4])

    def test_every_stack_page_has_an_owning_primary(self):
        src = _gui_source("window_shell_sidebar.py")
        tree = ast.parse(src)
        mapping = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) \
                            and target.id == "_NAV_PRIMARY_FOR_PAGE":
                        mapping = ast.literal_eval(node.value)
        self.assertIsNotNone(mapping, "_NAV_PRIMARY_FOR_PAGE missing")
        self.assertEqual(mapping,
                         {1: 2, 5: 2, 6: 2, 7: 2, 8: 2, 9: 2, 11: 2,
                          13: 2, 2: 3, 10: 3, 12: 3, 3: 4, 4: 5, 14: 5})
        # Every stack index 1–14 resolves to a primary (stack 0
        # is Home's stack; Chat is the conversation on Home).
        for index in range(1, 15):
            self.assertIn(index, mapping, f"stack {index} has no primary")

    def test_settings_button_is_in_the_footer(self):
        src = _gui_source("window_shell_sidebar.py")
        self.assertIn("footer_layout.addWidget(self.nav_buttons[5])",
                      src)
        self.assertIn("shell_layout.addWidget(footer)", src)

    def test_sidebar_footer_is_outside_the_scroll_area(self):
        # P2 pinned the footer outside the scroll area; P6 keeps
        # it that way — the footer must never scroll out of view.
        src = _gui_source("window_shell_sidebar.py")
        segment = src[src.index("def _build_sidebar"):]
        self.assertLess(segment.index("sidebar_scroll = QScrollArea()"),
                        segment.index("footer = QWidget()"))
        self.assertIn("shell_layout.addWidget(footer)", segment)

    def test_chat_routing_exists(self):
        nav = _gui_source("window_chat_nav.py")
        self.assertIn("def _show_chat_page", nav)
        self.assertIn("def _show_home_page", nav)
        self.assertIn("self._chat_mode", nav)

    def test_palette_has_conversation_rows(self):
        src = _gui_source("window_widgets_palette.py")
        self.assertIn('"CHAT"', src)
        self.assertIn("_chat_conversation_days", src)
        self.assertIn('"chat_day_"', src)


class TestP6SettingsSource(unittest.TestCase):
    def test_eight_sections_in_rail_order(self):
        src = _gui_source("window_settings.py")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, ast.AnnAssign) \
                    and isinstance(node.target, ast.Name):
                targets, value = [node.target], node.value
            else:
                continue
            for target in targets:
                if isinstance(target, ast.Name) \
                        and target.id == "_SETTINGS_SECTIONS":
                    sections = [name for name, _desc in
                                ast.literal_eval(value)]
                    self.assertEqual(sections, SECTIONS)
                    return
        self.fail("_SETTINGS_SECTIONS not found")

    def test_advanced_holds_only_its_cards(self):
        # Every card built into _g_advanced across the settings
        # family must be in the allowed set — nothing else may
        # hide behind Advanced.
        import tests.test_uis4 as _uis4
        found = {title for title, layout, _h in
                 _uis4.settings_card_calls(_uis4.WS)
                 if layout == "_g_advanced"}
        self.assertEqual(found, ADVANCED_CARDS)

    def test_search_never_reparents_a_card(self):
        src = _gui_source("window_settings.py")
        for fn in ("_on_settings_search",
                   "_render_settings_search_results"):
            tree = ast.parse(src)
            segment = ast.get_source_segment(src, _func(tree, fn))
            self.assertNotIn("addWidget(card)", segment)
            self.assertNotIn("insertWidget", segment)
        self.assertNotIn("_settings_card_homes", src)
        self.assertNotIn("def _on_more_toggled", src)
        self.assertNotIn("more_container", src)

    def test_truth_lines_beside_the_key_boxes(self):
        # P5 follow-up: the three key/service truth lines live in
        # the BYOK card beside the key boxes, not in How VYUK
        # thinks; the engine truth line stays in the think card.
        byok = _gui_source("window_settings_advbrain.py")
        segment = byok[byok.index("def _build_byok_card"):]
        for attr in ("api_key_truth_lbl", "groq_key_truth_lbl",
                     "cloud_provider_truth_lbl"):
            self.assertIn(f"self.{attr} = QLabel", segment)
        think = _gui_source("window_settings_think.py")
        for attr in ("api_key_truth_lbl", "groq_key_truth_lbl",
                     "cloud_provider_truth_lbl"):
            self.assertNotIn(f"self.{attr} = QLabel", think)
        self.assertIn("self.brain_truth_lbl = QLabel", think)


@unittest.skipUnless(_QT, "Qt unavailable")
class TestP6NavWindow(WindowBase):
    def _show_home(self):
        try:
            self.window._skip_boot_sequence()
        except Exception:  # noqa: BLE001 — boot may already be skipped
            pass
        self.window.resize(1280, 800)
        self.window.show()
        self.app.processEvents()

    def _palette_commands(self):
        from gui.window_widgets_palette import CommandPalette
        palette = CommandPalette(self.window)
        try:
            return palette._build_commands()
        finally:
            palette.close()

    def test_six_primaries_on_the_live_window(self):
        self._show_home()
        labels = [b.text() for b in self.window.nav_buttons]
        self.assertEqual(labels, PRIMARIES)

    def test_chat_button_opens_the_conversation(self):
        self._show_home()
        self.window.nav_buttons[1].click()
        self.app.processEvents()
        self.assertEqual(self.window.pages.currentIndex(), 0)
        self.assertTrue(getattr(self.window, "_chat_mode", False))
        self.assertTrue(self.window.nav_buttons[1].isChecked())
        self.assertFalse(self.window.nav_buttons[0].isChecked())

    def test_home_button_clears_chat_mode(self):
        self._show_home()
        self.window.nav_buttons[1].click()
        self.app.processEvents()
        self.assertTrue(getattr(self.window, "_chat_mode", False))
        self.window.nav_buttons[0].click()
        self.app.processEvents()
        self.assertEqual(self.window.pages.currentIndex(), 0)
        self.assertFalse(getattr(self.window, "_chat_mode", False))
        self.assertTrue(self.window.nav_buttons[0].isChecked())

    def test_every_page_reachable_in_two_actions(self):
        # ≤2 actions from anywhere: one Ctrl+K row per page (the
        # six primaries are one sidebar tap; the other nine are
        # one palette row). Every stack index must have a row.
        self._show_home()
        commands = self._palette_commands()
        rows = [c for c in commands
                if c["label"].startswith("Go to ")]
        # 18 rows for 15 pages: one per page (Home + Chat share
        # stack 0, so 16 page rows) plus the two S1 aliases
        # ("Go to Assistant" -> stack 0, "Go to Reminders" ->
        # Activity / Scheduled).
        self.assertEqual(len(rows), 18,
                         "not every stack page has a palette row")
        seen = set()
        for command in rows:
            command["action"]()
            self.app.processEvents()
            seen.add(self.window.pages.currentIndex())
        self.assertEqual(seen, set(range(15)),
                         "palette rows do not cover all 15 pages")

    def test_grouped_page_highlights_its_primary(self):
        self._show_home()
        for index, primary in ((5, "Activity"), (6, "Activity"),
                               (7, "Activity"), (8, "Activity"),
                               (9, "Activity"), (10, "Memory"),
                               (11, "Activity"), (12, "Memory"),
                               (13, "Activity"), (14, "Settings")):
            self.window._show_page(index)
            self.app.processEvents()
            checked = [b.text() for b in self.window.nav_buttons
                       if b.isChecked()]
            self.assertEqual(checked, [primary],
                             f"stack {index} highlights {checked}, "
                             f"not {primary}")

    def test_sidebar_footer_never_scrolls_out_of_view(self):
        self._show_home()
        # Short window: the nav scrolls, the footer stays.
        self.window.resize(1280, 500)
        self.app.processEvents()
        from PySide6.QtWidgets import QFrame
        footer = self.window.findChild(QFrame, "privacyCard")
        self.assertIsNotNone(footer)
        scroll = getattr(self.window, "_sidebar_scroll", None)
        self.assertIsNotNone(scroll)
        self.assertFalse(scroll.isAncestorOf(footer),
                         "the footer is inside the nav scroll area")
        self.assertTrue(self.window.nav_buttons[5].isVisible())
        self.assertTrue(self.window.btn_wake.isVisible())


@unittest.skipUnless(_QT, "Qt unavailable")
class TestP6SettingsWindow(WindowBase):
    def _show_settings(self):
        try:
            self.window._skip_boot_sequence()
        except Exception:  # noqa: BLE001 — boot may already be skipped
            pass
        self.window._show_page(4)
        self.app.processEvents()

    def _section_titles(self, name):
        from PySide6.QtWidgets import QLabel
        info = self.window._settings_sections[name]
        return [lbl.text() for lbl in
                info["content"].findChildren(QLabel, "sectionTitle")]

    def test_eight_sections_in_rail_order(self):
        self._show_settings()
        rail = [b.text() for b in
                self.window._settings_rail_buttons.values()]
        self.assertEqual(rail, SECTIONS)
        for name in SECTIONS:
            self.window._settings_rail_buttons[name].click()
            self.app.processEvents()
            self.assertEqual(
                getattr(self.window, "_settings_current_section", None),
                name)
            self.assertIs(
                self.window._settings_stack.currentWidget(),
                self.window._settings_sections[name]["content"])
            self.assertEqual(
                self.window._settings_section_title.text(), name)

    def test_advanced_contents_are_only_its_cards(self):
        self._show_settings()
        self.assertEqual(set(self._section_titles("Advanced")),
                         ADVANCED_CARDS)

    def test_search_never_moves_a_card(self):
        self._show_settings()
        before = {card: card.parentWidget()
                  for card in self.window._settings_card_texts}
        for query in ("battery", "keyboard", "connect", "theme"):
            self.window.settings_search.setText(query)
            self.app.processEvents()
            self.assertEqual(
                {card: card.parentWidget()
                 for card in self.window._settings_card_texts},
                before, f"query {query!r} moved a card")
        self.window.settings_search.setText("")
        self.app.processEvents()

    def test_search_result_row_jumps_to_the_card(self):
        self._show_settings()
        self.window.settings_search.setText("keyboard")
        self.app.processEvents()
        from PySide6.QtWidgets import QPushButton
        rows = self.window._settings_search_rows_layout
        titles = [rows.itemAt(i).widget().text()
                  for i in range(rows.count())
                  if isinstance(rows.itemAt(i).widget(), QPushButton)]
        self.assertEqual(titles[0], "Keyboard shortcuts")
        for i in range(rows.count()):
            widget = rows.itemAt(i).widget()
            if isinstance(widget, QPushButton) \
                    and widget.text() == "Keyboard shortcuts":
                widget.click()
                break
        self.app.processEvents()
        self.assertEqual(
            getattr(self.window, "_settings_current_section", None),
            "Voice & language")
        self.assertEqual(self.window.settings_search.text(), "")

    def test_every_card_is_in_a_section_or_search(self):
        # No page exists that is not in the nav or search: every
        # card title is in exactly one section's map.
        self._show_settings()
        mapped = set(self.window._settings_card_sections)
        all_titles = set()
        for name in SECTIONS:
            all_titles |= set(self._section_titles(name))
        self.assertEqual(mapped, all_titles - {"Device"})
        # 44 cards, 44 unique titles: the Help card and the Help
        # widget's inner card still share a title, but UI P9's
        # Devices move mounts a live DevicesPage in the Devices
        # section, and its ContextDrawer title ("Device",
        # design_system/drawer.py — a sectionTitle by the
        # component's own convention) counts as a 44th title.
        # The drawer is also a 45th map entry (its parentWidget
        # is the card in the map build), and its map entry jumps
        # to the Devices section — coherent, not a leak.
        self.assertEqual(len(all_titles), 44)
        self.assertEqual(len(self.window._settings_card_texts), 44)


if __name__ == "__main__":
    unittest.main()
