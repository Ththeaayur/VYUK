"""Phase 18 §6a — the first-run 4-step onboarding cut (D-FIRST-2).

The first run is welcome → sign-in → mic test → done. Everything
else (the 20-page flow's choice, profile, theme, language, name,
Google services, permissions asks, self-test, first try) is
deferred to Settings or a just-in-time ask. The brain-choice
dialog (choice_only=True) is untouched by the cut.
"""

from __future__ import annotations

import os
import sys
import types as _types_mod
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

try:
    from PySide6.QtWidgets import QApplication as _QA
    from PySide6.QtWidgets import QLabel as _QLabel
    _QT = True
except Exception:  # noqa: BLE001 — headless / no Qt
    _QA = None
    _QLabel = None
    _QT = False

# The `voice_assistant` package is synthesised, not on disk (the
# test_ui_p2 shape): gui/* imports voice_assistant.core.*
# (pre-split paths); the tree layout is top-level core/ + gui/, so
# the alias maps voice_assistant -> tree root. Set up once at
# import, only when no alias exists yet — a co-run suite may
# already have one, and tearing the alias down between suites
# breaks the cached gui.* modules that still reference it.
if _QT and "voice_assistant" not in sys.modules:
    _pkg = _types_mod.ModuleType("voice_assistant")
    _pkg.__path__ = [ROOT]
    _core = _types_mod.ModuleType("voice_assistant.core")
    _core.__path__ = [os.path.join(ROOT, "core")]
    sys.modules["voice_assistant"] = _pkg
    sys.modules["voice_assistant.core"] = _core

if _QT:
    try:
        from gui.onboarding import OnboardingDialog
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        _QT = False
        OnboardingDialog = None
else:
    OnboardingDialog = None


@unittest.skipUnless(_QT, "Qt unavailable")
class FirstRunCutTests(unittest.TestCase):
    """The cut itself: exactly four pages, in the plan's order."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def _dialog(self, **kwargs):
        dlg = OnboardingDialog(**kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_first_run_applicable_pages_are_exactly_the_four(self):
        dlg = self._dialog()
        self.assertEqual(
            dlg._applicable_pages(),
            [dlg._hello_page, dlg._signin_page,
             dlg._mic_page, dlg._done_page])

    def test_first_run_navigation_order_is_hello_signin_mic_done(self):
        dlg = self._dialog()
        self.assertEqual(
            list(dlg._page_order),
            [dlg._hello_page, dlg._signin_page,
             dlg._mic_page, dlg._done_page])

    def test_first_run_opens_on_hello(self):
        dlg = self._dialog()
        self.assertIs(dlg.pages.currentWidget(), dlg._hello_page)

    def test_first_run_default_brain_is_both(self):
        # The cut has no choice page: "both" is the default, so
        # the sign-in page applies and a skipped sign-in falls
        # back to local, never to a dead end.
        dlg = self._dialog()
        self.assertEqual(dlg.brain_choice, "both")
        self.assertTrue(dlg._page_applies(dlg._signin_page))

    def test_first_run_next_walks_the_four_pages(self):
        # The sign-in page's way on without signing in is its
        # own button, not a double-press on Continue — so the
        # walk is three clicks: hello -> sign-in -> (skip) ->
        # mic -> done. An unsigned Continue stays on the sign-in
        # page (see test_signin_page_skippable_by_its_button).
        dlg = self._dialog()
        seen = [dlg.pages.currentWidget()]
        dlg.btn_next.click()
        seen.append(dlg.pages.currentWidget())
        dlg.ob_btn_signin_skip.click()
        seen.append(dlg.pages.currentWidget())
        dlg.btn_next.click()
        seen.append(dlg.pages.currentWidget())
        self.assertEqual(
            seen,
            [dlg._hello_page, dlg._signin_page,
             dlg._mic_page, dlg._done_page])

    def test_first_run_back_walks_backwards(self):
        dlg = self._dialog()
        dlg.pages.setCurrentWidget(dlg._done_page)
        dlg._sync_nav()
        dlg.btn_back.click()
        self.assertIs(dlg.pages.currentWidget(), dlg._mic_page)
        dlg.btn_back.click()
        self.assertIs(dlg.pages.currentWidget(), dlg._signin_page)
        dlg.btn_back.click()
        self.assertIs(dlg.pages.currentWidget(), dlg._hello_page)

    def test_first_run_shows_step_progress(self):
        # P5: real progress — "Step N of 4 — <title>", a bar at
        # the current step, and the honest time. No rail, no
        # "under a minute" anywhere in the dialog.
        from PySide6.QtWidgets import QLabel

        dlg = self._dialog()
        self.assertIn("Step 1 of 4", dlg._step_label.text())
        self.assertIn("Say hello", dlg._step_label.text())
        self.assertEqual(dlg._step_bar.value(), 1)
        self.assertIn("About 3 minutes", dlg._step_time.text())
        dlg.btn_next.click()
        self.assertIn("Step 2 of 4", dlg._step_label.text())
        self.assertIn("Sign in", dlg._step_label.text())
        self.assertEqual(dlg._step_bar.value(), 2)
        texts = " ".join(w.text() for w in dlg.findChildren(QLabel))
        self.assertNotIn("under a minute", texts)
        self.assertNotIn("INITIALIZING", texts)

    def test_done_page_is_start_talking(self):
        # P5: the Done moment is one line + one button — the nav
        # button reads "Start talking", the page carries the orb
        # and the one line, and the old brain/greeting/mission
        # lines are gone.
        dlg = self._dialog()
        dlg.pages.setCurrentWidget(dlg._done_page)
        dlg._sync_nav()
        self.assertEqual(dlg.btn_next.text(), "Start talking")
        self.assertIsNotNone(getattr(dlg, "_done_orb", None))
        self.assertFalse(hasattr(dlg, "done_brain_line"))
        self.assertFalse(hasattr(dlg, "done_greeting_line"))
        self.assertFalse(hasattr(dlg, "done_mission_line"))

    def test_choice_only_dialog_is_untouched_by_the_cut(self):
        dlg = self._dialog(choice_only=True)
        self.assertIsNone(dlg.brain_choice)
        self.assertNotEqual(
            list(dlg._page_order),
            [dlg._hello_page, dlg._signin_page,
             dlg._mic_page, dlg._done_page])
        self.assertIn(dlg._choice_page, dlg._applicable_pages())

    def test_sync_nav_does_not_crash_on_a_deferred_page(self):
        # A deferred page shown directly (deep link, test) has no
        # previous page in the cut flow — the nav must not crash.
        dlg = self._dialog()
        dlg.pages.setCurrentWidget(dlg._browser_page)
        dlg._sync_nav()
        self.assertFalse(dlg.btn_back.isVisible())

    def test_signin_page_skippable_by_its_button(self):
        # P5: the cut keeps the sign-in page's own skip, but as a
        # visible button, not a double-press on Continue. Unsigned
        # Continue stays and says so; the skip button advances.
        dlg = self._dialog()
        dlg.pages.setCurrentWidget(dlg._signin_page)
        dlg._sync_nav()
        # isHidden, not isVisible: the dialog is never shown in
        # this test, so visibility must read the button's own
        # state (set by _refresh_signin_page), not the window's.
        self.assertFalse(dlg.ob_btn_signin_skip.isHidden())
        self.assertFalse(dlg._advance_from_signin_page())
        self.assertIs(dlg.pages.currentWidget(), dlg._signin_page)
        dlg.ob_btn_signin_skip.click()
        self.assertIs(dlg.pages.currentWidget(), dlg._mic_page)

    def test_first_run_measures_the_machine_in_the_background(self):
        # Phase 18 §6c (D-PC-1): opening the first-run dialog
        # starts the measurement on a worker thread — the profile
        # lands in data/ without the dialog ever waiting on it.
        import json
        import time
        from pathlib import Path

        target = Path("data/machine_profile.json")
        if target.exists():
            target.unlink()
        self.addCleanup(
            lambda: target.unlink(missing_ok=True))
        dlg = self._dialog()
        deadline = time.monotonic() + 10.0
        while not target.exists() and time.monotonic() < deadline:
            time.sleep(0.25)
        self.assertTrue(target.exists(),
                        "no profile measured on first run")
        profile = json.loads(target.read_text(encoding="utf-8"))
        for key in ("ram_gb", "cpu_cores", "gpu", "disk_free_gb",
                    "local_tier", "whisper_tier", "measured_at"):
            self.assertIn(key, profile, key)

    def test_deferred_pages_still_exist_for_settings(self):
        # Deferred is not deleted: the pages still exist (and
        # their Settings surfaces carry the picks), so nothing
        # the wizard used to collect is uncollectable.
        dlg = self._dialog()
        for attr in ("_language_page", "_name_page", "_voice_page",
                     "_hello_page", "_welcome_page",
                     "_choice_page", "_profile_page", "_theme_page",
                     "_browser_page", "_permissions_page",
                     "_selftest_page", "_first_try_page"):
            self.assertIsNotNone(getattr(dlg, attr, None), attr)


# The guided first-task card lives on the real MainWindow, so
# these tests build it (the test_chat_ui WindowBase pattern).
try:
    from tests.test_chat_ui import WindowBase as _WindowBase
    _WINDOW = True
except Exception:  # noqa: BLE001 — no Qt / no harness
    _WindowBase = object  # type: ignore[assignment]
    _WINDOW = False


@unittest.skipUnless(_QT and _WINDOW, "Qt unavailable")
class FirstTaskCardTests(_WindowBase):
    """Phase 18 §6a (C2 + I4): the guided first task on Home."""

    def setUp(self):
        super().setUp()
        # QSettings' file path is cached per process, so the
        # dialog tests above (which construct QSettings before
        # this window's temp XDG redirect) share the store with
        # this window — pin the card's inputs to known values
        # and restore them after, the test_loophole_batch7
        # HomeCardTests priors pattern.
        from voice_assistant.core.gui_facade import (
            qsettings_get, qsettings_set)
        self._card_priors = {}
        for key in ("onboarded", "first_run/guided_task_done"):
            try:
                self._card_priors[key] = qsettings_get(key)
            except Exception:  # noqa: BLE001
                self._card_priors[key] = None
        qsettings_set("onboarded", True)
        qsettings_set("first_run/guided_task_done", False)

    def tearDown(self):
        try:
            from voice_assistant.core.gui_facade import qsettings_set
            for key, val in getattr(
                    self, "_card_priors", {}).items():
                qsettings_set(key, val)
        except Exception:  # noqa: BLE001 — restore is best-effort
            pass
        super().tearDown()

    def _show_card(self):
        # The conditional cards are a stage-level banner, hidden
        # at narrow widths (<=770) — size to 1280 first so the
        # card can show (the test_loophole_batch7 HomeCardTests
        # pattern).
        self.window.resize(1280, 800)
        self.window.show()
        self.app.processEvents()
        self.window._refresh_setup_cards()
        self.app.processEvents()

    def test_card_exists_with_the_guided_task(self):
        self._show_card()
        card = getattr(self.window, "first_task_card", None)
        self.assertIsNotNone(card)
        self.assertTrue(card.isVisible())
        texts = [c.text() for c in card.findChildren(
            _QLabel) if hasattr(c, "text")]
        self.assertTrue(any("Try your first task" in t
                            for t in texts))
        self.assertTrue(any("open Notepad and type your name" in t
                            for t in texts))

    def test_try_it_sends_the_task_and_shows_the_question(self):
        self._show_card()
        sent = []
        self.window._send_typed_message = lambda: sent.append(
            self.window.input_cmd.text())
        self.window.btn_first_task_try.click()
        self.assertEqual(sent, ["Open Notepad and type my name"])
        self.assertTrue(
            self.window._first_task_ask_row.isVisible())
        self.assertFalse(self.window.btn_first_task_try.isEnabled())

    def test_example_commands_send_their_text(self):
        self._show_card()
        sent = []
        self.window._send_typed_message = lambda: sent.append(
            self.window.input_cmd.text())
        for btn in self.window._first_task_examples:
            btn.click()
        self.assertEqual(
            sent, ["What time is it?", "Open Calculator",
                   "What can you do?"])

    def test_yes_records_feedback_and_hides_the_card(self):
        import tempfile

        from voice_assistant.core.gui_facade import (
            record_family as _va_rf)
        self._show_card()
        with tempfile.TemporaryDirectory() as tmp:
            _va_rf.configure(data_dir=tmp)
            try:
                self.window.btn_first_task_try.click()
                self.window.btn_first_task_yes.click()
                entries = _va_rf.read_events("first-run-feedback")
                self.assertEqual(len(entries), 1)
                self.assertEqual(entries[0]["data"]["answer"], "yes")
                self.assertEqual(
                    entries[0]["data"]["ledger_excerpt"], [])
            finally:
                _va_rf.reset_configuration()
        self.assertFalse(self.window.first_task_card.isVisible())

    def test_not_quite_attaches_the_last_turn_ledger_entries(self):
        import tempfile

        from voice_assistant.core.gui_facade import (
            record_family as _va_rf)
        self._show_card()
        with tempfile.TemporaryDirectory() as tmp:
            _va_rf.configure(data_dir=tmp)
            try:
                _va_rf.record_egress(
                    "gemini-cloud", "words", purpose="task turn",
                    when="2026-12-05T10:02:00+00:00")
                self.window._first_task_sent_at = \
                    "2026-12-05T10:01:00+00:00"
                self.window.btn_first_task_no.click()
                data = _va_rf.read_events(
                    "first-run-feedback")[0]["data"]
                self.assertEqual(data["answer"], "not_quite")
                self.assertTrue(any("task turn" in s
                                    for s in data["ledger_excerpt"]))
            finally:
                _va_rf.reset_configuration()

    def test_dismiss_hides_the_card_and_records_nothing(self):
        import tempfile

        from voice_assistant.core.gui_facade import (
            record_family as _va_rf)
        self._show_card()
        with tempfile.TemporaryDirectory() as tmp:
            _va_rf.configure(data_dir=tmp)
            try:
                self.window.btn_first_task_dismiss.click()
                self.assertEqual(
                    _va_rf.read_events("first-run-feedback"), [])
            finally:
                _va_rf.reset_configuration()
        self.assertFalse(self.window.first_task_card.isVisible())


if __name__ == "__main__":
    unittest.main()
