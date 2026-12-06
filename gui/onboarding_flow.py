"""Flow logic for the first-run onboarding dialog (GUI split #13 batch 2).

Stage logic, navigation, persistence, and closeEvent, moved verbatim
from gui/onboarding.py. Composed into OnboardingDialog by
gui/onboarding.py as FlowMixin. No behaviour change.
"""

from voice_assistant.core.gui_facade import config
from voice_assistant.core.gui_facade import gemini_oauth
from voice_assistant.core.gui_facade import qsettings_set_noted
from voice_assistant.core.gui_facade import set_preferred_language

from .firstrun_g import FIRST_RUN_STAGES
from .style import AMBER


class FlowMixin:
    """Stage/nav/persist flow for OnboardingDialog (GUI split #13)."""

    def _cloud_auth_ready(self) -> bool:
        """True when the cloud brain has an auth method: a stored
        Google sign-in (the round-3 OAuth build's primary path)
        or a legacy Gemini key (kept working — the Settings key
        field and the Connect dialog still save one). The sign-in
        page's advance gate reads this."""
        if gemini_oauth.is_signed_in():
            return True
        return bool(str(getattr(config, "api_key", "") or "").strip())

    def _advance_from_signin_page(self) -> bool:
        """Continue from the sign-in page. Signed in — or a legacy
        key from an earlier run — advances at once. Unsigned,
        Continue stays and says so on the status line; the way on
        is the visible "Continue without signing in" button,
        which arms the skip and calls _next() again. The armed
        skip records the Google decline (loophole batch 7 #18)
        and advances — no double-press, no silent gate."""
        if self._cloud_auth_ready():
            return True
        if getattr(self, "_signin_skip_armed", False):
            self._signin_skip_armed = False
            # Loophole batch 7 (#18): going on without signing in
            # is an explicit decline of the Google piece — recorded
            # durably, so the Home card stops naming it (the card
            # only ever returns for the pieces still open).
            try:
                from voice_assistant.core.gui_facade import (
                    setup_pieces as _sp)

                _sp.record_declines({"google"})
            except Exception:  # noqa: BLE001 — the advance stands
                pass
            return True
        status = getattr(self, "ob_signin_status", None)
        if status is not None:
            status.setText(
                "You haven't signed in yet — VYUK will think on "
                "this PC until you sign in, in Settings. Use "
                "'Continue without signing in' below to go on, or "
                "sign in with Google above.")
            status.setStyleSheet(f"color: {AMBER};")
        return False

    def _persist_profile_choice(self):
        """v5.49 (programme item 34 completion): Finish makes the
        profile choice durable — TOOL_PROFILE in .env through
        save_env_setting (the same one-field pattern Settings
        uses), plus the in-process config field so this very run
        agrees. Skipping the dialog never reaches this method:
        no pick, no record — the shipped desktop default stands."""
        profile = self.profile_choice
        if profile not in ("assistant", "desktop", "full"):
            return
        try:
            from voice_assistant.core.gui_facade import save_env_setting

            save_env_setting("TOOL_PROFILE", profile)
        except Exception:  # noqa: BLE001
            pass
        config.tool_profile = profile

    def _persist_theme_choice(self):
        """Round-3 wizard expansion: Finish makes the theme pick
        durable — the same "theme" QSettings key Settings writes
        (window_settings_appearance._on_theme_selected), so the
        wizard's pick and the Settings card set the same config.
        The main window re-applies the appearance after the
        dialog closes (see _run_onboarding). Skipping never
        reaches this method: no pick, no record."""
        name = getattr(self, "theme_choice", "Cyan") or "Cyan"
        try:
            from voice_assistant.core.gui_facade import (
                migrate_theme_name as _mig_theme)

            name = _mig_theme(str(name))
        except Exception:  # noqa: BLE001 — the raw name stands
            pass
        try:
            qsettings_set_noted("theme", name)
        except Exception:  # noqa: BLE001 — noted, never swallowed
            pass

    def _persist_name_choice(self):
        """Round-3 wizard expansion: Finish makes the name pick
        durable — USER_NAME in .env through save_env_setting (the
        same one-field pattern the brain/profile picks use), plus
        the in-process config field so this very run agrees. An
        empty name records nothing: she never learned it, and
        the greeting reads the plain form. Skipping never reaches
        this method."""
        name = str(getattr(self, "_pending_name", "") or "").strip()
        if not name:
            return
        try:
            from voice_assistant.core.gui_facade import save_env_setting

            save_env_setting("USER_NAME", name)
        except Exception:  # noqa: BLE001
            pass
        config.user_name = name

    def _persist_home_city_choice(self):
        """UI Phase 1 (H-11): Finish makes the home-city pick
        durable — the one canonical store (ConfigSpec home_city +
        QSettings home/city + .env VYUK_HOME_CITY), plus the
        in-process config field so this very run agrees. An empty
        city records nothing: the Home weather shows the honest
        'set your city' prompt. Skipping never reaches this method."""
        city = str(getattr(self, "_pending_home_city", "") or "").strip()
        if not city:
            return
        try:
            from voice_assistant.core.gui_facade import save_env_setting

            save_env_setting("VYUK_HOME_CITY", city)
        except Exception:  # noqa: BLE001
            pass
        try:
            from voice_assistant.core.gui_facade import qsettings_set

            qsettings_set("home/city", city)
        except Exception:  # noqa: BLE001
            pass
        try:
            config.home_city = city
        except Exception:  # noqa: BLE001
            pass
    def _stage_of_page(self, widget) -> str | None:
        """The required stage a page belongs to, or None for
        advanced-detour pages (which carry no stage)."""
        for stage, attrs in self._STAGE_PAGES.items():
            for attr in attrs:
                page = getattr(self, attr, None)
                if page is not None and widget is page:
                    return stage
        return None
    def _first_page_of_stage(self, stage: str):
        for attr in self._STAGE_PAGES.get(stage, ()):
            page = getattr(self, attr, None)
            if page is not None and self._page_applies(page):
                return page
        return None

    def _start_machine_profile_measurement(self):
        """Phase 18 §6c (D-PC-1): measure this PC once, off the
        onboarding path — the measurement runs on a daemon worker
        thread while the user reads the welcome screen, so first
        run never waits on it. It writes data/machine_profile.json
        (RAM, cores, GPU, disk, tiers) and never touches Qt from
        the worker. Skipped when the stored profile is fresh
        (machine_profile_needs_refresh). Never raises: a failed
        measurement leaves the profile absent, and Settings says
        so plainly instead of blocking onboarding."""
        try:
            import threading

            from voice_assistant.core.gui_facade import (
                machine_profile_needs_refresh,
                measure_machine_profile)

            if not machine_profile_needs_refresh():
                return

            def _work():
                try:
                    measure_machine_profile()
                except Exception:  # noqa: BLE001 — best-effort only
                    pass

            threading.Thread(target=_work, daemon=True,
                             name="vyuk-machine-profile").start()
        except Exception:  # noqa: BLE001 — measurement never breaks
            pass  # onboarding
    def _page_applies(self, widget) -> bool:
        """Whether `widget` is part of the flow for the pending
        choice: the sign-in page only for cloud/both, the Setting
        up page only for local/both (it exists only when the pack
        is incomplete). Round-3 wizard expansion: the voice,
        language and profile pages are main flow now — the
        Advanced detour is empty — so no page is detour-gated
        any more. Everything else always applies.

        Phase 18 §6a (D-FIRST-2): the first-run 4-step cut —
        hello, sign-in, voice (mic + voice pick), first task.
        Everything else is deferred to Settings or a just-in-time
        ask, so a first run never walks the 20-page flow. The cut
        applies only to a real first run (choice_only=False); the
        brain-choice dialog keeps its own skip set below. The cut
        check comes first, so the Setting up page does not leak
        back in for local/both."""
        if not getattr(self, "choice_only", False):
            # Mac catch-up M4 (F-7): on darwin the Mac first-run
            # guide rejoins the cut — it is the permissions-stage
            # page the P5 cut dropped, and a first-run Mac user
            # must read it before the system prompts fire. It
            # applies only here (first-run, darwin); the
            # choice-only dialog still skips it in the set below.
            # Off darwin _mac_first_run_page is None, so `widget
            # is None` never matches a real page.
            if widget is getattr(self, "_mac_first_run_page", None):
                return True
            if widget not in (
                    self._hello_page, self._signin_page, self._mic_page,
                    self._done_page):
                return False
        if widget is self._signin_page:
            return self.brain_choice in ("cloud", "both")
        if self._setup_page is not None and widget is self._setup_page:
            return self.brain_choice in ("local", "both")
        if getattr(self, "choice_only", False) and widget in (
                self._welcome_page, self._hello_page, self._mic_page,
                self._name_page,
                self._voice_page, self._language_page,
                self._profile_page, self._google_page,
                self._theme_page,
                self._mac_first_run_page,
                self._browser_page, self._camera_page, self._screen_page,
                self._files_page, self._home_devices_page,
                self._permissions_page,
                self._selftest_page, self._first_try_page):
            # v5.25: the choice-only flow skips these. v5.49
            # (programme item 34 completion): the profile page
            # joins the skipped set — the brain-choice dialog is
            # about the brain, not the tool set. Phase G adds the
            # permissions + self-test pages to the same set.
            # First-run onboarding (2026-11-16): the ask pages
            # are permissions-stage pages, so they skip with it.
            # Round-3 wizard expansion: the new first-run pages
            # (name, theme, Google services, home devices, first
            # try) join the same set — the choice-only dialog is
            # still about the brain only.
            return False
        return True
    def _applicable_pages(self) -> list:
        return [w for w in self._page_order if self._page_applies(w)]

    # P5: _toggle_advanced is DELETED with its button — the
    # "Advanced setup" detour was empty and hidden, and a dead
    # button is worse than no button. The deferred pages are
    # reached from Settings, not from first-run.
    def _maybe_start_downloads(self):
        """v5.23: the ONLY place onboarding starts the pack
        download — as the user leaves the choice page having picked
        a brain that lives on this PC (local/both) with the pack
        still incomplete. P5: the first-run cut has no choice page,
        so the same trigger fires when the user leaves the hello
        page — the default brain is "both", which is the choice
        the download waits on. Nothing downloads before the choice
        exists: not at construction, not on Skip, never for the
        cloud choice.
        exists: not at construction, not on Skip, never for the
        cloud choice. Thread-safety: the manager's callbacks fire
        on its download thread, so both are deliberately no-ops —
        the Setting up page already polls pack_progress() from its
        GUI timers and paints the real numbers itself."""
        if self._downloads_kicked:
            return
        if self.brain_choice not in ("local", "both"):
            return
        if self._setup_page is None:
            return  # pack complete — nothing to download
        self._downloads_kicked = True
        try:
            from voice_assistant.core.gui_facade import downloads

            downloads.start(lambda line: None, lambda lines: None)
        except Exception:  # noqa: BLE001 — the page's polling shows the truth either way
            pass
    def _persist_brain_choice(self):
        """v5.23: Finish makes the choice durable — the two
        QSettings keys the main window's launch gate reads, plus
        BRAIN_ENGINE in .env (and in-process, so this very run
        agrees). Skipping the dialog never reaches this method:
        no choice, no record, no download."""
        choice = self.brain_choice
        if choice is None:
            return
        # Round-3 item 14: the launch gate reads these two keys — a
        # write that never persists asks the user again at the next
        # launch (or re-downloads the local pack). Each write is
        # noted on failure (log line + feed marker), never swallowed.
        qsettings_set_noted("setup/brain_choice", choice)
        qsettings_set_noted("setup/local_pack_wanted",
                            choice in ("local", "both"))
        engine = "local" if choice == "local" else "gemini"
        try:
            from voice_assistant.core.gui_facade import save_env_setting

            save_env_setting("BRAIN_ENGINE", engine)
        except Exception:  # noqa: BLE001
            pass
        config.brain_engine = engine
    def _persist_sound_choice(self):
        """D12: the permissions stage's sound opt-in becomes the
        stored sounds_enabled value at Finish. Skip never reaches
        this method — a skipped first run keeps the safe default
        written at dialog open (silent until opted in)."""
        checkbox = getattr(self, "_sound_checkbox", None)
        if checkbox is None:
            return
        # Round-3 item 14: the user's explicit sound opt-in — a
        # write that never persists starts the next launch silent
        # despite the choice. Noted on failure, never swallowed.
        qsettings_set_noted("sounds_enabled", bool(checkbox.isChecked()))
    def _sync_nav(self):
        current = self.pages.currentWidget()
        # E-F302 option D: the switch note lives in the chrome and
        # shows only on the two card pages it belongs to — the
        # choice and profile pages. (getattr: _sync_nav also runs
        # from paths that predate the label.)
        _note = getattr(self, "_switch_note", None)
        if _note is not None:
            _note.setVisible(current is self._choice_page
                             or current is self._profile_page)
        order = self._page_order
        if current in order:
            idx = order.index(current)
            has_prev = any(self._page_applies(w) for w in order[:idx])
        else:
            # Phase 18 §6a (D-FIRST-2): the current page is
            # outside the navigation order — a deferred page
            # shown directly (a deep link, a test). It has no
            # previous page in this flow; the nav must not crash.
            has_prev = False
        self.btn_back.setVisible(has_prev)
        on_done = current is self._done_page
        if current is self._signin_page:
            # The page itself is refreshed on show, so a sign-in
            # made on this visit (or taken back) shows the moment
            # the user comes back.
            self._refresh_signin_page()
        if current is self._google_page:
            # The Google-services page re-reads its connection
            # state on show, like the sign-in page above.
            self._refresh_google_page()
        # P5: the Next label follows the session language — but
        # the Done page's button is "Start talking" in first-run
        # (the Done moment is one line + one button), "Finish"
        # in the choice-only dialog.
        if on_done and not getattr(self, "choice_only", False):
            self.btn_next.setText("Start talking")
        else:
            self.btn_next.setText(self._wizard_chrome(
                "finish" if on_done else "continue"))
        # The one hard gate in the flow: the choice page needs a
        # choice before Continue does anything (Skip stays live).
        # The gate note (below) explains it; the button is not
        # silently dead.
        self.btn_next.setEnabled(
            current is not self._choice_page
            or self.brain_choice is not None)
        # P5: the brain-choice gate explains itself instead of
        # silently disabling Continue — the note shows only on
        # the choice page with no choice yet.
        _gate = getattr(self, "_gate_note", None)
        if _gate is not None:
            _gate.setVisible(current is self._choice_page
                             and self.brain_choice is None)
        # P5: real progress. First-run shows "Step N of 4 —
        # <title>" with the bar at the current step, and marks
        # each step done as it is left. Choice-only hides the
        # step chrome (its flow is the brain choice alone) and
        # keeps the legacy stage bookkeeping. The Done page's
        # old lines (brain line, greeting, mission, W9 proof)
        # are gone with the redesign — the Done moment is one
        # line + one button, and the guided first task lives on
        # Home (first_task_card).
        _step_widgets = (getattr(self, "_step_label", None),
                         getattr(self, "_step_bar", None),
                         getattr(self, "_step_time", None))
        if getattr(self, "choice_only", False):
            for _w in _step_widgets:
                if _w is not None:
                    _w.setVisible(False)
            stage = self._stage_of_page(current)
            if stage is not None:
                for name in FIRST_RUN_STAGES:
                    if name == stage:
                        break
                    if self._progress.state(name) == "open":
                        self._progress.mark_done(name)
        else:
            for _w in _step_widgets:
                if _w is not None:
                    _w.setVisible(True)
            step = self._step_of_page(current)
            if step is not None:
                _ids = [s[0] for s in self._FIRST_RUN_STEPS]
                _titles = {s[0]: s[1] for s in self._FIRST_RUN_STEPS}
                _n = _ids.index(step) + 1
                if _step_widgets[0] is not None:
                    _step_widgets[0].setText(
                        f"Step {_n} of {len(_ids)} — {_titles[step]}")
                if _step_widgets[1] is not None:
                    _step_widgets[1].setValue(_n)
                for name in _ids:
                    if name == step:
                        break
                    if self._progress.state(name) == "open":
                        self._progress.mark_done(name)
        if current is self._mic_page:
            # Build 6: showing the mic page re-reads it, so a mic
            # grant taken back on the permissions page is visible
            # here the moment the user comes back — the same
            # read-only refresh the permissions page gets below.
            self._refresh_mic_page()
            if self._audition_btn.isChecked():
                self._mic_timer.start(50)
        else:
            self._mic_timer.stop()
            if getattr(self, "_audition_btn", None) is not None:
                if self._audition_btn.isChecked():
                    self._audition_btn.setChecked(False)
                    self._audition_btn.setText("Test microphone")
        if current is self._selftest_page:
            # Self-test auto-run (decision #12): the page runs on
            # its own showEvent too; the page's in-flight guard
            # makes this second trigger a no-op when the showEvent
            # run already started.
            self._selftest_page.run_selftest()
        if current is self._permissions_page:
            # Round-2 N4 FAIL 3: the permissions page's mic row
            # is built once at construction, so without this it
            # kept its build-time state while the walk moved on —
            # a grant made on the Microphone page still read as
            # off. Refresh it on show: the row's docstring
            # already claims it shows the LIVE state, and the
            # refresh only re-reads (never writes, never pops
            # the ask, never flips anything). Build 6 widens the
            # hook from the mic row to the whole status list.
            self._refresh_permissions_page()
        if (self._setup_page is not None
                and current is self._setup_page):
            self._refresh_setup_page()
            self._setup_timer.start(500)
            self._feature_timer.start()
        else:
            self._setup_timer.stop()
            self._feature_timer.stop()
    def _next(self):
        current = self.pages.currentWidget()
        if current is self._done_page:
            for rb in self.ob_voice_buttons:
                if rb.isChecked():
                    config.voice_name = rb.text()
            if not self.choice_only:
                # v5.41: the language step's pick becomes her home
                # (preferred_language + its curated voice, persisted
                # by the one write path in core/languages). The
                # choice-only flow never visits the page, so it must
                # not apply the page's default-checked radio either.
                for rb in getattr(self, "ob_language_buttons", []):
                    if rb.isChecked():
                        try:
                            set_preferred_language(
                                str(rb.property("language_code")))
                        except Exception:  # noqa: BLE001 — onboarding must not break on it
                            pass
                        break
            self._persist_brain_choice()
            if not self.choice_only:
                # v5.49 (programme item 34 completion): the
                # profile page's pick becomes the stored
                # TOOL_PROFILE at Finish, exactly like the
                # language pick below. The choice-only flow never
                # visits the page, so it must not persist the
                # page's default either.
                self._persist_profile_choice()
                # Round-3 wizard expansion: the theme and name
                # picks persist at Finish the same way.
                self._persist_theme_choice()
                self._persist_name_choice()
                self._persist_home_city_choice()
                self._persist_sound_choice()
                for name in self._progress.stages:
                    self._progress.mark_done(name)
            self._mic_timer.stop()
            self._setup_timer.stop()
            self._feature_timer.stop()
            self.accept()
            return
        if (current is self._choice_page
                and self.brain_choice is None):
            return  # the gate (the button is disabled too — belt and braces)
        if current is self._signin_page and not self._advance_from_signin_page():
            return  # warned — stay on the sign-in page
        idx = self._page_order.index(current)
        for nxt in self._page_order[idx + 1:]:
            if self._page_applies(nxt):
                if current is self._choice_page or (
                        current is self._hello_page
                        and not getattr(self, "choice_only", False)):
                    # P5: in the cut the hello page is where the
                    # choice page was — the default brain ("both")
                    # is already the choice, so downloads start
                    # here.
                    self._maybe_start_downloads()
                self.pages.setCurrentWidget(nxt)
                break
        self._sync_nav()
    def _back(self):
        current = self.pages.currentWidget()
        idx = self._page_order.index(current)
        for prev in reversed(self._page_order[:idx]):
            if self._page_applies(prev):
                self.pages.setCurrentWidget(prev)
                break
        self._sync_nav()
    def closeEvent(self, event):
        self._mic_timer.stop()
        self._setup_timer.stop()
        self._feature_timer.stop()
        # D-29 (10b #6): stop the self-test worker — a run in
        # flight must not outlive the wizard and paint into
        # deleted widgets. _selftest_page is built at dialog
        # construction, so it is always present here.
        self._selftest_page.stop()
        super().closeEvent(event)
