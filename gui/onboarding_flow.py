"""Flow logic for the first-run onboarding dialog (GUI split #13 batch 2).

Stage logic, navigation, persistence, and closeEvent, moved verbatim
from gui/onboarding.py. Composed into OnboardingDialog by
gui/onboarding.py as FlowMixin. No behaviour change.
"""

from voice_assistant.core.gui_facade import config
from voice_assistant.core.gui_facade import gemini_oauth
from voice_assistant.core.gui_facade import qsettings_get
from voice_assistant.core.gui_facade import qsettings_set_noted
from voice_assistant.core.gui_facade import set_preferred_language

from .firstrun_g import FIRST_RUN_STAGES
from .style import AMBER


def _clean_answer(value, cap):
    if not isinstance(value, str):
        return ""
    cleaned = "".join(
        ch for ch in value
        if ch.isprintable()
        and ch not in "\u202a\u202b\u202c\u202d\u202e"
                      "\u2066\u2067\u2068\u2069\u200e\u200f")
    return " ".join(cleaned.split())[:cap].strip()


class FlowMixin:
    """Stage/nav/persist flow for OnboardingDialog (GUI split #13)."""

    def _record_persist_failure(self, label: str) -> None:
        failures = getattr(self, "_persist_failures", None)
        if not isinstance(failures, list):
            failures = []
            self._persist_failures = failures
        if label not in failures:
            failures.append(label)

    def persist_failure_message(self) -> str:
        failures = getattr(self, "_persist_failures", None) or []
        if not failures:
            return ""
        return (
            "Some setup choices could not be saved: "
            + ", ".join(failures)
            + ". They work for this run but will reset next time "
            "VYUK opens. Check that your antivirus is not "
            "blocking VYUK and that its folder is not read-only, "
            "then set them again in Settings.")

    def _cloud_auth_ready(self) -> bool:
        return gemini_oauth.is_signed_in() is True

    def _record_google_decline(self):
        """Going on without signing in is an explicit decline of
        the Google piece — recorded durably, so the Home card
        stops naming it (the card only ever returns for the
        pieces still open). Loophole batch 7 (#18). Idempotent
        (record_declines unions), so the skip button and the
        Continue gate can both record without double-writing."""
        try:
            from voice_assistant.core.gui_facade import (
                setup_pieces as _sp)

            _sp.record_declines({"google"})
        except Exception:  # noqa: BLE001 — the advance stands
            pass

    def _signin_status_amber(self, text):
        status = getattr(self, "ob_signin_status", None)
        if status is not None:
            status.setText(text)
            status.setStyleSheet(f"color: {AMBER};")

    def _advance_without_signin(self):
        """Phase 2 slice A: the visible "Continue without signing
        in" secondary button's path — the flow side of the button
        slice B builds in the sign-in page. One press: records
        the durable Google decline, states the consequence on
        the status line (it stays visible if the user goes Back),
        and advances past the sign-in page. Never a double-press
        on Continue, never silent. The advance walks the normal
        _next() path with the one-shot handoff armed, so the
        Continue gate below lets this one press through."""
        self._signin_skip_armed = False
        _cancel = getattr(self, "_cancel_pending_signin", None)
        if callable(_cancel) and _cancel() is True:
            self._signin_status_amber(
                "Google sign-in finished just before you "
                "skipped, so you are signed in. You can "
                "disconnect any time in Settings.")
            self._signin_skip_armed = True
            self._next()
            return
        if self._cloud_auth_ready():
            self._signin_status_amber("Signed in with Google.")
            self._signin_skip_armed = True
            self._next()
            return
        self._record_google_decline()
        # Phase 2 coordinator integration fix (slice B seam):
        # the Google-services screen is merged into this one, so
        # skipping here also declines the Gmail + Calendar pieces
        # its "Not now" used to decline. record_declines unions,
        # so this is idempotent with the Continue-gate path.
        try:
            from voice_assistant.core.gui_facade import (
                setup_pieces as _sp)

            _sp.record_declines({"gmail", "calendar"})
        except Exception:  # noqa: BLE001 — the skip stands
            pass
        status = getattr(self, "ob_signin_status", None)
        if status is not None:
            status.setText(
                "Continuing without signing in — VYUK will think "
                "on this PC until you sign in, in Settings → "
                "Your world.")
            status.setStyleSheet(f"color: {AMBER};")
        self._signin_skip_armed = True
        self._next()

    def _advance_from_signin_page(self) -> bool:
        """Continue from the sign-in page. Signed in — or a legacy
        key from an earlier run — advances at once. Unsigned,
        Continue stays and says so on the status line; the way on
        is the visible "Continue without signing in" button
        (see _advance_without_signin). No double-press: pressing
        Continue twice never advances an unsigned user — the
        _signin_skip_armed one-shot is only the handoff from
        that button (and, until slice B rewires it, from the
        page's current _skip_signin, which arms it then calls
        _next()); it is never set by a Continue press."""
        if self._cloud_auth_ready():
            return True
        if getattr(self, "_signin_skip_armed", False) is True:
            self._signin_skip_armed = False
            _cancel = getattr(self, "_cancel_pending_signin", None)
            if callable(_cancel) and _cancel() is True:
                return True
            self._record_google_decline()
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
            self._record_persist_failure("tool profile")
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
            if qsettings_set_noted("theme", name) is not True:
                self._record_persist_failure("theme")
        except Exception:  # noqa: BLE001 — noted, never swallowed
            self._record_persist_failure("theme")

    def _persist_name_choice(self):
        """Round-3 wizard expansion: Finish makes the name pick
        durable — USER_NAME in .env through save_env_setting (the
        same one-field pattern the brain/profile picks use), plus
        the in-process config field so this very run agrees. An
        empty name records nothing: she never learned it, and
        the greeting reads the plain form. Skipping never reaches
        this method."""
        name = _clean_answer(
            getattr(self, "_pending_name", ""), 60)
        if not name:
            if str(getattr(config, "user_name", "") or "").strip():
                try:
                    from voice_assistant.core.gui_facade import (
                        save_env_setting)

                    save_env_setting("USER_NAME", "")
                except Exception:  # noqa: BLE001
                    self._record_persist_failure("your name")
                config.user_name = ""
            return
        try:
            from voice_assistant.core.gui_facade import save_env_setting

            save_env_setting("USER_NAME", name)
        except Exception:  # noqa: BLE001
            self._record_persist_failure("your name")
        config.user_name = name

    def _persist_home_city_choice(self):
        """UI Phase 1 (H-11): Finish makes the home-city pick
        durable — the one canonical store (ConfigSpec home_city +
        QSettings home/city + .env VYUK_HOME_CITY), plus the
        in-process config field so this very run agrees. An empty
        city records nothing: the Home weather shows the honest
        'set your city' prompt. Skipping never reaches this method."""
        city = _clean_answer(
            getattr(self, "_pending_home_city", ""), 120)
        if not city:
            return
        try:
            from voice_assistant.core.gui_facade import save_env_setting

            save_env_setting("VYUK_HOME_CITY", city)
        except Exception:  # noqa: BLE001
            self._record_persist_failure("home city")
        try:
            from voice_assistant.core.gui_facade import qsettings_set

            qsettings_set("home/city", city)
        except Exception:  # noqa: BLE001
            self._record_persist_failure("home city")
        try:
            config.home_city = city
        except Exception:  # noqa: BLE001
            pass
    def _stage_of_page(self, widget) -> str | None:
        """Phase 2 slice A: the first-run step a page belongs to,
        through the 3-step _STAGE_PAGES map — or None for pages
        outside it. The old 20-page stage names (interaction /
        brain / permissions / first_mission) are gone with the
        old map: deferred pages (profile, theme, the permission
        asks, self-test, first try) belong to no step, and the
        Setting up page is download status riding the sign-in
        step, not a step of its own.
        Merge #7: the darwin-only Mac guide is an interstitial
        inside the voice step (it follows the mic page) — it is
        not in _STAGE_PAGES (the installer's exact 3-step map),
        so it resolves here, mirroring _step_of_page."""
        if (widget is not None
                and getattr(self, "_mac_first_run_page", None) is widget):
            return "voice"
        for stage, attrs in self._STAGE_PAGES.items():
            for attr in attrs:
                page = getattr(self, attr, None)
                if page is not None and widget is page:
                    return stage
        if (getattr(self, "_setup_page", None) is not None
                and widget is self._setup_page):
            return "signin"
        return None

    def _first_page_of_stage(self, stage: str):
        """Phase 2 slice A: the first page of a step that applies
        for the pending choice (the sign-in page applies only to
        cloud/both). Kept for callers that still address stages
        by step id; the dialog's own _first_page_of_step is the
        resume path (it also lands "hello" on the composed
        _hello_page)."""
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

        Phase 18 §6a (D-FIRST-2): the first-run 3-step cut —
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
            # is None` never matches a real page. Merge #7: the
            # widget itself can be None — Phase 4 made _done_page
            # a None sentinel — so guard against `None is None`
            # letting a deleted page back into the cut.
            if widget is not None and widget is getattr(
                    self, "_mac_first_run_page", None):
                return True
            # Installer Phase 4: the Done page left the wizard
            # (the Done moment lives on Home now), so the
            # first-run cut is hello / sign-in / mic only.
            if widget not in (
                    self._hello_page, self._signin_page, self._mic_page):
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

    def _is_last_applicable_page(self, widget) -> bool:
        """Phase 4: True when no applicable page follows `widget`
        in _page_order — i.e. this is the page whose Next is
        Finish. The wizard has no Done page any more (§2.6: the
        Done moment lives on Home), so Finish is the last
        applicable page in each mode: the mic page in first-run,
        the last of choice/sign-in/setup in choice-only. Never
        raises — an unknown widget is not last."""
        try:
            order = self._page_order
            idx = order.index(widget)
        except Exception:  # noqa: BLE001 — not in the order: not last
            return False
        return not any(self._page_applies(w) for w in order[idx + 1:])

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
        if getattr(self, "_downloads_kicked", False) is True:
            return
        if self.brain_choice not in ("local", "both"):
            return
        if getattr(self, "_download_deferred", False) is True:
            return
        try:
            from voice_assistant.core.gui_facade import power_policy

            if (self._setup_page is not None
                    and power_policy.detect_metered() is True):
                self._download_metered_deferred = True
                _note = getattr(self, "_step_time", None)
                if _note is not None:
                    _note.setText(
                        "Download waiting: this PC reports a "
                        "metered connection, so the one-time "
                        "download of " + self._pack_size_text()
                        + " has not started. Start it any time "
                        "from Settings, on the brain card.")
                return
        except Exception:
            pass
        if self._setup_page is None:
            return
        # Session-design Fix C: choosing local/both in onboarding
        # IS the brain consent — record it before starting, so the
        # brain gate lets this explicit download through.
        try:
            from voice_assistant.core.voice.local_assets_progress import (
                record_brain_consent)
            record_brain_consent(True)
        except Exception:  # noqa: BLE001 — the download still starts; consent re-asks at worst
            pass
        try:
            from voice_assistant.core.gui_facade import downloads

            started = downloads.start(
                lambda line: None, lambda lines: None)
        except Exception:
            started = False
        self._download_consent = True
        if started is True:
            self._downloads_kicked = True
    def _persist_brain_choice(self, finishing=False):
        """v5.23: Finish makes the choice durable — the two
        QSettings keys the main window's launch gate reads, plus
        BRAIN_ENGINE in .env (and in-process, so this very run
        agrees). Skipping the dialog never reaches this method:
        no choice, no record, no download."""
        choice = self.brain_choice
        if choice not in ("local", "cloud", "both"):
            return
        # Round-3 item 14: the launch gate reads these two keys — a
        # write that never persists asks the user again at the next
        # launch (or re-downloads the local pack). Each write is
        # noted on failure (log line + feed marker), never swallowed.
        if qsettings_set_noted(
                "setup/brain_choice", choice) is not True:
            self._record_persist_failure("brain choice")
        try:
            _wanted_prior = qsettings_get(
                "setup/local_pack_wanted") in (True, "true")
        except Exception:  # noqa: BLE001
            _wanted_prior = False
        if qsettings_set_noted(
                "setup/local_pack_wanted",
                choice in ("local", "both")
                and getattr(self, "_download_deferred",
                            False) is not True
                and getattr(self, "_download_metered_deferred",
                            False) is not True
                and (finishing is True
                     or getattr(self, "_download_consent",
                                False) is True
                     or _wanted_prior)) is not True:
            self._record_persist_failure("brain choice")
        engine = "local" if choice == "local" else "gemini"
        try:
            from voice_assistant.core.gui_facade import save_env_setting

            save_env_setting("BRAIN_ENGINE", engine)
        except Exception:  # noqa: BLE001
            self._record_persist_failure("brain choice")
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
        if qsettings_set_noted("sounds_enabled",
                                   checkbox.isChecked() is True) is not True:
            self._record_persist_failure("sound choice")
    def _advance_finishes(self, widget) -> bool:
        if self._is_last_applicable_page(widget):
            return True
        if getattr(self, "_back_pressed", False):
            return False
        if widget is not getattr(self, "_resume_landing_page",
                                 None):
            return False
        done_steps = getattr(self, "_resume_done_steps", None)
        if not done_steps:
            return False
        try:
            idx = self._page_order.index(widget)
        except Exception:  # noqa: BLE001
            return False
        for nxt in self._page_order[idx + 1:]:
            if not self._page_applies(nxt):
                continue
            step = self._step_of_page(nxt)
            if step is None or step not in done_steps:
                return False
        return True

    def _sync_nav(self):
        current = self.pages.currentWidget()
        # E-F302 option D: the switch note lives in the chrome and
        # shows only on the card page it belongs to — the choice
        # page. (The profile page it used to share the note with
        # is deleted in Phase 2; the note is choice-only now.)
        _note = getattr(self, "_switch_note", None)
        if _note is not None:
            _note.setVisible(current is self._choice_page)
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
        on_last = self._advance_finishes(current)
        if current is self._signin_page:
            # The page itself is refreshed on show, so a sign-in
            # made on this visit (or taken back) shows the moment
            # the user comes back.
            self._refresh_signin_page()
        # Phase 2 slice A: the Google-services, self-test and
        # permissions pages are deleted (merged into sign-in /
        # folded into Step 3 / moved to Settings), so their
        # on-show refresh branches are deleted with them — the
        # pages are None sentinels now and can never be current.
        # P5: the Next label follows the session language.
        # Phase 4: there is no Done page any more — the Done
        # moment is one line + one button on Home (§2.6), so the
        # last wizard page's button is "Finish" in both modes;
        # "Start talking" belongs to the Home Done card, not here.
        self.btn_next.setText(self._wizard_chrome(
            "finish" if on_last else "continue"))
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
        # P5: real progress. First-run shows "Step N of 3 —
        # <title>" with the bar at the current step, and marks
        # each step done as it is left. Choice-only hides the
        # step chrome (its flow is the brain choice alone) and
        # keeps the legacy stage bookkeeping. The Done page's
        # old lines (brain line, greeting, mission, W9 proof)
        # are gone with the redesign — the Done moment is one
        # line + one button on Home, and the guided first task
        # lives on Home (first_task_card).
        _step_widgets = (getattr(self, "_step_label", None),
                         getattr(self, "_step_bar", None),
                         getattr(self, "_step_time", None))
        if getattr(self, "choice_only", False):
            for _w in _step_widgets:
                if _w is not None:
                    _w.setVisible(False)
            # Choice-only progress is still keyed by the legacy
            # stages (its FirstRunProgress was built with
            # FIRST_RUN_STAGES); the 3-step map's ids translate
            # through this table. The setup page rides "signin"
            # → "brain", like the choice and sign-in pages.
            _legacy = {"hello": "interaction", "signin": "brain",
                       "voice": "interaction"}
            stage = _legacy.get(self._stage_of_page(current) or "")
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
                    if self._progress.state(name) == "open" \
                            and self._first_page_of_step(
                                name) is not None:
                        self._progress.mark_done(name)
        if current is self._mic_page:
            # Build 6: showing the mic page re-reads it, so a mic
            # grant taken back in Settings is visible here the
            # moment the user comes back — a read-only refresh
            # (never a write, never a re-ask).
            self._refresh_mic_page()
            if self._audition_btn.isChecked():
                self._mic_timer.start(50)
        else:
            self._mic_timer.stop()
            if getattr(self, "_audition_btn", None) is not None:
                if self._audition_btn.isChecked():
                    self._audition_btn.setChecked(False)
                    self._audition_btn.setText("Test microphone")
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
        if current is self._signin_page and not self._advance_from_signin_page():
            return
        # Phase 4: there is no Done page any more — Finish is the
        # last applicable page in each mode (the mic page in
        # first-run; the last of choice/sign-in/setup in
        # choice-only). The staged picks persist here exactly as
        # they did on the old Done branch.
        if self._advance_finishes(current):
            for rb in getattr(self, "ob_voice_buttons", []):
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
            self._persist_brain_choice(finishing=True)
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
                # Phase 2 coordinator integration fix (slice B seam):
                # the voice pick must persist at Finish like every
                # other staged pick — without this call the
                # _persist_voice_choice() helper slice B built is
                # dormant and L-12 survives.
                self._persist_voice_choice()
                self._persist_home_city_choice()
                self._persist_sound_choice()
                # Phase 4 (§2.6): Finish marks the wizard steps
                # done — but NEVER "first_task". The Done record
                # is set only by a verified first-task success on
                # Home (gui/firstrun_g.record_first_task_done,
                # verified=True); marking it here would reintroduce
                # navigation-based Done, exactly what §2.6 forbids.
                # The dialog's own stages no longer contain it
                # (3 steps now), but the exclusion is explicit so
                # a future stage-map change cannot silently revive
                # the loophole.
                for name in self._progress.stages:
                    if name == "first_task":
                        continue
                    self._progress.mark_done(name)
            self._mic_timer.stop()
            self._setup_timer.stop()
            self._feature_timer.stop()
            self.accept()
            return
        if (current is self._choice_page
                and self.brain_choice is None):
            return  # the gate (the button is disabled too — belt and braces)
        idx = self._page_order.index(current)
        done_steps = getattr(self, "_resume_done_steps", None) or ()
        for nxt in self._page_order[idx + 1:]:
            if self._page_applies(nxt) and (
                    getattr(self, "_back_pressed", False)
                    or current is not getattr(
                        self, "_resume_landing_page", None)
                    or self._step_of_page(nxt) not in done_steps):
                if current is self._choice_page or (
                        current is self._hello_page
                        and not getattr(self, "choice_only", False)):
                    # P5: in the cut the hello page is where the
                    # choice page was — the default brain ("both")
                    # is already the choice, so downloads start
                    # here.
                    self._maybe_start_downloads()
                if (current is self._hello_page
                        and not getattr(self, "choice_only", False)):
                    self._save_hello_answers()
                self.pages.setCurrentWidget(nxt)
                break
        self._sync_nav()

    def _save_hello_answers(self):
        if getattr(self, "choice_only", False):
            return
        self._persist_name_choice()
        for rb in getattr(self, "ob_language_buttons", []):
            if rb.isChecked():
                try:
                    set_preferred_language(
                        str(rb.property("language_code")))
                except Exception:  # noqa: BLE001
                    pass
                break
        self._hello_answers_saved = True

    def _restore_session_language(self):
        if getattr(self, "_hello_answers_saved", False):
            return
        prior = getattr(self, "_session_language_prior", None)
        if not prior:
            return
        try:
            config.preferred_language = prior[0]
            if prior[1]:
                config.kokoro_voice = prior[1]
        except Exception:  # noqa: BLE001
            pass

    def _back(self):
        self._back_pressed = True
        current = self.pages.currentWidget()
        idx = self._page_order.index(current)
        for prev in reversed(self._page_order[:idx]):
            if self._page_applies(prev):
                self.pages.setCurrentWidget(prev)
                break
        self._sync_nav()
    def _on_skip_setup(self):
        """Phase 2 slice A (§2.5.5): "Skip setup" — the explicit
        Skip-with-record. The progress store already records
        which steps were completed (_sync_nav marks each step
        done as it is left), so the record here is the skip
        itself: the brain choice is kept (it is the only answer
        the downloads depend on) and _skip_recorded is set for
        the shell, which sets onboarded on this path — unlike a
        window-X close, which leaves onboarded unset so the
        wizard re-opens. In choice_only mode Skip is "Not now"
        and saves nothing, exactly as the hint promises."""
        _cancel = getattr(self, "_cancel_pending_signin", None)
        if callable(_cancel):
            _cancel()
        self._restore_session_language()
        if getattr(self, "choice_only", False):
            self.reject()
            return
        self._skip_recorded = True
        try:
            if getattr(self, "brain_choice", None) is not None:
                self._persist_brain_choice()
        except Exception:  # noqa: BLE001 — the exit stands
            pass
        self.reject()

    def closeEvent(self, event):
        _cancel = getattr(self, "_cancel_pending_signin", None)
        if callable(_cancel):
            _cancel()
        self._mic_timer.stop()
        self._setup_timer.stop()
        self._feature_timer.stop()
        # D-29 (10b #6): stop the self-test worker — a run in
        # flight must not outlive the wizard and paint into
        # deleted widgets. Phase 2 slice A: the self-test page
        # is deleted (folded into Step 3), so this is a None
        # guard now — a bare page built directly still stops
        # cleanly, a normal dialog skips it.
        _selftest = getattr(self, "_selftest_page", None)
        if _selftest is not None:
            _selftest.stop()
        # Phase 2 slice A (§2.5.5): closing mid-way does NOT mark
        # onboarded and does NOT count as a skip — the dialog
        # never sets onboarded itself (the shell does, only on
        # Finish or explicit Skip-with-record), so a close leaves
        # it unset and the wizard re-opens at the first
        # incomplete step (resume_stage()). The one thing that
        # survives a close is the brain choice: it is the only
        # answer the downloads depend on, so it is kept — the
        # same durable write Finish uses — and the wizard
        # resumes after it. _skip_recorded is deliberately NOT
        # set here: close() and Skip are different exits.
        try:
            if not getattr(self, "choice_only", False) \
                    and getattr(self, "brain_choice", None) is not None:
                self._persist_brain_choice()
        except Exception:
            pass
        try:
            from PySide6.QtWidgets import QDialog as _QD

            if self.result() != _QD.DialogCode.Accepted:
                self._restore_session_language()
        except Exception:  # noqa: BLE001
            pass
        super().closeEvent(event)
