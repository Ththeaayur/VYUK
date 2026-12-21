# Refactor Phase 1 step 5: ShellMixin panel mixin, moved verbatim from gui/window_shell.py.
from .onboarding import OnboardingDialog
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizeGrip,
    QSplitter,
    QSplitterHandle,
    QStackedLayout,
    QStackedWidget,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)
from voice_assistant.core.gui_facade import VERSION
from voice_assistant.core.gui_facade import config
import datetime
from voice_assistant.core.gui_facade import qsettings_contains, qsettings_get, qsettings_set, qsettings_set_noted


class ShellOnboardingMixin:


    def _brain_choice_prompt_needed(self) -> bool:
        """v5.25: True for an install that onboarded BEFORE the
        three-option brain choice existed (v5.23) and has neither
        made the choice nor been offered it yet — those users
        loaded the new build and saw no options at all, because
        the old `onboarded` flag suppressed the whole flow. The
        app entry offers the choice-only dialog once for them."""
        try:
            s = self.settings
            return (
                qsettings_get("onboarded", settings=s) is True
                and not qsettings_contains("setup/brain_choice", settings=s)
                and qsettings_get(
                    "setup/choice_prompt_seen_v525",
                    settings=s) is not True
            )
        except Exception:  # noqa: BLE001
            return False


    def _run_brain_choice_prompt(self):
        """The one-time upgrade offer (see _brain_choice_prompt_needed)."""
        self._run_onboarding(choice_only=True)


    def start_voice_setup(self, dlg):
        """Start voice setup on an open onboarding dialog (Wave 4c,
        W-74): the voice driver over the dialog's existing stage
        machine. The driver speaks each stage's question (via
        speak_text — the same TTS the window uses for announcements)
        and shows the matching dialog page, so a sighted helper
        sees the same step; the listen loop feeds utterances to
        the driver through _on_transcript (see
        gui/window_session_learning.py). On finish the driver
        hands back the stage states and this method marks the
        finished steps done on the dialog's progress, so
        _run_onboarding's finished check passes and the dialog
        accepts — a voice run that ends is a finished run, not a
        skipped one. The driver is stored on self so the
        transcript hook can reach it; it is cleared on finish.
        Never raises: a voice-setup failure degrades to the
        silent wizard, never to a broken first run."""
        try:
            from voice_assistant.core.setup_voice import (
                STAGE_DIALOG_STEPS, VoiceSetupDriver)
            from voice_assistant.core.gui_facade import (
                speak_text as _speak)
        except Exception:  # noqa: BLE001 — silent wizard stands
            return

        def _speak(text):
            try:
                _speak(text)
            except Exception:  # noqa: BLE001 — the page still shows
                pass

        def _show_stage(stage):
            try:
                step = STAGE_DIALOG_STEPS.get(stage)
                page = dlg._first_page_of_step(step) if step else None
                if page is not None:
                    dlg.pages.setCurrentWidget(page)
            except Exception:  # noqa: BLE001 — the question still speaks
                pass

        def _on_cloud():
            # The user chose the cloud brain: start the Google
            # sign-in the dialog already owns (opens the browser
            # and waits for consent) — the driver then speaks
            # the unvoiceable step and waits for "done".
            try:
                return dlg._signin_google() is True
            except Exception:
                return False

        def _on_finish(states):
            try:
                progress = getattr(dlg, "_progress", None)
                if progress is not None:
                    # The driver reports the legacy stage names
                    # (interaction/brain/permissions/first_mission);
                    # a first-run dialog's progress is keyed by
                    # the three step ids, so each finished stage is
                    # marked under BOTH names — the legacy call is
                    # a no-op on step-keyed progress (and the step
                    # call a no-op on legacy-keyed choice_only
                    # progress), and the mapping is the driver's
                    # own STAGE_DIALOG_STEPS, not a second table.
                    # Phase 4: first_mission maps to "first_task",
                    # which is NOT a wizard step any more — the
                    # mark is a no-op, and the Done record is set
                    # only by a verified first-task success on Home
                    # (§2.6), never here.
                    from voice_assistant.core.setup_voice import (
                        STAGE_DIALOG_STEPS as _sds)
                    for stage, value in states.items():
                        if value == "done":
                            progress.mark_done(stage)
                            _step = _sds.get(stage)
                            if _step is not None:
                                progress.mark_done(_step)
                        elif value == "skipped":
                            progress.skip_stage(stage)
                            _step = _sds.get(stage)
                            if _step is not None:
                                progress.skip_stage(_step)
                # A finished voice run is a finished first run:
                # accept the dialog so _run_onboarding's finished
                # check (all stages done) can pass — except a run
                # stopped early leaves stages open and the dialog
                # is left for the user, not forced shut.
                _driver = getattr(self, "_voice_setup_driver", None)
                _brain = getattr(_driver, "brain_choice", None)
                if _brain in ("local", "cloud", "both"):
                    dlg.brain_choice = _brain
                    if _brain in ("local", "both"):
                        dlg._download_consent = True
                _mic_pick = getattr(_driver, "mic_choice", None)
                if _mic_pick not in ("always", "allow_once") \
                        and getattr(_driver, "mic_allowed",
                                    False) is True:
                    _mic_pick = "always"
                if _mic_pick in ("always", "allow_once"):
                    try:
                        from .pf_permissions import (
                            apply_mic_first_use_choice as _mic_choice)

                        _mic_choice(_mic_pick,
                                    how="voice setup")
                    except Exception:  # noqa: BLE001
                        pass
                _task = getattr(_driver, "first_task", None)
                if isinstance(_task, str) and _task.strip():
                    dlg._voice_first_task = " ".join(
                        _task.split())[:200]
                from voice_assistant.core.setup_voice import (
                    STAGES as _stages)
                if all(states.get(name) == "done" for name in _stages):
                    dlg.pages.setCurrentWidget(dlg._mic_page)
                    dlg._sync_nav()
                    dlg._next()
            except Exception:  # noqa: BLE001 — the dialog stands
                pass
            finally:
                self._voice_setup_driver = None

        try:
            driver = VoiceSetupDriver(
                speak=_speak, show_stage=_show_stage,
                on_finish=_on_finish, on_cloud=_on_cloud)
            self._voice_setup_driver = driver
            # Wave 4e (W-23): resume from the dialog's stored
            # progress — a voice-requested run on a first run
            # already begun does not re-ask finished stages.
            _states = None
            try:
                _progress = getattr(dlg, "_progress", None)
                _states = _progress.summary() \
                    if _progress is not None else None
            except Exception:  # noqa: BLE001 — no stored progress
                _states = None  # reads as a fresh start
            driver.start(_states)
        except Exception:  # noqa: BLE001 — silent wizard stands
            self._voice_setup_driver = None

    def _run_onboarding(self, choice_only: bool = False):
        # Installer Phase 4 (I1): a crash during a previous first
        # run is told BEFORE the wizard resumes — the crash dialog
        # is the first paint, then setup resumes (Continue) or
        # restarts from the beginning (Start fresh). The choice-only
        # brain prompt is not a first run, so it is never gated.
        # A failure here never blocks onboarding: the wizard still
        # opens and the crash waits for the next launch.
        if not choice_only:
            try:
                self._run_first_run_crash_check()
            except Exception:  # noqa: BLE001 — onboarding proceeds
                pass
        # v5.65 (Wave 10 — PF-19): the full first run does not
        # proceed past Terms + Privacy without an explicit Accept.
        # The choice-only brain prompt is not a first run, so it
        # is never gated. Declining (or closing) leaves onboarded
        # unset, so the flow re-prompts next launch.
        if not choice_only:
            try:
                from voice_assistant.core.gui_facade import terms as _terms
                from voice_assistant.core.gui_facade import DATA_DIR
                from voice_assistant.gui.terms_widget import (
                    TermsWidget as _TermsWidget)
                if not _terms.may_proceed(str(DATA_DIR)) \
                        and _TermsWidget is not None:
                    # Phase G: the Terms gate rides the Command
                    # Deck dialog, never a stock QDialog — a
                    # first run completes without a
                    # stock-looking window.
                    from .design_system.dialogs import (
                        HudDialog as _HudDialog)
                    _tdlg = _HudDialog(self, title="Terms & Privacy")
                    _twidget = _TermsWidget(_tdlg)
                    _tdlg.content_layout().addWidget(_twidget)
                    _accepted = []
                    _twidget.accept_requested.connect(
                        lambda: (_accepted.append(True),
                                  _tdlg.accept()))
                    _twidget.declined.connect(_tdlg.reject)
                    _tdlg.finished.connect(_tdlg.deleteLater)
                    if _tdlg.exec() != QDialog.DialogCode.Accepted \
                            or not _accepted:
                        return
                    try:
                        _terms.record_acceptance(str(DATA_DIR))
                    except Exception as exc:
                        print(f"[terms] record failed: {exc}")
                        try:
                            from .design_system.dialogs import (
                                HudDialog as _HudDialog4)
                            _HudDialog4.information(
                                self, "VYUK",
                                "You accepted, but VYUK could not "
                                "save that in its data folder, so "
                                "setup cannot continue yet. Check "
                                "that your antivirus is not blocking "
                                "VYUK, that the folder is not "
                                "read-only, and that the disk is not "
                                "full, then open VYUK again. "
                                "Reinstalling will not fix a blocked "
                                "folder.")
                        except Exception:
                            pass
                        return
            except Exception as exc:
                print(f"[terms] gate failed: {exc}")
                try:
                    from .design_system.dialogs import (
                        HudDialog as _HudDialog2)
                    _HudDialog2.information(
                        self, "VYUK",
                        "Setup could not start because the Terms "
                        "check failed. Close VYUK and open it "
                        "again; if it keeps happening, reinstall "
                        "VYUK.")
                except Exception:
                    pass
                return
        if not choice_only:
            try:
                from .firstrun_g import (
                    configured_without_onboarded_flag as _configured)
                _evidence = {
                    "setup/brain_choice": qsettings_get(
                        "setup/brain_choice", settings=self.settings),
                    "firstrun/stage/hello": qsettings_get(
                        "firstrun/stage/hello", settings=self.settings),
                    "firstrun/stage/signin": qsettings_get(
                        "firstrun/stage/signin", settings=self.settings),
                    "firstrun/stage/voice": qsettings_get(
                        "firstrun/stage/voice", settings=self.settings),
                }
                if _configured(_evidence):
                    qsettings_set("onboarded", True,
                                  settings=self.settings)
                    qsettings_set_noted(
                        "changelog/last_seen_version", VERSION,
                        settings=self.settings)
                    return
            except Exception:
                pass
        initial = None
        if choice_only:
            initial = qsettings_get("setup/brain_choice", settings=self.settings)
        dlg = OnboardingDialog(self, choice_only=choice_only,
                               initial_choice=initial)
        # B6: onboarding's mic row can ask for the Permissions
        # page — the dialog accepts (closes) on that press, so
        # the page is visible instead of hidden behind the modal.
        try:
            dlg.open_permissions_requested.connect(
                lambda: self._show_page(4))
        except Exception:  # noqa: BLE001 — the button just closes
            pass
        # A-11: only a finished first run counts as onboarded.
        # dlg.exec() returns Accepted on Finish — but ALSO on
        # the mic row's "Open Settings → Permissions" press (B6:
        # the dialog accepts so the page shows instead of hiding
        # behind the modal). That press is not a finish: at a
        # real Finish every first-run stage is marked done
        # (onboarding_flow marks them all just before accept),
        # so require both. Phase 2 slice A (§2.5.5): Skip and
        # window-X close are different exits — Skip-with-record
        # (dialog._skip_recorded) sets onboarded below, while a
        # close rejects without the record and leaves onboarded
        # unset so the wizard re-runs at the first incomplete
        # step.
        # Wave 4c (W-74): voice setup mode — the installer
        # launches with --voice-setup and main.py sets
        # VYUK_VOICE_SETUP; the driver speaks the stages and
        # the listen loop answers them. Choice-only runs never
        # take this branch (they are not a first run).
        # Wave 4e (W-23): a fresh install's first launch also
        # reaches the driver — first_launch_voice_setup is True
        # when voice was requested OR no first-run stage has ever
        # started (all open). A first run already begun does not
        # re-enter voice unasked; the silent wizard stands.
        if not choice_only:
            try:
                from voice_assistant.core.setup_voice import (
                    first_launch_voice_setup as _first_voice,
                    voice_setup_requested as _voice_requested)
                _progress = getattr(dlg, "_progress", None)
                _states = None
                try:
                    _states = _progress.summary() \
                        if _progress is not None else None
                except Exception:  # noqa: BLE001 — unreadable reads
                    _states = None  # as never-started (fresh install)
                if _first_voice(_states,
                                voice_requested=_voice_requested()):
                    self.start_voice_setup(dlg)
            except Exception:  # noqa: BLE001 — silent wizard stands
                pass
        dlg.finished.connect(dlg.deleteLater)
        result = dlg.exec()
        _skip_recorded = getattr(dlg, "_skip_recorded", False) is True
        self._voice_setup_driver = None
        finished = False
        if result == QDialog.DialogCode.Accepted:
            try:
                # Phase 2 slice A: the finished check reads the
                # DIALOG's own progress stages — the four step ids
                # on a first run, the legacy stages on a
                # choice-only run. Reading the legacy
                # FIRST_RUN_STAGES here was a live bug: a first-run
                # dialog never marks those keys, so Finish could
                # never count as finished and onboarded was never
                # set. The B6 guard is unchanged: an accept from
                # the mic row's "Open Settings → Permissions"
                # press leaves stages open, so it still reads
                # unfinished.
                _progress = getattr(dlg, "_progress", None)
                _stages = (getattr(_progress, "stages", None)
                           or ())
                finished = (_progress is not None
                            and len(_stages) > 0 and all(
                                _progress.state(name) == "done"
                                for name in _stages))
            except Exception:  # noqa: BLE001 — an unreadable
                finished = False  # progress reads as unfinished
        # Round-3 OAuth build: a sign-in made in the wizard shows
        # on the Settings row the moment the user comes back.
        try:
            self._refresh_gemini_signin_row()
        except Exception:  # noqa: BLE001 — the row refreshes on its own actions too
            pass
        if choice_only:
            # Offered once, whatever the user did with it — the
            # Settings button can reopen the choice any time.
            # Round-3 item 14: a mark that never persists offers
            # the choice again at the next launch. Noted on
            # failure, never swallowed.
            qsettings_set_noted("setup/choice_prompt_seen_v525", True, settings=self.settings)
        elif finished:
            qsettings_set("onboarded", True, settings=self.settings)
            # v5.65 (Wave 10 — PF-6): a fresh install baselines the
            # changelog here, so the startup "What's new" dialog
            # never spams a new user with the backlog.
            # Round-3 item 14: a baseline that never persists
            # shows the backlog at the next launch. Noted on
            # failure, never swallowed.
            qsettings_set_noted("changelog/last_seen_version", VERSION, settings=self.settings)
            try:
                _persist_msg = dlg.persist_failure_message()
            except Exception:
                _persist_msg = ""
            if _persist_msg:
                try:
                    from .design_system.dialogs import (
                        HudDialog as _HudDialog3)
                    _HudDialog3.information(self, "VYUK", _persist_msg)
                except Exception:
                    print(f"[setup] {_persist_msg}")
            try:
                self._run_first_open_prompt()
            except Exception:  # noqa: BLE001 — never break startup
                pass
            # Phase G: the coach marks the done page promises
            # follow here, once, after the privacy gate — never
            # on the choice-only path, never at the cost of
            # startup (a failed overlay degrades to no marks).
            try:
                self._run_g_coach_marks()
            except Exception:  # noqa: BLE001 — never break startup
                pass
        elif _skip_recorded:
            # Phase 2 slice A (§2.5.5): an explicit "Skip setup"
            # that recorded which steps were completed counts as
            # onboarded — the wizard does not re-open, and the
            # Home "finish setup" card (setup_incomplete())
            # names the specific missing piece instead of a
            # generic "finish setup". A window-X close never
            # reaches this branch: it rejects without the record,
            # so onboarded stays unset and the wizard re-opens at
            # the first incomplete step. The changelog is
            # baselined here too, so a skipped first run is not
            # greeted by the What's-new backlog at next launch;
            # the first-open prompt and coach marks are NOT run —
            # those belong to a finished first run, not a skip.
            qsettings_set("onboarded", True, settings=self.settings)
            qsettings_set_noted(
                "changelog/last_seen_version", VERSION,
                settings=self.settings)
        ensure = getattr(self, "_ensure_page", None)
        if callable(ensure):
            try:
                ensure(4)
            except Exception:
                pass
        combo_voice = getattr(self, "combo_voice", None)
        if combo_voice is not None:
            combo_voice.setCurrentText(config.voice_name)
        # v5.23: the dialog may have recorded a brain choice and
        # (for local/both) already started the pack; re-sync the
        # engine UI with what was chosen and let provisioning flow
        # through its normal gate (idempotent — a no-op when the
        # dialog's run is already in flight or nothing was chosen).
        # Setting the combo fires _on_brain_engine_changed +
        # _sync_think_card itself; when the index is unchanged no
        # signal fires, so call the follow-ups directly too.
        try:
            combo_engine = getattr(self, "combo_brain_engine", None)
            idx = (combo_engine.findData(self._brain_engine())
                   if combo_engine is not None else -1)
            if idx >= 0:
                combo_engine.setCurrentIndex(idx)
            self._sync_think_card()
            self._maybe_auto_provision()
            self._refresh_setup_banner()
        except Exception:  # noqa: BLE001 — onboarding already finished
            pass
        # v5.41: a full first run may have set her home language
        # (and with it her voice) inside the dialog — the Settings
        # widgets were built before it ran, so re-sync them to the
        # config the dialog left behind.
        try:
            combo_language = getattr(self, "combo_language", None)
            lang_idx = (combo_language.findData(
                str(getattr(config, "preferred_language", "en-gb")
                    or "en-gb"))
                if combo_language is not None else -1)
            if lang_idx >= 0:
                combo_language.setCurrentIndex(lang_idx)
            self._apply_kokoro_voice(
                str(getattr(config, "kokoro_voice", "bm_george")
                    or "bm_george"))
        except Exception:  # noqa: BLE001 — onboarding already finished
            pass
        # Round-3 wizard expansion: the dialog may also have set
        # the theme and the user's name — re-apply the theme (the
        # same two calls the Settings theme card makes), refresh
        # the Home greeting with the name, and refresh the two
        # conditional Home cards (a skip-everything run shows the
        # finish-setup card; a self-test fault shows the fix-it
        # card). All guarded — onboarding already finished.
        try:
            self._apply_appearance()
        except Exception:  # noqa: BLE001 — onboarding already finished
            pass
        try:
            self._apply_theme_to_orb()
        except Exception:  # noqa: BLE001 — onboarding already finished
            pass
        try:
            self.home_greeting.setText(self._greeting())
        except Exception:  # noqa: BLE001 — onboarding already finished
            pass
        try:
            self._refresh_setup_cards()
        except Exception:  # noqa: BLE001 — onboarding already finished
            pass
        # The mini orb waits for first-run onboarding to finish.
        self._maybe_show_mini_orb()


    def _run_first_open_prompt(self):
        """Show the first-open continuous choice, once.

        Called ONLY from the full first-run path of
        _run_onboarding (never the choice-only upgrade
        prompt, never a normal launch), immediately after
        onboarding closes — so it is asked in plain language
        as soon as the person opens the app, and existing
        installs, which never enter that path, are never
        re-asked. The dialog reports Yes only on an explicit
        Yes press; No, close, and any dialog failure all
        persist as allowed=False with the seen flag set, so
        the prompt is asked once and the default stays OFF.
        The choice remains reversible in Settings (Privacy &
        permissions) all the way, through the same keys.
        Nothing here starts capture: the choice only opens
        or closes the gate future continuous features must
        consult (core/firstopen_surface.gate_from_stored).
        """
        from datetime import datetime

        from voice_assistant.core.gui_facade import firstopen_surface as _fos

        try:
            stored = {
                _fos.PROMPT_SEEN_KEY: qsettings_get(
                    _fos.PROMPT_SEEN_KEY, settings=self.settings),
                _fos.CHOICE_KEY: str(qsettings_get(
                    _fos.CHOICE_KEY, settings=self.settings) or ""),
            }
        except Exception:  # noqa: BLE001 — unreadable store reads as fresh
            stored = {}
        if not _fos.should_show_prompt(stored):
            return
        allowed = False
        try:
            from .firstopen_prompt import FirstOpenPromptDialog

            dlg = FirstOpenPromptDialog(self)
            dlg.finished.connect(dlg.deleteLater)
            dlg.exec()
            allowed = getattr(dlg, "choice_yes", False) is True
        except Exception:  # noqa: BLE001 — a failed prompt is default-No
            allowed = False
        try:
            now_iso = datetime.now().isoformat(timespec="seconds")
            updated = _fos.apply_choice(stored, allowed, now_iso)
            for key, value in updated.items():
                # Round-3 item 14: the first-open choice must
                # persist — a write that never lands asks again
                # at the next launch. Noted on failure; the
                # surrounding try still guards the rest.
                qsettings_set_noted(key, value, settings=self.settings)
        except Exception:  # noqa: BLE001 — never break startup
            pass


    def _run_g_coach_marks(self):
        """Launch the Phase G coach-mark sequence once (see
        gui/firstrun_g.py run_coach_sequence). Fire-and-forget:
        the overlay's own buttons drive it; a failure degrades
        to no marks, never to a broken startup. Only ever
        called from the full first-run branch of
        _run_onboarding, never from the choice-only path."""
        from .firstrun_g import run_coach_sequence as _coach
        _coach(
            self,
            # The only key ever read is COACH_SHOWN_KEY and the only
            # default ever passed is False = the spec table's
            # default, so the `d` parameter is carried, not used.
            lambda k, d=False: qsettings_get(k, settings=self.settings) is True,
            # Round-3 item 14: the coach-shown flag is the
            # "don't repeat" marker — a write that never persists
            # replays the coach marks at the next launch. The
            # noted write logs + records the failure (feed
            # marker) instead of swallowing it in firstrun_g.
            lambda k, v: qsettings_set_noted(k, v, settings=self.settings))

    # ------------------------------------------------------------ UI build
    def _greeting(self) -> str:
        hour = datetime.datetime.now().hour
        if hour < 12:
            base = "Good morning"
        elif hour < 17:
            base = "Good afternoon"
        else:
            base = "Good evening"
        # Round-3 wizard expansion: the greeting uses the name
        # she learned in the wizard (config.user_name, persisted
        # at Finish) — "Good morning, Aayur". No name, no comma:
        # the plain form stands.
        try:
            name = " ".join(
                str(getattr(config, "user_name", "") or "").split()
            )[:60].strip()
        except Exception:  # noqa: BLE001 — the plain greeting stands
            name = ""
        return f"{base}, {name}" if name else base
