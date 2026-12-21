"""
First-run onboarding for VYUK (Phase G, Command Deck).

P5: three steps, in order — hello, sign in, voice — under a
"Step N of 3" label with a progress bar and an honest
time and the real one-time download size. The
old 20-page flow's builders are deleted (Phase 2 slice B, per
the installer plan's §1.6 disposition): no permission
gauntlet, no self-test page, no reminder scheduler, no
first-run settings table. The deferred pages live in Settings
or as just-in-time asks, not in the wizard. Everything is
skippable and resumable: Continue never gates except on the
brain-choice page (a choice must exist before the flow can use
it), Skip setup exits the whole flow, and step progress persists so a
reopened flow resumes at the first unfinished step.

v5.23 — the three-option brain choice (the owner's explicit
design): before anything downloads, the user picks where the
brain lives — (1) On this PC, (2) Cloud key, (3) Both — on a
page that lists every feature AND every cost of each. The key
page only appears for cloud/both; the Setting up page only for
local/both with the pack still incomplete; downloads start
exactly once, as the user leaves the hello page in first-run
(or the choice page in choice_only) — never at launch, never
on Skip. Finish persists the choice (QSettings setup/brain_choice +
setup/local_pack_wanted, and BRAIN_ENGINE in .env); skipping
persists nothing except the D12 sound safe default (see the
permissions page: a fresh install starts silent until the user
opts into sound).

Token-only: this file carries no colour literal (the Command
Deck colour guard scans gui/*.py); every colour comes from
gui/style.py tokens, and every corner uses a radius token.
"""

import sys

from PySide6.QtCore import QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from voice_assistant.core.gui_facade import config
from voice_assistant.core.gui_facade import (
    qsettings_contains,
    qsettings_get as _qsettings_get,
    qsettings_set,
    qsettings_store,
)

from .design_system.dialogs import HudDialog
from .firstrun_g import FIRST_RUN_STAGES, FirstRunProgress
from .style import (
    ACCENT,
    BG,
    DISPLAY_FONT_STACK,
    FOCUS_BORDER,
    INPUT_BG,
    LINE_STRONG,
    LINE_SUBTLE,
    PRIMARY_WASH,
    PRIMARY_WASH_PRESSED,
    RADIUS_MD,
    SURFACE_L1,
    TEXT,
    TEXT_FAINT,
    TEXT_MUTED,
    TYPE_CAPTION,
    TYPE_TITLE,
    load_bundled_fonts,
)
from .onboarding_flow import FlowMixin
from .onboarding_pages import (
    PagesMixin,
    google_release_state,
    google_signin_gate,
)
from .onboarding_widgets import (
    _ChoiceCard,
    # GUI split #13 INTENTIONAL: _MicSegments is kept here for
    # importer completeness (batch-1 facade re-exported it).
    _MicSegments,
    _QSettingsStore,
    _feature_cards,
)
# The Self-test auto-run set lives in gui/selftest_checks.py
# (single place, stdlib-only at top level); re-exported here
# so existing importers keep working.
from .selftest_checks import run_first_run_self_tests


# P5: the page-level stylesheet appended to HudDialog's own sheet.
# HudDialog styles QDialog, QLabel#muted, QPushButton,
# #hudDefaultBtn, #chipBtn (padding), QLineEdit, QTextEdit and
# #hudEyebrow — but not the page widgets this wizard uses
# (#pageTitle, #primaryBtn, QComboBox, QRadioButton,
# QProgressBar, QScrollArea). Token-only, like everything else.
_ONBOARDING_PAGE_STYLE = (
    "QDialog QLabel#pageTitle { font-family: %s; font-size: %dpx;"
    " font-weight: 700; color: %s; }"
    "QDialog QPushButton#primaryBtn { background-color: %s;"
    " border: 1px solid %s; color: %s; }"
    "QDialog QPushButton#primaryBtn:hover { background-color: %s; }"
    "QDialog QPushButton#primaryBtn:pressed { background-color: %s; }"
    "QDialog QPushButton#primaryBtn:disabled { background-color: %s;"
    " color: %s; border-color: %s; }"
    "QDialog QPushButton#chipBtn { background-color: transparent;"
    " border: 1px solid %s; border-radius: %spx; color: %s; }"
    "QDialog QPushButton#chipBtn:hover { background-color: %s; }"
    "QDialog QLabel#cardHint { color: %s; }"
    "QDialog QComboBox { background-color: %s; color: %s;"
    " border: 1px solid %s; border-radius: %spx; padding: 6px 8px; }"
    "QDialog QComboBox:focus { border-color: %s; }"
    "QDialog QRadioButton { spacing: 8px; }"
    "QDialog QRadioButton::indicator { width: 18px; height: 18px;"
    " border-radius: 9px; background-color: %s;"
    " border: 1px solid %s; }"
    "QDialog QRadioButton::indicator:checked { background-color: %s;"
    " border: 2px solid %s; }"
    "QDialog QRadioButton::indicator:disabled { background-color: %s;"
    " border: 1px solid %s; }"
    "QDialog QProgressBar { background-color: %s;"
    " border: 1px solid %s; border-radius: 3px; height: 6px; }"
    "QDialog QProgressBar::chunk { background-color: %s;"
    " border-radius: 2px; }"
    "QDialog QScrollArea { background: transparent; border: none; }"
    % (
        DISPLAY_FONT_STACK, int(TYPE_TITLE), TEXT,
        ACCENT, ACCENT, BG,
        PRIMARY_WASH, PRIMARY_WASH_PRESSED,
        SURFACE_L1, TEXT_FAINT, LINE_SUBTLE,
        LINE_STRONG, RADIUS_MD, TEXT,
        SURFACE_L1,
        TEXT_MUTED,
        SURFACE_L1, TEXT, LINE_STRONG, RADIUS_MD,
        FOCUS_BORDER,
        INPUT_BG, LINE_STRONG,
        ACCENT, ACCENT,
        SURFACE_L1, LINE_SUBTLE,
        SURFACE_L1, LINE_SUBTLE,
        ACCENT,
    )
)

# P5 (D-ONBOARD): the first-run steps, in order — hello, sign in,
# voice. Each step maps to the one page visited in first-run; the
# step id is also the FirstRunProgress stage, so a reopened flow
# resumes at the first unfinished step. Phase 4: the first task
# is NOT a wizard step any more — the Done moment lives on Home
# (§2.6), and the guided first task's Done record is set only by
# a verified success there, never by wizard navigation. The
# wizard is 3 steps; "Step N of 3".
_FIRST_RUN_STEPS = (
    ("hello", "Say hello", "_hello_page"),
    ("signin", "Sign in", "_signin_page"),
    ("voice", "Voice", "_mic_page"),
)
_FIRST_RUN_STEP_IDS = tuple(s[0] for s in _FIRST_RUN_STEPS)


class _LazyFeatureCards:
    def __init__(self):
        self._cards = None

    def __get__(self, obj, objtype=None):
        if self._cards is None:
            self._cards = _feature_cards()
        return self._cards


class OnboardingDialog(PagesMixin, FlowMixin, HudDialog):
    # B6: the permissions page's "Open Settings → Permissions"
    # button asks the main window to show the Permissions page
    # (stack 4 — the same page the first-use mic ask opens).
    # The dialog accepts on that press, so the page is visible
    # instead of hidden behind the modal dialog.
    open_permissions_requested = Signal()
    # Round-3 OAuth build: the sign-in page's buttons run on worker
    # threads and report back on these signals, so the verdicts
    # land on the GUI thread — signin_completed for the connect
    # flow, signin_test_completed for the Test sign-in check.
    signin_completed = Signal(str, str)
    signin_test_completed = Signal(str, str)
    """First-run onboarding dialog (GUI split #13).

    Shell lives here; page builders live in
    onboarding_pages.PagesMixin, flow logic in
    onboarding_flow.FlowMixin.
    """

    FEATURE_CARDS = _LazyFeatureCards()

    # P5: the step table, also as a class attribute so the flow
    # mixin can read it without a circular import.
    _FIRST_RUN_STEPS = _FIRST_RUN_STEPS

    # P5: the Done page no longer names the brain — the one-line
    # Done moment is "You're all set — just talk", and brain
    # honesty lives on the sign-in status line and the Settings
    # brain-truth line. The old _BRAIN_LINES maps are deleted.

    # Phase 2 slice A: the stage map IS the wizard — hello,
    # sign-in, voice. (Phase 4: first task left the map — the
    # Done moment lives on Home now, §2.6.) The old 20-page map
    # is deleted:
    # its stages (interaction/brain/permissions/first_mission)
    # and its pages (profile, theme, browser/camera/screen/files/
    # home-devices asks, permissions summary, self-test, first
    # try) no longer exist as wizard steps; the deferred pages
    # still exist as built widgets for Settings / just-in-time
    # asks, but they belong to no step (_stage_of_page returns
    # None for them). Each step lists its constituent page
    # builders — the contract with slice B, which builds them.
    # Navigation walks _page_order, not this map: Step 1 is one
    # screen (D-INST-04), the composed _hello_page, built from
    # the three hello builders below; Step 3's visited screen is
    # the mic page, the voice page is its second builder. The
    # map drives _step_of_page / _first_page_of_step and the
    # choice-only stage bookkeeping, so every builder named here
    # must exist on the dialog.
    _STAGE_PAGES = {
        "hello": ("_language_page", "_welcome_page", "_name_page"),
        "signin": ("_choice_page", "_signin_page"),
        "voice": ("_mic_page", "_voice_page"),
    }

    def __init__(self, parent=None, choice_only: bool = False,
                 initial_choice: str | None = None):
        # P5: HudDialog owns the chrome — title, modal, margins,
        # base sheet — so the title goes to super() and there is
        # no setWindowTitle / setStyleSheet(PREMIUM_STYLE) here.
        super().__init__(
            parent, title=f"Welcome to {config.assistant_name}")
        # v5.25: choice_only mode — the dialog IS the brain choice
        # (choice → key/setup as they apply → done), for installs
        # that onboarded before the choice existed and for the
        # Settings "Compare all three brain options" button. The
        # welcome/mic/voice pages are built but never visited.
        self.choice_only = choice_only is True
        self._initial_choice = initial_choice
        # UX-safe batch: no more unconditional fixed size. The
        # dialog is resizable, its pages scroll when the dialog is
        # smaller than their content (see the scroll wrap below),
        # and the initial size is constrained to the available
        # work area so it never opens taller than the display. A
        # modest minimum keeps it usable; choice cards and flow
        # are untouched.
        self.setMinimumSize(420, 300)
        try:
            _screen = QGuiApplication.primaryScreen()
            _avail = (_screen.availableGeometry()
                      if _screen is not None else None)
        except Exception:  # noqa: BLE001 — headless fallback below
            _avail = None
        if _avail is not None:
            self.resize(min(780, max(420, _avail.width() - 40)),
                        min(560, max(300, _avail.height() - 40)))
        else:
            self.resize(780, 560)
        load_bundled_fonts()  # v3.0: bundled fonts (Sora / Orbitron /
        # Share Tech Mono — Inter was removed), as in the main window
        # P5: HudDialog's sheet is already on the dialog (set by
        # super().__init__); append only the page-widget rules it
        # does not cover — never a second dialog style.
        self.setStyleSheet(self.styleSheet() + _ONBOARDING_PAGE_STYLE)
        self.setModal(True)

        root = self.content_layout()

        self._feature_index = 0
        # v5.23: the pending brain choice — None until a card is
        # clicked; persisted only at Finish (see _persist_brain_choice).
        self.brain_choice: str | None = None
        if not choice_only:
            # Phase 18 §6a (D-FIRST-2): the first-run cut has no
            # choice page — the default brain is "both" (cloud
            # when signed in, this PC when not), so the sign-in
            # page applies and a skipped sign-in falls back to
            # local, never to a dead end. The choice itself is
            # still offered any time in Settings ("Compare all
            # three brain options"). A stored choice from an
            # earlier partial run or a re-run wins over the
            # default — resuming or re-running setup must never
            # silently replace a local/cloud pick with "both".
            self.brain_choice = "both"
            try:
                _stored = _qsettings_get("setup/brain_choice")
                if isinstance(_stored, str) and _stored.strip(
                        ).lower() in ("local", "cloud", "both"):
                    self.brain_choice = _stored.strip().lower()
            except Exception:  # noqa: BLE001 — the default stands
                pass
        self.choice_cards: dict[str, _ChoiceCard] = {}
        self._card_markers: dict[str, QLabel] = {}
        self._download_consent = False
        self._hello_answers_saved = False
        self._session_language_prior = (
            str(getattr(config, "preferred_language", "en-gb")
                or "en-gb"),
            str(getattr(config, "kokoro_voice", "") or ""))
        self._downloads_kicked = False
        self._download_deferred = False
        self._download_metered_deferred = False
        self._google_release_state = google_release_state()
        self._google_signin_available = bool(
            google_signin_gate(self._google_release_state)[
                "available"])
        # P5: the sign-in page no longer double-presses Continue
        # — a visible "Continue without signing in" button replaces
        # the warn-then-advance dance, so the warn flag is deleted.
        # v5.49 (programme item 34 completion): the pending tool-
        # profile choice — starts at the configured profile (a
        # fresh install's new default, "desktop"), persisted only
        # at Finish (see _persist_profile_choice). Skip records
        # nothing, so a skipped first run keeps the desktop
        # default exactly as shipped.
        self.profile_choice: str = self._current_profile()
        self.profile_cards: dict[str, _ChoiceCard] = {}
        self._profile_markers: dict[str, QLabel] = {}
        # Round-3 wizard expansion: the pending theme pick —
        # starts at the stored theme (Cyan on a fresh install),
        # persisted only at Finish like the profile pick.
        try:
            from voice_assistant.core.gui_facade import (
                migrate_theme_name as _mig_theme)
            from voice_assistant.core.gui_facade import qsettings_get

            self.theme_choice = _mig_theme(str(
                qsettings_get("theme") or "Cyan"))
        except Exception:  # noqa: BLE001 — Cyan is the safe read
            self.theme_choice = "Cyan"
        self.theme_cards: dict[str, object] = {}
        self._theme_markers: dict[str, QLabel] = {}
        # Round-3 wizard expansion: the pending name pick and
        # the guided first try's result line for the Done page.
        self._pending_name = ""
        self._first_try_line = ""
        # Phase G: resumable progress. (P5: the advanced detour
        # is deleted with its button — no _detour/_return_page.)
        # P5: first-run progress is keyed by the three steps
        # (hello/signin/voice); choice_only keeps the
        # legacy stage keys (interaction/brain/permissions/
        # first_mission) because its flow still walks those pages.
        # Phase 2 slice A: the step keys are registered in the
        # QSettings spec (core/config_spec.py) — without those
        # rows no step ever persisted and resume always restarted
        # at hello. The legacy firstrun/stage/* keys a first-run
        # left behind are orphaned — a resumed first run reads
        # the step keys.
        self._progress = FirstRunProgress(
            _QSettingsStore(qsettings_store()),
            stages=(_FIRST_RUN_STEP_IDS if not choice_only
                    else FIRST_RUN_STAGES))
        # Rethink Build 6 (§6.9): grants made during THIS walk,
        # pid -> "durable" | "session". The permissions page reads
        # it for Take back; a grant from before this walk (a
        # resumed wizard) is never in here, so its row never
        # offers to take it back.
        self._walk_grants: dict[str, str] = {}
        # D12 safe default: a fresh install (no stored sounds key)
        # starts silent until the permissions stage opts in. An
        # existing install's stored value is never touched here.
        try:
            if not qsettings_contains("sounds_enabled"):
                qsettings_set("sounds_enabled", False)
        except Exception:  # noqa: BLE001 — the checkbox still asks
            pass

        # Pages are ALL built once, in flow order; navigation walks
        # the applicable subset for the pending choice (the key page
        # applies only to cloud/both, Setting up only to local/both
        # with an incomplete pack). _sync_nav/_next/_back key off
        # widget identity, never raw indexes.
        self.pages = QStackedWidget()
        # Phase 2 slice A: the build order IS the flow order —
        # language, welcome, mic (+ voice pick + spoken test),
        # name, hello (Step 1, one screen), voice, choice,
        # sign-in, setup (only while the pack is incomplete),
        # done. Only the kept builders are built (slice B deleted
        # the rest per the §1.6 disposition — profile, theme,
        # Google services, the permission asks, the permissions
        # summary, self-test, first try); the deleted pages are
        # None sentinels below, so the flow's identity checks
        # (`current is self._profile_page`, the choice_only
        # exclusion list) stay crash-proof instead of raising
        # AttributeError on a page that no longer exists.
        self._language_page = self._page_language()
        self.pages.addWidget(self._language_page)
        self._welcome_page = self._page_welcome()
        self.pages.addWidget(self._welcome_page)
        self._mic_page = self._page_mic()
        self.pages.addWidget(self._mic_page)
        self._name_page = self._page_name()
        self.pages.addWidget(self._name_page)
        # P5 (D-ONBOARD): the hello page — step 1 — reuses the
        # language picker and name field (built after them, so
        # its controls win the shared attributes).
        self._hello_page = self._page_hello()
        self.pages.addWidget(self._hello_page)
        self._voice_page = self._page_voice()
        self.pages.addWidget(self._voice_page)
        self._choice_page = self._page_choice()
        self.pages.addWidget(self._choice_page)
        self._signin_page = self._page_signin()
        self.pages.addWidget(self._signin_page)
        # The Setting up page exists only while the pack is
        # incomplete (pure pack state — the choice hasn't persisted
        # yet at build time, so no engine check belongs here).
        self._setup_page = None
        if self._pack_incomplete():
            self._setup_page = self._page_setup()
            self.pages.addWidget(self._setup_page)
        # Mac Phase 7, Group B — the Mac first-run guide page:
        # darwin only. On any other platform the page is None and
        # is never built or visited — the Windows flow is
        # byte-identical (no page, no stage change).
        self._mac_first_run_page = None
        if sys.platform == "darwin":
            self._mac_first_run_page = self._page_mac_first_run()
            self.pages.addWidget(self._mac_first_run_page)
        # Phase 2 slice A: builders deleted by slice B per the
        # §1.6 disposition — profile → auto-filled / Settings
        # (D-INST-07); theme → Settings → Appearance; Google
        # services → merged into the sign-in page (one consent);
        # browser / camera / screen / files → just-in-time via
        # _page_ask; home devices → cut, capability does not
        # exist; permissions summary → Settings → Privacy;
        # self-test → folded into Step 3 (mic page); first try
        # (reminder form) → cut, replaced by the Step 4 guided
        # voice task on Home. None sentinels, never built.
        self._profile_page = None
        self._google_page = None
        self._theme_page = None
        self._browser_page = None
        self._camera_page = None
        self._screen_page = None
        self._files_page = None
        self._home_devices_page = None
        self._permissions_page = None
        self._selftest_page = None
        self._first_try_page = None
        # Phase 4: the Done page is removed — the Done moment
        # lives on Home now (§2.6), not in the wizard. None
        # sentinel like the other deleted pages, so the flow's
        # identity checks stay crash-proof.
        self._done_page = None
        self._page_order = [self.pages.widget(i)
                            for i in range(self.pages.count())]
        if not choice_only:
            # P5 (D-ONBOARD): the first-run 3-step cut — hello,
            # sign-in, voice (mic + voice pick), in the
            # installer plan's C1 order. This reorders the
            # navigation order only (the stack order is untouched);
            # _next/_back and _applicable_pages walk this list.
            # Mac catch-up M4 (F-7): on darwin the Mac first-run
            # guide rejoins the cut after the voice step — it is
            # the permissions-stage page the P5 cut dropped, and
            # a first-run Mac user must read it before the system
            # prompts fire. The walk is hello → sign-in →
            # voice → Mac guide and nothing else.
            # Installer Phase 4: the Done page left the wizard
            # (the Done moment lives on Home now) and the
            # browser page is a deleted None sentinel, so
            # neither goes in the order — a None entry would
            # break the walk.
            if self._mac_first_run_page is not None:
                self._page_order = [self._hello_page, self._signin_page,
                                    self._mic_page,
                                    self._mac_first_run_page]
            else:
                self._page_order = [self._hello_page, self._signin_page,
                                    self._mic_page]
        # Round-3 OAuth build: the sign-in page's buttons report
        # their verdicts here (see _on_signin_completed and
        # _on_signin_test_completed in onboarding_pages). The
        # Google-services page is deleted (merged into sign-in),
        # so its google_services_completed signal and handler are
        # deleted with it — nothing emits that signal any more.
        self.signin_completed.connect(self._on_signin_completed)
        self.signin_test_completed.connect(self._on_signin_test_completed)
        # P5: the INITIALIZING step rail is gone — first-run shows
        # real progress instead: "Step N of 3 — <title>", a thin
        # bar, and an honest time. The rail labels and stage
        # colours are deleted; _sync_nav drives these three.
        self._step_label = QLabel("")
        self._step_label.setStyleSheet(
            f"color: {TEXT_MUTED}; font-size: {TYPE_CAPTION}px;"
            " background: transparent; border: none;")
        root.addWidget(self._step_label)
        self._step_bar = QProgressBar()
        self._step_bar.setAccessibleName("Setup step progress")
        self._step_bar.setRange(0, len(_FIRST_RUN_STEPS))
        self._step_bar.setValue(0)
        self._step_bar.setTextVisible(False)
        root.addWidget(self._step_bar)
        if self._setup_page is not None:
            _step_time_text = (
                "Setup itself takes a few minutes. Continuing "
                "also starts a one-time background "
                "download of " + self._pack_size_text() + ". It "
                "can take longer on a slow connection, and you "
                "can pause it or download later instead.")
        else:
            _step_time_text = "Setup itself takes a few minutes."
        self._step_time = QLabel(_step_time_text)
        self._step_time.setObjectName("muted")
        self._step_time.setWordWrap(True)
        root.addWidget(self._step_time)
        # UX-safe batch: pages scroll inside the dialog (the rail
        # and nav row below stay fixed, so Back/Continue never
        # scroll away). The stacked pages themselves are untouched.
        self._pages_scroll = QScrollArea()
        self._pages_scroll.setWidgetResizable(True)
        self._pages_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._pages_scroll.setWidget(self.pages)
        # Phase G: QScrollArea.setWidget forces autoFillBackground
        # True on its widget, so the stacked pages would paint
        # their palette Window (light) and wash out the dialog's
        # light text. Reset it AFTER setWidget, so the dialog's
        # dark surface shows through the pages.
        self.pages.setAutoFillBackground(False)
        root.addWidget(self._pages_scroll, stretch=1)

        # Field-check #10: Skip keeps the answers already given
        # (ask taps write on tap) — the hint must say so, not
        # imply nothing was recorded. The brain, language, voice,
        # profile, theme and name picks stage until Finish, so
        # they are the exception the hint names. Choice-only has
        # no ask pages, so its hint says nothing is kept.
        if self.choice_only:
            nav_hint = QLabel(
                "Every step is optional — Not now exits without "
                "saving your brain choice. Only the brain choice "
                "gates Continue.")
        else:
            # P5: no brain-choice page in first-run, so the gate
            # sentence is dropped — nothing here gates Continue.
            nav_hint = QLabel(
                "Every step is optional — Continue moves ahead. "
                "Skip setup exits and keeps the answers you already "
                "gave; your voice pick is only saved when you "
                "Finish.")
        nav_hint.setObjectName("muted")
        nav_hint.setWordWrap(True)
        root.addWidget(nav_hint)

        # E-F302 option D (user ruling 2026-11-20): the "You can
        # switch any time" note lives in the dialog chrome, not
        # inside the scrolling card pages — on the choice/profile
        # pages it sat below the fold, so the reassurance was
        # invisible exactly where it matters. It shows only on
        # those two pages (see _sync_nav); the pages themselves
        # still scroll by design.
        self._switch_note = QLabel(
            "You can switch any time in Settings — "
            "nothing here is locked in.")
        self._switch_note.setObjectName("muted")
        self._switch_note.setWordWrap(True)
        self._switch_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._switch_note.setStyleSheet(
            "background: transparent; border: none;")
        self._switch_note.setVisible(False)
        root.addWidget(self._switch_note)

        # P5: the brain-choice gate explains itself — this note
        # shows only on the choice page with no choice yet (see
        # _sync_nav); the Continue button is never silently dead.
        self._gate_note = QLabel(
            "Pick a brain to continue — you can switch any time "
            "in Settings.")
        self._gate_note.setObjectName("muted")
        self._gate_note.setWordWrap(True)
        self._gate_note.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._gate_note.setStyleSheet(
            "background: transparent; border: none;")
        self._gate_note.setVisible(False)
        root.addWidget(self._gate_note)

        nav = QHBoxLayout()
        self.btn_skip = QPushButton("Skip setup")
        self.btn_skip.setObjectName("chipBtn")
        # Phase 2 slice A (§2.5.5): Skip is not reject() — it is
        # the explicit Skip-with-record (see FlowMixin
        # ._on_skip_setup): the brain choice is kept, the run is
        # marked skipped, and the shell sets onboarded on that
        # path. A window-X close never comes through here.
        self.btn_skip.clicked.connect(self._on_skip_setup)
        self.btn_back = QPushButton("Back")
        self.btn_back.setObjectName("chipBtn")
        self.btn_back.clicked.connect(self._back)
        self.btn_next = QPushButton("Continue")
        # P5 (§4.6): the primary action is HudDialog's filled
        # accent button, not the old outlined #primaryBtn.
        self.btn_next.setObjectName("hudDefaultBtn")
        self.btn_next.setMinimumHeight(34)  # v5.54 (DPI rule): floor, not a freeze — the label may grow with font metrics
        self.btn_next.clicked.connect(self._next)
        nav.addWidget(self.btn_skip)
        nav.addStretch()
        nav.addWidget(self.btn_back)
        nav.addWidget(self.btn_next)
        root.addLayout(nav)

        # P5: the "Advanced setup" button is DELETED — it was
        # hidden (setVisible(False)) with an unreachable handler
        # and an empty detour behind it. A dead button is worse
        # than no button; the deferred pages are reached from
        # Settings, not from first-run.
        # Round-3 wizard expansion: the nav chrome follows the
        # session language (see _apply_wizard_language).
        self._apply_wizard_language()

        self._mic_timer = QTimer(self)
        self._mic_timer.timeout.connect(self._update_mic_level)
        self._setup_timer = QTimer(self)
        self._setup_timer.timeout.connect(self._refresh_setup_page)
        self._feature_timer = QTimer(self)
        self._feature_timer.setInterval(4000)
        self._feature_timer.timeout.connect(self._advance_feature_card)
        if self.choice_only:
            self.btn_skip.setText(self._wizard_chrome("not_now"))
            self.pages.setCurrentWidget(self._choice_page)
            _initial = self._initial_choice.strip().lower() \
                if isinstance(self._initial_choice, str) else ""
            if _initial in ("local", "cloud", "both"):
                self._select_choice(_initial)
        elif not choice_only:
            self._back_pressed = False
            self._resume_done_steps = frozenset(
                step for step in _FIRST_RUN_STEP_IDS
                if self._progress.state(step) in ("done", "skipped"))
            target = None
            for step in _FIRST_RUN_STEP_IDS:
                if step in self._resume_done_steps:
                    continue
                target = self._first_page_of_step(step)
                if target is not None:
                    break
            if target is None:
                applicable = self._applicable_pages()
                target = applicable[-1] if applicable else None
            self._resume_landing_page = target or self._hello_page
            self.pages.setCurrentWidget(self._resume_landing_page)
            # Phase 18 §6c (D-PC-1): measure this PC on a worker
            # thread while the user reads the hello screen.
            self._start_machine_profile_measurement()
        self._sync_nav()
    def _title_block(self, title: str, body: str) -> QWidget:
        box = QWidget()
        layout = QVBoxLayout(box)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        t = QLabel(title)
        t.setTextFormat(Qt.TextFormat.PlainText)
        t.setObjectName("pageTitle")
        b = QLabel(body)
        b.setTextFormat(Qt.TextFormat.PlainText)
        b.setObjectName("muted")
        b.setWordWrap(True)
        layout.addWidget(t)
        layout.addWidget(b)
        return box
    def eventFilter(self, obj, event):  # noqa: N802 (Qt naming)
        radios = getattr(self, "_brain_row_radios", None)
        if radios and event.type() == QEvent.Type.MouseButtonPress:
            rb = radios.get(obj)
            if rb is not None:
                rb.setChecked(True)
                return True
        return super().eventFilter(obj, event)
    def selected_choice(self) -> str | None:
        """The pending brain choice: "local" | "cloud" | "both",
        or None until the user clicks a card."""
        return self.brain_choice
    def _select_choice(self, choice: str):
        if choice not in ("local", "cloud", "both"):
            return
        self.brain_choice = choice
        for name, card in self.choice_cards.items():
            card.set_selected(name == choice)
            marker = self._card_markers.get(name)
            if marker is not None:
                marker.setVisible(name == choice)
        self._sync_nav()
    @staticmethod
    def _pack_size_text() -> str:
        try:
            from voice_assistant.core.gui_facade import local_assets

            eff = local_assets.effective_model()
            tier = local_assets.MODEL_TIERS.get(eff.get("tier") or "")
            gb = float(tier["gb"]) if isinstance(tier, dict) else 0
            if tier and gb == gb and 0 < gb <= 100:
                return (
                    "about %g GB for the on-PC brain, plus "
                    "smaller ears and voice downloads" % gb)
        except Exception:
            pass
        return "a few GB for the on-PC brain, plus smaller ears and voice downloads"

    @staticmethod
    def _current_profile() -> str:
        """The configured tool profile, normalised by
        core/funnel/tool_profiles (an unknown stored value resolves to
        the default — "desktop" for a fresh install)."""
        try:
            from voice_assistant.core.gui_facade import (
                current_profile_name,
            )

            return current_profile_name(config)
        except Exception:  # noqa: BLE001 — onboarding never breaks
            return "desktop"
    def selected_profile(self) -> str:
        """The pending tool-profile choice (v5.49, programme
        item 34 completion): "desktop" | "assistant" | "full"."""
        return self.profile_choice
    def _wizard_chrome(self, key: str) -> str:
        """One wizard-chrome string in the session language
        (round-3 wizard expansion): the language the user picked
        on the first page — the stored home language before any
        pick — English on any miss. Page titles and bodies stay
        English (full localization is an owed follow-up)."""
        try:
            from voice_assistant.core.gui_facade import (
                wizard_strings as _ws)

            return _ws.chrome(
                str(getattr(config, "preferred_language", "en-gb")
                    or "en-gb"), key)
        except Exception:  # noqa: BLE001 — English is the fallback
            return {
                "continue": "Continue", "back": "Back",
                "skip": "Skip setup", "finish": "Finish",
                "not_now": "Not now", "advanced": "Advanced setup",
                "stage_interaction": "Interaction",
                "stage_brain": "Brain",
                "stage_permissions": "Permissions",
                "stage_first_mission": "First mission",
                "hello": "Hello",
                "sample": ("Hello, I'm VYUK — your voice assistant. "
                           "I can help with your day, your files, "
                           "and your computer."),
            }.get(key, "")

    def _apply_wizard_language(self) -> None:
        """Re-label the dialog chrome in the session language:
        the nav buttons. Called at build and on every language
        pick. _sync_nav owns the Continue/Finish switch on the
        Next button; it reads the same table (see
        onboarding_flow._sync_nav). The old stage-rail titles
        are gone with the rail (P5)."""
        try:
            self.btn_skip.setText(self._wizard_chrome("skip"))
            self.btn_back.setText(self._wizard_chrome("back"))
            self.btn_next.setText(self._wizard_chrome("continue"))
        except Exception:  # noqa: BLE001 — labels are a nicety
            pass

    def _step_of_page(self, page: QWidget) -> str | None:
        """Phase 2 slice A: which first-run step a page belongs
        to, resolved through _STAGE_PAGES — so every constituent
        builder (welcome, name, choice, voice) maps to its step,
        not just the step's visited screen. Two pages are not in
        the map: _hello_page is Step 1's one screen (D-INST-04),
        composed from the three hello builders, so it maps to
        "hello"; the Setting up page is download status, not a
        wizard page (D-INST-05), and rides the sign-in step's
        progress. Anything else (deferred pages) is None.
        Mac catch-up M4 (F-7): the darwin-only Mac guide is an
        interstitial inside the voice step — it follows the mic
        page, so the step chrome reads "Step 3 of 3 — Voice"
        while it shows instead of freezing on the previous step.
        Merge #7: a None page belongs to no step. Off darwin
        _mac_first_run_page is None, and the deferred pages are
        None sentinels too — without this guard `None is None`
        would map every deleted/deferred page to "voice"."""
        if page is None:
            return None
        for step, attrs in self._STAGE_PAGES.items():
            for attr in attrs:
                if getattr(self, attr, None) is page:
                    return step
        if page is getattr(self, "_hello_page", None):
            return "hello"
        if page is getattr(self, "_setup_page", None):
            return "signin"
        if getattr(self, "_mac_first_run_page", None) is page:
            return "voice"
        return None

    def _first_page_of_step(self, step: str) -> QWidget | None:
        """Phase 2 slice A: the first page of a first-run step —
        the page a resumed run lands on. D-INST-04: Step 1 is one
        screen, so "hello" lands on the composed _hello_page,
        not the language page. Otherwise the first builder in
        _STAGE_PAGES that applies for the pending choice (the
        sign-in page applies only to cloud/both, so a local
        resume falls through to None and the caller falls back
        to hello — a resume never lands on a deferred page)."""
        if step == "hello":
            hello = getattr(self, "_hello_page", None)
            if hello is not None:
                return hello
        for attr in self._STAGE_PAGES.get(step, ()):
            page = getattr(self, attr, None)
            if page is not None and self._page_applies(page):
                return page
        return None

    def _select_profile(self, profile: str):
        if profile not in ("assistant", "desktop", "full"):
            return
        self.profile_choice = profile
        for name, card in self.profile_cards.items():
            card.set_selected(name == profile)
            marker = self._profile_markers.get(name)
            if marker is not None:
                marker.setVisible(name == profile)

    def _select_theme(self, theme_name: str):
        """Round-3 wizard expansion: stage a theme pick — the
        same shape as _select_profile (pending choice, persisted
        only at Finish). An unknown name is ignored, so a stale
        stored theme can never break the picker."""
        try:
            from voice_assistant.core.gui_facade import (
                migrate_theme_name as _mig_theme)

            theme_name = _mig_theme(str(theme_name))
        except Exception:  # noqa: BLE001 — the raw name stands
            pass
        cards = getattr(self, "theme_cards", {}) or {}
        if not isinstance(theme_name, str) \
                or not theme_name.strip() or len(theme_name) > 80 \
                or any(not ch.isprintable() for ch in theme_name):
            return
        if cards and theme_name not in cards:
            return
        self.theme_choice = theme_name
        for name, card in cards.items():
            card.set_selected(name == theme_name)
            marker = self._theme_markers.get(name)
            if marker is not None:
                marker.setVisible(name == theme_name)
