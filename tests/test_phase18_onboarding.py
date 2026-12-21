"""Phase 18 §6a — the first-run 3-step onboarding cut (D-FIRST-2).

The first run is welcome → sign-in → mic test. Everything
else (the 20-page flow's choice, profile, theme, language, name,
Google services, permissions asks, self-test, first try) is
deferred to Settings or a just-in-time ask. The brain-choice
dialog (choice_only=True) is untouched by the cut.

Phase 4: the first task left the wizard — the guided task and
the Done moment (orb + one line + "Start talking") live on
Home now (§2.6), and the Done record is set only by a verified
first-task success there, never by wizard navigation.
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

_QS_TMP = None
if _QT:
    import tempfile as _tempfile

    from PySide6.QtCore import QSettings as _QSettings

    _QS_TMP = _tempfile.TemporaryDirectory()
    _QSettings.setPath(_QSettings.Format.IniFormat,
                       _QSettings.Scope.UserScope, _QS_TMP.name)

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
    """The cut itself: exactly three pages, in the plan's order."""

    @classmethod
    def setUpClass(cls):
        cls.app = _QA.instance() or _QA([])

    def setUp(self):
        from PySide6.QtCore import QSettings as _QS

        qs = _QS("NovaAI", "Nova")
        stages = ("hello", "signin", "voice", "first_task",
                  "interaction", "brain", "permissions",
                  "first_mission")
        keys = ["firstrun/stage/" + stage for stage in stages]
        keys += ["setup/brain_choice", "onboarded"]
        prior = {key: qs.value(key) for key in keys}
        for key in keys:
            qs.remove(key)
        qs.sync()

        def _restore():
            for key, value in prior.items():
                if value is None:
                    qs.remove(key)
                else:
                    qs.setValue(key, value)
            qs.sync()

        self.addCleanup(_restore)

    def _dialog(self, **kwargs):
        dlg = OnboardingDialog(**kwargs)
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_first_run_applicable_pages_are_exactly_the_three(self):
        dlg = self._dialog()
        self.assertEqual(
            dlg._applicable_pages(),
            [dlg._hello_page, dlg._signin_page,
             dlg._mic_page])

    def test_first_run_navigation_order_is_hello_signin_mic(self):
        dlg = self._dialog()
        self.assertEqual(
            list(dlg._page_order),
            [dlg._hello_page, dlg._signin_page,
             dlg._mic_page])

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

    def _pin_first_task_open(self):
        """The FirstRunCutTests share the live QSettings store
        (no temp redirect in this file) — a Yes in another
        suite can leave firstrun/stage/first_task=done there,
        so pin it open for the walk and restore it after. The
        pin also proves the walk writes nothing: if Finish
        marked the first task, the assert below would fail
        even with the pin in place."""
        from PySide6.QtCore import QSettings as _QS

        qs = _QS("NovaAI", "Nova")
        stages = ("hello", "signin", "voice", "first_task",
                  "interaction", "brain", "permissions",
                  "first_mission")
        prior = {stage: qs.value("firstrun/stage/" + stage)
                 for stage in stages}
        for stage in stages:
            qs.setValue("firstrun/stage/" + stage, "open")
        qs.sync()

        def _restore():
            for stage, value in prior.items():
                if value is None:
                    qs.remove("firstrun/stage/" + stage)
                else:
                    qs.setValue("firstrun/stage/" + stage, value)
            qs.sync()

        self.addCleanup(_restore)

    def test_first_run_next_walks_the_three_pages(self):
        # The sign-in page's way on without signing in is its
        # own button, not a double-press on Continue — so the
        # walk is two clicks to the mic page, then Finish:
        # hello -> sign-in -> (skip) -> mic -> Finish. An
        # unsigned Continue stays on the sign-in page (see
        # test_signin_page_skippable_by_its_button). Phase 4:
        # the mic page is the last one — Finish accepts the
        # dialog, and the first task is NOT marked done by it
        # (§2.6). The language write is mocked: the walk must
        # not touch the worktree .env.
        from unittest import mock

        from PySide6.QtWidgets import QDialog

        self._pin_first_task_open()
        dlg = self._dialog()
        seen = [dlg.pages.currentWidget()]
        dlg.btn_next.click()
        seen.append(dlg.pages.currentWidget())
        dlg.ob_btn_signin_skip.click()
        seen.append(dlg.pages.currentWidget())
        with mock.patch(
                "gui.onboarding_flow.set_preferred_language"):
            dlg.btn_next.click()
        self.assertEqual(
            seen,
            [dlg._hello_page, dlg._signin_page,
             dlg._mic_page])
        self.assertEqual(dlg.result(), QDialog.Accepted)
        self.assertEqual(dlg._progress.state("first_task"), "open")

    def test_first_run_back_walks_backwards(self):
        dlg = self._dialog()
        dlg.pages.setCurrentWidget(dlg._mic_page)
        dlg._sync_nav()
        dlg.btn_back.click()
        self.assertIs(dlg.pages.currentWidget(), dlg._signin_page)
        dlg.btn_back.click()
        self.assertIs(dlg.pages.currentWidget(), dlg._hello_page)

    def test_first_run_shows_step_progress(self):
        # P5: real progress — "Step N of 3 — <title>", a bar at
        # the current step, and the honest time. No rail, no
        # "under a minute" anywhere in the dialog.
        from PySide6.QtWidgets import QLabel

        dlg = self._dialog()
        self.assertIn("Step 1 of 3", dlg._step_label.text())
        self.assertIn("Say hello", dlg._step_label.text())
        self.assertEqual(dlg._step_bar.value(), 1)
        self.assertIn("few minutes", dlg._step_time.text())
        dlg.btn_next.click()
        self.assertIn("Step 2 of 3", dlg._step_label.text())
        self.assertIn("Sign in", dlg._step_label.text())
        self.assertEqual(dlg._step_bar.value(), 2)
        texts = " ".join(w.text() for w in dlg.findChildren(QLabel))
        self.assertNotIn("under a minute", texts)
        self.assertNotIn("INITIALIZING", texts)

    def test_choice_only_dialog_is_untouched_by_the_cut(self):
        dlg = self._dialog(choice_only=True)
        self.assertIsNone(dlg.brain_choice)
        self.assertNotEqual(
            list(dlg._page_order),
            [dlg._hello_page, dlg._signin_page,
             dlg._mic_page])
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
        # Coordinator correction (Phase 4): the builders deleted
        # per the §1.6 disposition (profile → auto-filled /
        # Settings, theme → Settings, browser / permissions /
        # self-test / first try → just-in-time or Settings) are
        # None sentinels by design — the test pinned them as
        # built, which has failed since Phase 2. The kept builders
        # still exist; the deleted ones are asserted None, with
        # their picks carried by their Settings / just-in-time
        # homes (Phase 2 verified those homes exist).
        dlg = self._dialog()
        for attr in ("_language_page", "_name_page", "_voice_page",
                     "_hello_page", "_welcome_page",
                     "_choice_page"):
            self.assertIsNotNone(getattr(dlg, attr, None), attr)
        for attr in ("_profile_page", "_theme_page",
                     "_browser_page", "_permissions_page",
                     "_selftest_page", "_first_try_page"):
            self.assertIsNone(getattr(dlg, attr, None), attr)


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
        # Installer Phase 4: the milestone log is pointed at a
        # temp file (the VA copy — the one the Home card reads).
        # The override is set AFTER super().setUp() on purpose:
        # WindowBase.tearDown pops the voice_assistant packages,
        # so a pre-super() import fails on every test after the
        # first, and the shim only replaces the package entries —
        # the cached milestones submodule (which the Home card
        # reads) is the same object this override lands on. A
        # MainWindow boot can execute a real funnel tool, and its
        # success would otherwise record first_task_completed in
        # the real data/ log, making the card tests
        # order-dependent (the question would show before any
        # task was tried). Restored in tearDown.
        import tempfile
        from pathlib import Path

        from voice_assistant.core import milestones as _va_ms

        self._va_ms = _va_ms
        self._ms_prior = _va_ms._path_override
        self._ms_tmp = tempfile.TemporaryDirectory(
            prefix="p4_milestones_")
        _va_ms._path_override = (
            Path(self._ms_tmp.name) / "milestones.jsonl")
        # QSettings' file path is cached per process, so the
        # dialog tests above (which construct QSettings before
        # this window's temp XDG redirect) share the store with
        # this window — pin the card's inputs to known values
        # and restore them after, the test_loophole_batch7
        # HomeCardTests priors pattern.
        from voice_assistant.core.gui_facade import (
            qsettings_get, qsettings_set)
        self._card_priors = {}
        for key in ("onboarded", "first_run/guided_task_done",
                    "firstrun/stage/first_task"):
            try:
                self._card_priors[key] = qsettings_get(key)
            except Exception:  # noqa: BLE001
                self._card_priors[key] = None
        qsettings_set("onboarded", True)
        qsettings_set("first_run/guided_task_done", False)
        # Phase 4: the Done record lives under this key — a Yes
        # in the new Done-moment test writes it, so it is pinned
        # open here and restored after, like the other inputs.
        qsettings_set("firstrun/stage/first_task", "open")

    def tearDown(self):
        try:
            self._va_ms._path_override = self._ms_prior
        except Exception:  # noqa: BLE001 — restore is best-effort
            pass
        self._ms_tmp.cleanup()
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
        self.assertFalse(card.isVisible())
        self.assertFalse(
            self.window._first_task_ask_row.isVisible())
        texts = [c.text() for c in card.findChildren(
            _QLabel) if hasattr(c, "text")]
        self.assertTrue(any("Try your first task" in t
                            for t in texts))
        # Phase 4 (slice A): the guided task is the chip — the
        # tappable button carries the exact command in every
        # serve state. The body is honest instead of fixed: the
        # ready line when the funnel can serve, the "Not ready
        # yet" line with the reason when it positively cannot
        # (this lab has no key and no sign-in, so the latter).
        from PySide6.QtWidgets import QPushButton as _QPB

        from gui.window_home_hud import FIRST_TASK_BODY_READY
        chips = [c.text() for c in card.findChildren(_QPB)
                 if hasattr(c, "text")]
        self.assertIn("Open Notepad and type my name", chips)
        body = getattr(self.window, "_first_task_body", None)
        self.assertIsNotNone(body)
        self.assertTrue(
            body.text() == FIRST_TASK_BODY_READY
            or body.text().startswith("Not ready yet"),
            body.text())

    def test_try_it_sends_the_task_without_showing_the_question(self):
        # Installer Phase 4 (I4): the question must NOT appear
        # while the task is still running — Try sends the command
        # and disables itself, and the question appears only after
        # the task completes, on the next Home refresh (pinned in
        # tests/test_install_phase4_honest_surfaces.py).
        self._show_card()
        sent = []
        self.window._send_typed_message = lambda: sent.append(
            self.window.input_cmd.text())
        self.window.btn_first_task_try.click()
        self.assertEqual(sent, ["Open Notepad and type my name"])
        self.assertFalse(
            self.window._first_task_ask_row.isVisible())
        self.assertFalse(self.window.btn_first_task_try.isEnabled())

    def test_example_commands_send_their_text(self):
        self._show_card()
        sent = []

        def _send():
            sent.append(self.window.input_cmd.text())
            self.window.input_cmd.setText("")

        self.window._send_typed_message = _send
        for btn in self.window._first_task_examples:
            btn.click()
        self.assertEqual(
            sent, ["What time is it?", "Open Calculator",
                   "What can you do?"])

    def test_yes_records_feedback_and_hides_the_card(self):
        import tempfile

        from voice_assistant.core.gui_facade import (
            qsettings_get as _qt_get)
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
        # A Yes answers the guided task for good.
        self.assertTrue(bool(_qt_get("first_run/guided_task_done")))

    def test_done_page_is_start_talking(self):
        # Phase 4 (§2.6): the Done moment lives on Home now —
        # the wizard has no Done page any more (this test used
        # to pin the wizard's nav button). After the guided task
        # completes and the user answers Yes to the I4 question
        # on the visible result, Home shows the moment: the orb
        # flares to full glow, one line, one button
        # ("Start talking") — and the Done record is set by
        # that Yes, never by navigation. The button's press
        # (Connect + focus) is pinned on the stub Home in
        # tests/test_install_phase4_first_task.py, not here —
        # pressing it on the real window would toggle Connect.
        import tempfile
        from unittest import mock

        from voice_assistant.core import milestones as _va_ms
        from voice_assistant.core.gui_facade import (
            qsettings_get, record_family as _va_rf)
        self._show_card()
        self.window._send_typed_message = lambda: None
        self.window.btn_first_task_try.click()
        _va_ms.record_once("first_task_completed", tool="notepad")
        self.window._refresh_setup_cards()
        self.app.processEvents()
        self.assertTrue(self.window._first_task_ask_row.isVisible())
        vis = getattr(self.window, "visualizer", None)
        self.assertIsNotNone(vis)
        with tempfile.TemporaryDirectory() as tmp:
            _va_rf.configure(data_dir=tmp)
            try:
                with mock.patch.object(vis, "ack_flare") as flare:
                    self.window.btn_first_task_yes.click()
                    self.app.processEvents()
                flare.assert_called_once()
            finally:
                _va_rf.reset_configuration()
        self.assertFalse(self.window.first_task_card.isVisible())
        done_card = getattr(self.window, "first_task_done_card",
                            None)
        self.assertIsNotNone(done_card)
        self.assertTrue(done_card.isVisible())
        self.assertEqual(
            self.window._first_task_done_line.text(),
            "You're all set — press Connect, then just talk.")
        self.assertEqual(
            self.window._first_task_done_btn.text(), "Start talking")
        self.assertTrue(
            getattr(self.window, "_first_task_done_moment_live",
                    False))
        self.assertEqual(
            qsettings_get("firstrun/stage/first_task"), "done")

    def test_not_quite_hides_the_card_and_reenables_try(self):
        import tempfile

        from voice_assistant.core import milestones as _va_ms
        from voice_assistant.core.gui_facade import (
            qsettings_get, record_family as _va_rf)
        self._show_card()
        self.window._send_typed_message = lambda: None
        self.window.btn_first_task_try.click()
        self.assertFalse(self.window.btn_first_task_try.isEnabled())
        _va_ms.record_once("first_task_completed", tool="notepad")
        self.window._refresh_setup_cards()
        self.app.processEvents()
        self.assertTrue(self.window._first_task_ask_row.isVisible())
        with tempfile.TemporaryDirectory() as tmp:
            _va_rf.configure(data_dir=tmp)
            try:
                self.window.btn_first_task_no.click()
                self.app.processEvents()
                entries = _va_rf.read_events("first-run-feedback")
                self.assertEqual(len(entries), 1)
                self.assertEqual(
                    entries[0]["data"]["answer"], "not_quite")
            finally:
                _va_rf.reset_configuration()
        self.assertFalse(self.window.first_task_card.isVisible())
        self.assertFalse(self.window._first_task_ask_row.isVisible())
        self.assertTrue(self.window.btn_first_task_try.isEnabled())
        self.assertFalse(
            bool(qsettings_get("first_run/guided_task_done")))
        self.assertNotEqual(
            qsettings_get("firstrun/stage/first_task"), "done")
        self.window._first_task_sent_at = "2026-12-05T10:01:00+00:00"
        self.window._on_suggestion_clicked(
            "Open Notepad and type my name")
        self.assertGreater(
            self.window._first_task_sent_at,
            "2026-12-05T10:01:00+00:00")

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
