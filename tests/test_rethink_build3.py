"""UI rethink Build 3 (2026-11-16) — Settings + sidebar + status
strip declutter: search first, Top tasks, the explained card's
content in the search empty-state (43 -> 42 cards by the plan's
count; the tree measures 34 -> 33 sectionTitle cards), the
Always-allow entry, and the status strip as one docked dot + word.

Chat pass (2026-11-17): the sidebar is v6.3 again — section
labels back, the Build 3 Skills button gone (Skills is Ctrl+K-only
as in v6.3); the rest of Build 3 stands.

UI Phase 2 (2026-11-25): Skills gains its own sidebar button
again (CAPABILITIES section, stack 3, "shapes" icon) — the
palette-only shape is gone; the rest stands.

Window tests need Qt (the real MainWindow offscreen, via the
chat-ui WindowBase harness); the strip derivation is pure but
lives in a Qt module, so it is gated the same way.
"""

from __future__ import annotations

import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

try:
    import PySide6  # noqa: F401 — availability probe only
    from tests.test_chat_ui import WindowBase  # noqa: E402
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    WindowBase = object  # type: ignore[assignment]
    _QT = False


def _blank_sample():
    return {"cpu": None, "mem": None, "disk": None, "net_bps": None,
            "battery_pct": None, "battery_plugged": None,
            "uptime_s": None, "procs": None}


@unittest.skipUnless(_QT, "Qt unavailable")
class TestStripDerivation(unittest.TestCase):
    """derive_strip_state: the word from real sources only, worst
    first. No counted "N errors" word exists — the tree has no
    app-wide error count to read, so none is invented."""

    def setUp(self):
        from gui.status_strip import derive_strip_state

        self._derive = derive_strip_state

    def test_ready_only_when_idle(self):
        # E-F102 (2026-11-20) supersedes the old pin below: a
        # disconnected session is not "Ready" — the pill read
        # Offline while the strip claimed all good. Offline is
        # amber (a degraded session, not a fault); Local core
        # shows as-is (the on-device brain is live) instead of
        # being swallowed into "Ready". "Ready" is honest only
        # when there is no session word at all.
        self.assertEqual(self._derive(_blank_sample(), "", False),
                         ("ok", "Ready"))
        self.assertEqual(self._derive(_blank_sample(), "Offline", False),
                         ("warning", "Offline"))
        self.assertEqual(self._derive(_blank_sample(), "Local core", False),
                         ("ok", "Local core"))

    def test_session_word_while_active(self):
        for word in ("Listening", "Responding", "Thinking",
                     "Connecting", "Reconnecting", "Setting up"):
            self.assertEqual(self._derive(_blank_sample(), word, False),
                             ("ok", word))

    def test_metric_warnings(self):
        sample = _blank_sample()
        sample["cpu"] = 90.0
        self.assertEqual(self._derive(sample, "", False),
                         ("warning", "CPU high"))
        sample = _blank_sample()
        sample["mem"] = 90.0
        self.assertEqual(self._derive(sample, "", False),
                         ("warning", "Memory high"))
        sample = _blank_sample()
        sample["disk"] = 90.0
        self.assertEqual(self._derive(sample, "", False),
                         ("warning", "Disk almost full"))
        sample = _blank_sample()
        sample["battery_pct"] = 20.0
        sample["battery_plugged"] = False
        self.assertEqual(self._derive(sample, "", False),
                         ("warning", "Battery low"))

    def test_metric_errors(self):
        # E-F104 (2026-11-20): an error must read as an error in
        # words, not just dot colour — "Disk almost full" /
        # "Battery low" are the warning words; the error words are
        # "Disk critically full" / "Battery critically low".
        sample = _blank_sample()
        sample["disk"] = 95.0
        self.assertEqual(self._derive(sample, "", False),
                         ("error", "Disk critically full"))
        sample = _blank_sample()
        sample["battery_pct"] = 10.0
        sample["battery_plugged"] = False
        self.assertEqual(self._derive(sample, "", False),
                         ("error", "Battery critically low"))

    def test_battery_plugged_never_warns(self):
        sample = _blank_sample()
        sample["battery_pct"] = 5.0
        sample["battery_plugged"] = True
        self.assertEqual(self._derive(sample, "", False),
                         ("ok", "Ready"))

    def test_unknown_sensors_never_warn(self):
        # Every sensor unknown: no warning, no error, just "Ready".
        self.assertEqual(self._derive(_blank_sample(), "", False),
                         ("ok", "Ready"))

    def test_mic_off_only_while_live(self):
        for word in ("Listening", "Responding", "Thinking"):
            self.assertEqual(self._derive(_blank_sample(), word, True),
                             ("warning", "Mic off"))
        # Muted at idle (or while connecting) is normal, not an error.
        for word in ("", "Offline", "Local core", "Connecting"):
            self.assertNotEqual(
                self._derive(_blank_sample(), word, True),
                ("warning", "Mic off"))

    def test_session_problem_and_setup_needed(self):
        self.assertEqual(self._derive(_blank_sample(), "Problem", False),
                         ("error", "Problem"))
        self.assertEqual(
            self._derive(_blank_sample(), "Setup needed", False),
            ("warning", "Setup needed"))

    def test_worst_first(self):
        sample = _blank_sample()
        sample["cpu"] = 95.0
        sample["disk"] = 96.0
        # E-F104: the winning metric error now reads
        # "Disk critically full", not the warning word.
        self.assertEqual(self._derive(sample, "", False),
                         ("error", "Disk critically full"))
        sample = _blank_sample()
        sample["cpu"] = 95.0
        self.assertEqual(self._derive(sample, "Listening", True),
                         ("warning", "CPU high"))


class TestStripDefaultOn(unittest.TestCase):
    """The docked strip is ON by default (presence/status_strip
    default True since Build 3) — the checkbox / tray / tool hide
    it; nobody has to opt in to see the window's bottom row."""

    def test_default_is_true(self):
        from core.config_spec import qsettings_get

        self.assertIs(qsettings_get("presence/status_strip"), True)


@unittest.skipUnless(_QT, "Qt unavailable")
class TestBuild3Window(WindowBase):
    def _show_settings(self):
        try:
            self.window._skip_boot_sequence()
        except Exception:  # noqa: BLE001 — boot may already be skipped
            pass
        self.window._show_page(4)
        self.app.processEvents()

    # ------------------------------------------------------------ sidebar
    def test_six_nav_buttons_in_v63_order_with_labels(self):
        # Chat pass (2026-11-17): the sidebar is v6.3 again — seven
        # buttons in v6.3 order, section labels back, the Build 3
        # Skills button gone (Skills is Ctrl+K-only, as in v6.3).
        # INTENTIONAL UPDATE (Stage 0 features batch 1, 2026-11-22):
        # eleven buttons — the four views (Calendar, Inbox,
        # Contacts, Calls) join before Settings under a new
        # VIEWS section label; the v6.3 seven keep their order
        # and Settings stays last. Skills is still Ctrl+K-only.
        # INTENTIONAL UPDATE (UI Phase 2, 2026-11-25): twelve
        # buttons — Skills gains its own button under a new
        # CAPABILITIES section label after Memory.
        # INTENTIONAL UPDATE (UI Phase 5, 2026-11-27): fifteen
        # buttons — Notes, Finance and Devices join as first-class
        # workspaces before Settings under the WORKSPACES section.
        # INTENTIONAL UPDATE (UI P6, 2026-12-06): six primaries —
        # Home, Chat, Activity, Memory, Skills, Settings. No
        # section labels; the other nine pages live grouped under
        # the primaries or in Ctrl+K.
        # Stage 0 features batch 5: the labels are a comfort-width
        # property — offscreen the window opens at 760 (compact),
        # where the sidebar is the 64 px icon rail and the labels
        # hide by design — so establish 1280 first.
        self.window.resize(1280, 800)
        self.app.processEvents()
        self.window._fix_chat_width()
        self.app.processEvents()
        labels = [b.text() for b in self.window.nav_buttons]
        self.assertEqual(labels, ["Home", "Chat", "Activity", "Memory",
                                  "Skills", "Settings"])
        self.assertEqual(self.window.nav_buttons[-1].text(), "Settings")
        from PySide6.QtWidgets import QLabel

        # The buttons live in the sidebar's inner column: its labels
        # are the brand, the wake label and the privacy card title —
        # no section labels anymore.
        inner = self.window.nav_buttons[0].parentWidget()
        seen = {lbl.text() for lbl in inner.findChildren(QLabel)}
        for label in ("CORE", "MISSION", "ARCHIVE", "CAPABILITIES",
                      "SYSTEM", "WORKSPACES"):
            self.assertNotIn(label, seen,
                             f"a pre-P6 section label survives: {label}")
        self.assertIn("Skills", labels)

    def test_nav_accessible_descriptions_v63(self):
        # INTENTIONAL UPDATE (UI Phase 5, 2026-11-27): fifteen
        # buttons — Notes, Finance and Devices join before
        # Settings under the WORKSPACES section.
        # INTENTIONAL UPDATE (UI P6, 2026-12-06): six primaries.
        expected = ["Show the Home page",
                    "Show the Chat page",
                    "Show the Activity page",
                    "Show the Memory page",
                    "Show the Skills page",
                    "Show the Settings page"]
        got = [b.accessibleDescription()
               for b in self.window.nav_buttons]
        self.assertEqual(got, expected)

    def test_skills_reachable_via_palette_and_sidebar(self):
        # UI Phase 2 (2026-11-25): Skills has its own sidebar
        # button AND stays one Ctrl+K palette row away — the
        # palette row label now carries the live capability count.
        # INTENTIONAL UPDATE (UI P6, 2026-12-06): Skills is
        # nav_buttons[4] now (Home / Chat / Activity / Memory /
        # Skills / Settings).
        # Button labels are a comfort-width property: establish
        # 1280 first (offscreen the window opens at 760, where
        # the sidebar is the 64 px icon rail and labels hide).
        self.window.resize(1280, 800)
        self.app.processEvents()
        self.window._fix_chat_width()
        self.app.processEvents()
        labels = [b.text() for b in self.window.nav_buttons]
        self.assertIn("Skills", labels)
        from gui.window_widgets_palette import CommandPalette

        palette = CommandPalette(self.window)
        try:
            commands = palette._build_commands()
            skills = [c for c in commands
                      if c["label"].startswith("Go to Skills")]
            self.assertEqual(len(skills), 1,
                             "the palette lost its Go to Skills row")
            skills[0]["action"]()
            self.app.processEvents()
            self.assertEqual(self.window.pages.currentIndex(), 3)
            # The Skills button highlights on its own page.
            self.assertTrue(self.window.nav_buttons[4].isChecked())
            self.window.nav_buttons[0].click()
            self.app.processEvents()
            self.assertEqual(self.window.pages.currentIndex(), 0)
        finally:
            palette.close()

    def test_wake_toggle_still_at_the_bottom(self):
        # Stage 0 features batch 5: the wake label is a
        # comfort-width property too (hidden on the 64 px rail
        # below 908) — establish 1280 first, as above.
        self.window.resize(1280, 800)
        self.app.processEvents()
        self.window._fix_chat_width()
        self.app.processEvents()
        self.assertIsNotNone(getattr(self.window, "btn_wake", None))
        self.assertEqual(self.window.btn_wake.text(),
                         "Off — click to enable")

    # ----------------------------------------------------------- settings
    def test_search_is_first_with_new_placeholder(self):
        # INTENTIONAL UPDATE (UI P6, 2026-12-06): the search box,
        # summary header and Top tasks stay at the top of the
        # Settings page, always visible — on the page layout,
        # above the rail + scroll body. settings_content is the
        # section on screen now, not the whole page. The rail
        # lives inside the body's horizontal layout, so its
        # order is proven by geometry (y on the page), not by a
        # layout index.
        from PySide6.QtCore import QPoint
        self._show_settings()
        self.assertEqual(self.window.settings_search.placeholderText(),
                         "Type what you want to change")
        page = self.window.pages.widget(4)
        page_layout = page.layout()
        idx_search = page_layout.indexOf(self.window.settings_search)
        header = self.window.settings_summary_label.parentWidget()
        idx_header = page_layout.indexOf(header)
        self.assertLess(idx_search, idx_header,
                        "search must sit above the summary header")
        from PySide6.QtWidgets import QFrame
        rail = page.findChild(QFrame, "settingsRail")
        y_search = self.window.settings_search.mapTo(
            page, QPoint(0, 0)).y()
        y_header = header.mapTo(page, QPoint(0, 0)).y()
        y_rail = rail.mapTo(page, QPoint(0, 0)).y()
        self.assertLess(y_search, y_header,
                        "search must sit above the summary header")
        self.assertLess(y_header, y_rail,
                        "summary header must sit above the rail")

    def test_card_count_36_explained_card_gone(self):
        # INTENTIONAL UPDATE (Stage 0 features batch 1, 2026-11-22):
        # 35, not 33. The count was already 35 before this batch —
        # the pin went stale because no neighbour run between
        # loophole batch 3 and stage0f1 included this suite
        # (proven: 35 on stage0f1_work/prescratch too). The two
        # additions are deliberate: +1 "Backup passphrase"
        # (loophole batch 3, #10 encrypted backup) and +1
        # "Feedback & crash reports" (loophole batch 7, #6).
        # Proven by title-literal count: 33 on
        # backup_release_v630_pre, 34 on backup_loophole_batch5_pre
        # through backup_loophole_batch7_pre, 35 on
        # backup_loophole_batch8_pre and the live tree; the live
        # window's sectionTitle labels list all 35.
        # INTENTIONAL UPDATE (Stage 0 features batch 6, 2026-11-23):
        # 36, not 35. +1 "Quiet hours" (Group C item 14,
        # calendar-aware quiet, on the Voice page after Whisper
        # hours). The live window's sectionTitle labels list
        # all 36.
        # INTENTIONAL UPDATE (UI Phase 5, 2026-11-27):
        # 37, not 36. +1 "Home hub" (D-P5-15, the Home Assistant
        # connection card in Connections). The live window's
        # sectionTitle labels list all 37.
        # INTENTIONAL UPDATE (UI Phase 6, 2026-11-27):
        # 40, not 37. +3 — not new cards, but cards the harness
        # now BUILDS: "Theme packs" and "Settings store"
        # (window_settings_advcards.py, both inside try blocks
        # that import w9_wiring from the facade) and "Your stored
        # facts" (pf_privacy.py). Their construction imports
        # core names (w9_wiring -> core/memory -> MemoryStore)
        # that the OLD harness shim stubbed out (see D-03), so
        # the try blocks silently skipped them and the window
        # showed 37. The D-03 enriched shim copies the real
        # core.memory.memory / core.scheduler names onto the
        # stub, so the imports succeed and the three cards
        # build. Proven: prescratch with the live
        # test_chat_ui.py (enriched shim) also reads 40, while
        # prescratch with its own test_chat_ui.py reads 37 —
        # the product code is identical; the shim is the cause.
        # The live window's sectionTitle labels list all 40.
        # INTENTIONAL UPDATE (UI P6, 2026-12-06):
        # 44, not 40. The 40 pin was already stale at the 6bcae40
        # baseline (probed: 42 cards live — the two extra are
        # pf-widget inner cards whose sectionTitle labels the
        # map counts). +2 P6 cards — "Usage & cost" (the cost
        # summary card) and "Devices" (the link card to the
        # Devices page). settings_content is the section on
        # screen now, so the title census walks every section's
        # content, not the one page content.
        self._show_settings()
        self.assertEqual(len(self.window._settings_card_texts), 44)
        from PySide6.QtWidgets import QLabel

        titles = set()
        for info in self.window._settings_sections.values():
            titles |= {lbl.text() for lbl in
                       info["content"].findChildren(QLabel, "sectionTitle")}
        self.assertNotIn("What each setting does", titles,
                         "the explained card survives Build 3")
        self.assertIn("Remembered approvals", titles)
        self.assertIn("Quiet hours", titles)
        self.assertIn("Home hub", titles)
        self.assertIn("Usage & cost", titles)
        self.assertIn("Devices", titles)

    def test_approvals_card_names_always_allow(self):
        self._show_settings()
        from PySide6.QtWidgets import QLabel

        for card in self.window._settings_card_texts:
            for lbl in card.findChildren(QLabel, "sectionTitle"):
                if lbl.text() == "Remembered approvals":
                    hay = " ".join(
                        w.text() for w in card.findChildren(QLabel))
                    self.assertIn("Always allow", hay)
                    return
        self.fail("Remembered approvals card not found")

    def test_search_no_match_shows_empty_state(self):
        # INTENTIONAL UPDATE (UI P6, 2026-12-06): no group
        # headers exist anymore — the empty state lives in the
        # results view.
        self._show_settings()
        self.window.settings_search.setText("zzzznope")
        self.app.processEvents()
        self.assertTrue(self.window.settings_search_empty.isVisible())
        self.assertIn("No setting matches",
                      self.window.settings_search_empty_line.text())
        self.assertIn("clear the search",
                      self.window.settings_search_empty_next.text())

    def test_search_matching_explanation_shows_row(self):
        self._show_settings()
        self.window.settings_search.setText("suggest things")
        self.app.processEvents()
        self.assertTrue(self.window.settings_search_empty.isVisible())
        rows = self.window.settings_search_empty_rows
        self.assertEqual(rows.count(), 1)
        from PySide6.QtWidgets import QLabel

        row = rows.itemAt(0).widget()
        titles = [lbl.text() for lbl in row.findChildren(QLabel)]
        self.assertIn("A choice about watching what you do", titles)
        self.assertIn("Clear the search to see every setting.",
                      self.window.settings_search_empty_next.text())

    def test_search_match_hides_empty_state(self):
        # INTENTIONAL UPDATE (UI P6, 2026-12-06): a match hides
        # the empty state and lists the card as a result row —
        # the card itself stays in its section, not on screen.
        self._show_settings()
        self.window.settings_search.setText("microphone")
        self.app.processEvents()
        self.assertFalse(self.window.settings_search_empty.isVisible())
        from PySide6.QtWidgets import QPushButton
        rows = self.window._settings_search_rows_layout
        titles = [rows.itemAt(i).widget().text()
                  for i in range(rows.count())
                  if isinstance(rows.itemAt(i).widget(), QPushButton)]
        self.assertIn("Microphone", titles,
                      "Microphone is not a search result on its own "
                      "search")

    def test_search_cleared_restores_page(self):
        # INTENTIONAL UPDATE (UI P6, 2026-12-06): clearing the
        # search hides the empty state and restores the section
        # that was showing.
        self._show_settings()
        self.window.settings_search.setText("zzzznope")
        self.app.processEvents()
        self.assertTrue(self.window.settings_search_empty.isVisible())
        self.window.settings_search.setText("")
        self.app.processEvents()
        self.assertFalse(self.window.settings_search_empty.isVisible())
        self.assertEqual(
            getattr(self.window, "_settings_current_section", None),
            "Voice & language")
        self.assertIs(
            self.window._settings_stack.currentWidget(),
            self.window._settings_sections["Voice & language"]
            ["content"])

    # -------------------------------------------------------------- strip
    def test_vitals_strip_is_docked_not_floating(self):
        strip = getattr(self.window, "vitals_strip", None)
        self.assertIsNotNone(strip, "the docked strip was not built")
        self.assertEqual(strip.height(), 32)
        self.assertIsNot(strip, getattr(self.window, "status_strip", None),
                         "the vitals strip still collides with the "
                         "Home header cluster")
        shell = getattr(self.window, "shell", None)
        if shell is not None:
            self.assertTrue(shell.isAncestorOf(strip),
                            "the strip is not docked inside the shell")

    def test_ensure_strip_returns_vitals_not_header(self):
        strip = self.window._ensure_status_strip()
        self.assertIs(strip, self.window.vitals_strip)

    def test_sink_status_returns_state_word_not_crash(self):
        # The pre-Build 3 shape crashed here: _ensure returned the
        # Home header cluster, which has no latest_text().
        self.window._set_status_strip_visible(True)
        self.app.processEvents()
        result = self.window._apply_status_strip_sink("status")
        self.assertTrue(result["ok"])
        self.assertTrue(result["visible"])
        self.assertEqual(result["text"],
                         self.window.vitals_strip.state_word())
        self.assertTrue(result["text"])
        result = self.window._apply_status_strip_sink("hide")
        self.assertTrue(result["ok"])
        self.assertFalse(result["visible"])
        self.assertEqual(result["text"], "")
        result = self.window._apply_status_strip_sink("show")
        self.assertTrue(result["ok"])
        self.assertTrue(result["visible"])


if __name__ == "__main__":
    unittest.main()
