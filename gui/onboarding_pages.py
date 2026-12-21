"""Onboarding pages mixin (split from gui/onboarding.py, GUI split #13 batch 1, move only).

Page builders, card/row helpers, and page-content updaters for the
first-run dialog. Composed into OnboardingDialog by gui/onboarding.py.
"""

import contextlib
import datetime
import os
import threading

from PySide6.QtCore import QDir, QEvent, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from voice_assistant.core.gui_facade import audio_manager
from voice_assistant.core.gui_facade import config
from voice_assistant.core.gui_facade import first_run_asks
from voice_assistant.core.gui_facade import permission_grants
from voice_assistant.core.gui_facade import (
    qsettings_contains,
    qsettings_get,
    qsettings_remove_noted,
    qsettings_set_noted,
)
from voice_assistant.core.gui_facade import LANGUAGES, set_preferred_language
from voice_assistant.core.gui_facade import google_release as _google_release
from voice_assistant.core.gui_facade import wizard_strings as _wizard_strings
from .plain_error import plain_error_text
from .style import (
    ACCENT,
    AMBER,
    BORDER,
    DANGER,
    GLASS,
    GLASS_HOVER,
    OK,
    PREMIUM_STYLE,
    PRIMARY_WASH,
    RADIUS_BTN,
    RADIUS_CARD,
    TEXT,
    TEXT_MUTED,
    TYPE_BODY,
    TYPE_CAPTION,
    TYPE_MICRO,
    load_bundled_fonts,
)
from .visualizer import OrbVisualizer
from .onboarding_widgets import _ChoiceCard, _MicSegments


GOOGLE_RELEASE_STATE = _google_release.GOOGLE_RELEASE_STATE
GOOGLE_RELEASE_STATES = _google_release.GOOGLE_RELEASE_STATES
GOOGLE_SUPPORT_EMAIL = "vyuk.support@gmail.com"


def _clean_echo(value, cap=300):
    if not isinstance(value, str):
        return ""
    cleaned = "".join(
        ch for ch in value
        if ch.isprintable()
        and ch not in "\u202a\u202b\u202c\u202d\u202e"
                      "\u2066\u2067\u2068\u2069\u200e\u200f"
                      "\u200b\u200c\u200d\ufeff")
    return " ".join(cleaned.split())[:cap].strip()

def _progress_by_stage(progress):
    if not isinstance(progress, dict):
        return {}
    stages = progress.get("stages")
    if not isinstance(stages, (list, tuple)):
        return {}
    out = {}
    for entry in stages[:16]:
        if not isinstance(entry, dict):
            continue
        stage = entry.get("stage")
        if stage in ("ears", "voice", "brain") and stage not in out:
            out[stage] = entry
    return out


def _bounded_bytes(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    if value != value or value in (float("inf"), float("-inf")):
        return 0
    return max(0, min(int(value), 10 ** 15))


def _bounded_pct(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return max(0, min(100, int(value)))


def google_release_state() -> str:
    """The Google publishing state this build ships in. The
    source of truth is core/google_release.py, so core expiry
    copy gates on the same state this page does; the constant
    there flips to "published" in the release that follows
    Google verification, and the environment override exists
    so the published and closed pages can be rehearsed before
    that release. An unknown value reads as the shipped state,
    never as a guess."""
    return _google_release.google_release_state()


def google_signin_gate(state=None) -> dict:
    """What the sign-in page may offer and must say, for one
    release state. Testing keeps sign-in open for approved test
    users and says so before the button is pressed, with how to
    be added and the weekly expiry Google imposes; published
    drops both notices; closed offers no consent at all."""
    state = str(state or google_release_state()).strip().lower()
    if state not in GOOGLE_RELEASE_STATES:
        state = GOOGLE_RELEASE_STATE
    testing = state == "testing"
    return {
        "state": state,
        "available": state in ("testing", "published"),
        "testing": testing,
        "beta_notice": (
            "Beta note: Google sign-in is open to approved test "
            "users only while VYUK is in Google's Testing stage. "
            "If Google refuses your account, email " +
            GOOGLE_SUPPORT_EMAIL + " from the Google account you "
            "want to use and ask to be added as a test user, "
            "then try again once you are added. You can also "
            "continue without signing in - the on-PC brain works "
            "without it."
            if testing else ""),
        "expiry_line": (
            "While VYUK is in Testing, Google expires the "
            "sign-in about every 7 days, so expect to sign in "
            "again roughly once a week. That weekly re-sign-in "
            "is expected while testing lasts, not a fault."
            if testing else ""),
    }


def onboarding_mic_state(permissions_model_fn=None,
                         platform_probe=None, device_reader=None):
    """The live microphone state for onboarding's permissions page.

    B6 — one source, one row. Reads the SAME state the
    Permissions page reads: gui.pf_permissions.permissions_model()
    with no overrides (the durable grants store + the B3
    platform probe + the device reader), and returns the
    microphone entry's own wording — state_line() (VYUK-side),
    os_state_line() (Windows-side), diagnosis (the three-way
    distinction: denied by you / denied by Windows / no usable
    device). Returns None when the model cannot be built at all:
    the page then falls back to the static explainer instead of
    breaking onboarding or inventing a state. Read-only: it
    never writes the grants store, never pops the first-use ask
    (that fires on the wizard's Microphone page — D8 — and at a
    human Connect), never flips anything (D8: Settings-only
    flips).
    """
    try:
        if permissions_model_fn is None:
            from .pf_permissions import permissions_model as _model
            permissions_model_fn = _model
        entries = permissions_model_fn(
            platform_probe=platform_probe,
            device_reader=device_reader)
    except Exception:  # noqa: BLE001 — no model, no live row
        return None
    try:
        entry = next(e for e in entries
                     if e.permission_id == "microphone")
    except Exception:  # noqa: BLE001 — no mic entry, no live row
        return None
    return {
        "state": entry.state,
        "os_state": entry.os_state,
        "vyuk_line": entry.state_line(),
        "os_line": entry.os_state_line(),
        "diagnosis": entry.diagnosis or "",
    }


def _pick_folder(parent) -> str:
    """The folder picker for the wizard's Files ask — a module
    function so tests can patch it without opening a dialog.
    Returns "" when the picker is cancelled or fails; a cancel
    is a skip, never a grant."""
    # P9: the folder picker is an in-theme preamble now, not a
    # bare native dialog. Same contract: "" on cancel/failure.
    try:
        from .design_system.dialogs import HudDialog

        return HudDialog.pick_folder(
            parent, "Choose a folder for VYUK",
            "Choose a folder VYUK may read files from. Nothing "
            "is copied or changed — VYUK only reads what you ask "
            "it about.",
            initial=QDir.homePath())
    except Exception:  # noqa: BLE001 — a failed picker is a skip
        return ""


# Mac Phase 7, Group B — the Mac first-run guide text.
#
# The plain-words lines the darwin-only onboarding page shows
# BEFORE the macOS prompts appear (the Phase 6 owed item — the
# prompts themselves still fire at first use via
# core/macos_permissions.ensure_permission; this text triggers
# nothing, it only explains). The three permission lines come
# from macos_permissions.explain_permission() verbatim when that
# import works, so the guide and the first-use prompts can never
# disagree about what macOS will ask; the fallbacks are the same
# words, for a build where the import fails. No jargon
# (core/firstopen_optin.JARGON_TERMS): "screenshot" and "grant"
# are banned words, so the lines say "read your screen" and
# "permission".
_MAC_FIRST_RUN_TCC_KEYS = ("microphone", "screen_recording",
                          "accessibility")

_MAC_FIRST_RUN_FALLBACK = {
    "microphone": (
        "VYUK needs Microphone to hear spoken commands. macOS "
        "blocks apps from doing that until you allow it, so it "
        "will ask once — click Allow. You can change it later "
        "in System Settings → Privacy & Security → "
        "Microphone → VYUK."),
    "screen_recording": (
        "VYUK needs Screen Recording to read the screen to "
        "answer questions about it and click what you name. "
        "macOS blocks apps from doing that until you allow "
        "it, so it will ask once — click Allow. You can "
        "change it later in System Settings → Privacy & "
        "Security → Screen Recording → VYUK."),
    "accessibility": (
        "VYUK needs Accessibility to drive the keyboard, "
        "mouse and windows by voice. macOS blocks apps from "
        "doing that until you allow it, so it will ask once "
        "— click Allow. You can change it later in System "
        "Settings → Privacy & Security → Accessibility → "
        "VYUK."),
}


def mac_first_run_guide_lines() -> list[str]:
    """The Mac first-run guide lines, in display order: the
    Gatekeeper note first (what already happened at launch),
    then one plain-words line per macOS permission, then the
    firewall prompt. Pure text, no Qt — the onboarding page
    renders these, and tests read them without a dialog."""
    lines = [
        "If your Mac blocked VYUK at first launch, that was "
        "Gatekeeper: VYUK for Mac is not notarized, because "
        "notarization costs $99/year and VYUK is free. You got "
        "through it with Open Anyway — from here on, VYUK opens "
        "normally.",
    ]
    try:
        from voice_assistant.core.macos_permissions import (
            explain_permission as _explain)
    except Exception:  # noqa: BLE001 — fallback lines below
        _explain = None
    for key in _MAC_FIRST_RUN_TCC_KEYS:
        if _explain is not None:
            try:
                lines.append(_explain(key))
                continue
            except Exception:  # noqa: BLE001 — fallback line
                pass
        lines.append(_MAC_FIRST_RUN_FALLBACK[key])
    lines.append(
        "Your Mac may also ask once whether VYUK can accept "
        "incoming network connections — that is for your phone "
        "to work as a remote for VYUK over your home network. "
        "Click Allow, or the phone remote will not work; you can "
        "change it later in System Settings → Network → "
        "Firewall.")
    return lines


class PagesMixin:
    """Page builders for OnboardingDialog (GUI split #13 batch 1)."""

    # Phase 2 (installer-wizard plan §1.6 disposition, executed here):
    # KEPT as wizard pages: _page_language, _page_welcome, _page_hello
    # (Step 1), _page_choice, _page_signin (Step 2, Google services
    # merged in), _page_mic (Step 3, incl. voice picker + first spoken
    # test), _page_voice (Step 3 pointer), _page_setup (non-blocking
    # status only). _page_done is REMOVED (Phase 4): the Done moment
    # lives on Home (first_task_done_card, gui/window_home_hud.py),
    # not in the wizard. _page_ask stays as a reusable just-in-time
    # helper, not a wizard page.
    # CUT from the wizard (builders deleted, new homes):
    # tool profile -> auto-filled / Settings (D-INST-07); theme ->
    # Settings -> Appearance; home city -> Settings ->
    # Privacy/region; browser / camera / screen / files ->
    # just-in-time via _page_ask; home devices -> cut entirely,
    # capability does not exist; permissions summary + Take back ->
    # Settings -> Privacy (slice C); self-test -> folded into Step 3,
    # diagnostics in Doctor/Diagnostics (selftest_checks untouched);
    # first try (reminder form) -> cut, replaced by the Step 4 guided
    # voice task on Home (Phase 4). The Done record is set on task
    # success, never here.

    def _page_welcome(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        orb = OrbVisualizer()
        orb.setMinimumSize(170, 170)
        # E-F301: the orb's shared sizeHint is 320x320 (the Home
        # hero's hint, gui/visualizer_paint.py) — uncapped it
        # pushes the "Meet VYUK" title below the scroll viewport's
        # fold at the default 780x560 dialog (sliced mid-glyph),
        # and entirely off-screen at 760 wide, where the nav hint
        # wraps taller and the viewport shrinks to 304. Cap this
        # instance at 224: 224 + spacing + title block (68) = 298
        # fits the 336 viewport at 780 and the 304 viewport at
        # 760, title and body both above the fold. A maximum, not
        # a fixed size, so the orb can still shrink on a smaller
        # resized dialog. The Home hero orb is a separate instance,
        # untouched.
        orb.setMaximumSize(224, 224)
        orb.set_state("IDLE")
        layout.addWidget(orb, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._title_block(
            f"Meet {config.assistant_name}",
            "A calm voice assistant that listens, remembers, and gets things "
            "done - right from your desktop. Setup itself takes "
            "a few minutes; the one-time download is "
            + self._pack_size_text() + "."))
        layout.addStretch()
        return page

    @staticmethod
    def _choice_row(glyph: str, color: str, text: str,
                    dim: bool = False) -> QLabel:
        lbl = QLabel(
            f'<span style="color:{color};">{glyph}</span>&nbsp; {text}')
        lbl.setWordWrap(True)
        style = (f"font-size: {TYPE_CAPTION}px; background: transparent;"
                 " border: none;")
        if dim:
            style += f" color: {TEXT_MUTED};"
        lbl.setStyleSheet(style)
        return lbl

    @staticmethod
    def _pill_row(recommended: bool) -> QHBoxLayout:
        """The RECOMMENDED pill row, present on EVERY card.

        Wizard polish: the pill itself shows only on the
        recommended card; the other cards carry the same row
        with a blank pill of the same font and padding, so
        every card's tagline starts at the same y — a
        side-by-side comparison with staggered taglines reads
        as sloppy. The blank pill is transparent text on a
        transparent fill (never visible, never focusable) and
        its height is identical to the real pill by
        construction: same font-size, weight, letter-spacing,
        padding — and the same 2px border-width (transparent,
        so nothing draws; see the note below)."""
        row = QHBoxLayout()
        pill = QLabel("RECOMMENDED" if recommended else "")
        if recommended:
            pill.setStyleSheet(
                f"background: {PRIMARY_WASH}; color: {TEXT};"
                f" border-radius: {RADIUS_BTN}px; padding: 2px 8px;"
                f" font-size: {TYPE_MICRO}px; font-weight: 700;"
                " letter-spacing: 1px;")
        else:
            # QLabel IS a QFrame subclass, so the card's own
            # `QFrame { border: 2px solid ... }` rule matches this
            # label too: without an explicit border it inherits
            # the 2px outline (a visible empty box) — and, worse,
            # its height then depends on that border. A 2px
            # TRANSPARENT border keeps the box model identical to
            # the real pill (same height, taglines aligned) with
            # nothing drawn. `border: none` was tried first: it
            # removed the box but shrank the row by 4 px, which
            # put the taglines 4 px out of line again.
            pill.setStyleSheet(
                "background: transparent; color: transparent;"
                " border: 2px solid transparent;"
                f" border-radius: {RADIUS_BTN}px; padding: 2px 8px;"
                f" font-size: {TYPE_MICRO}px; font-weight: 700;"
                " letter-spacing: 1px;")
        row.addWidget(pill)
        row.addStretch()
        return row

    def _choice_card(self, choice: str, title: str, tagline: str,
                     pros: list, cons: list, footnote: str = None,
                     recommended: bool = False) -> _ChoiceCard:
        card = _ChoiceCard()
        lay = QVBoxLayout(card)
        # Tier 8 fix 0f: the choice cards were tightened (was
        # 10 px vertical margins, 3 px spacing) so the page
        # still fits its 530 px cap after Commercial Phase 1
        # added the free-allowance honesty copy to the cloud
        # card (a 4th con) and the both card (a longer bullet)
        # — +51 px of copy, all of it deliberate and kept. The
        # tightening recovers ~20 px; the copy, the pill rows
        # and the tagline alignment are untouched.
        lay.setContentsMargins(16, 6, 16, 6)
        lay.setSpacing(2)
        header = QHBoxLayout()
        t = QLabel(title)
        t.setStyleSheet(f"font-size: {TYPE_BODY}px; font-weight: 600;"
                        " background: transparent; border: none;")
        header.addWidget(t)
        header.addStretch()
        marker = QLabel("✓ Selected")
        marker.setStyleSheet(f"color: {OK}; font-size: {TYPE_CAPTION}px;"
                             " font-weight: 600; background: transparent;"
                             " border: none;")
        marker.setVisible(False)
        header.addWidget(marker)
        lay.addLayout(header)
        lay.addLayout(self._pill_row(recommended))
        tag = QLabel(tagline)
        tag.setObjectName("muted")
        tag.setWordWrap(True)
        tag.setStyleSheet(f"font-size: {TYPE_CAPTION}px;"
                          " background: transparent; border: none;")
        lay.addWidget(tag)
        for text in pros:
            lay.addWidget(self._choice_row("✓", OK, text))
        for text in cons:
            lay.addWidget(self._choice_row("—", AMBER, text, dim=True))
        if footnote:
            foot = QLabel(footnote)
            foot.setObjectName("muted")
            foot.setWordWrap(True)
            foot.setStyleSheet(f"font-size: {TYPE_CAPTION}px;"
                               " background: transparent; border: none;")
            lay.addWidget(foot)
        lay.addStretch()
        card.clicked.connect(lambda c=choice: self._select_choice(c))
        self.choice_cards[choice] = card
        self._card_markers[choice] = marker
        return card

    def _page_choice(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self._title_block(
            "Where should VYUK think?",
            "One decision, three honest options. The hands, eyes, "
            "memory and voice are the same either way — this only "
            "chooses where the brain lives."))
        cards = QHBoxLayout()
        cards.setSpacing(12)
        cards.addWidget(self._choice_card(
            "local", "On this PC", "The brain lives here, on this machine.",
            ["The brain works fully offline, forever",
             "What you say to the brain stays on this PC",
             "No key, no account, no cost",
             "Tools run on your PC; ones you ask to go online "
             "(mail, weather) still do",
             "Sized to this PC automatically (RAM-aware)"],
            [f"One-time download of {self._pack_size_text()}",
             "A compact on-device brain — capable, but the cloud's "
             "best is larger",
             "The first load takes a few minutes"]), stretch=1)
        cards.addWidget(self._choice_card(
            "cloud", "Cloud", "The brain lives at Google.",
            ["Google's Gemini Live — the sharpest mind",
             "The most natural, human-grade voice",
             "Starts in seconds — nothing to download",
             "Every tool still runs on your PC",
             "Sign in with Google — one tap, no key to copy"],
            ["Needs an internet connection",
             "Your voice is processed by Google (their terms apply)",
             "Needs a Google sign-in on the next step",
             "Shared, limited free allowance — not unlimited; "
             "the on-device brain takes over when it's used up"],
            footnote="Prefer Llama 3.3 70B? Groq is available in "
                     "Settings."), stretch=1)
        cards.addWidget(self._choice_card(
            "both", "Both", "Cloud first, on-PC as the safety net.",
            ["Everything in both options, in one choice",
             "Cloud thinks first — the on-PC brain takes over "
             "automatically if the cloud can't be reached, or "
             "when the free cloud allowance runs out for the day",
             "Works offline too, once the one-time download lands",
             "The download starts only after you choose, in the "
             "background"],
            ["Uses the one-time download and a Google sign-in",
             "Needs internet for the sharpest brain"],
            recommended=True), stretch=1)
        layout.addLayout(cards, stretch=1)
        # Phase 2 (§2.5 Step 2): the free cloud + on-PC "Both" card
        # is the pre-selected brain — first-run already stages
        # brain_choice="both" before this page is built, so Continue
        # is never silently disabled. This only mirrors the staged
        # choice onto the cards (the _select_profile shape — no
        # _sync_nav call: the nav buttons do not exist yet at build
        # time). A choice-only dialog with no choice yet leaves
        # every card unpicked and the gate stands.
        if self.brain_choice in ("local", "cloud", "both"):
            for _name, _card in self.choice_cards.items():
                _card.set_selected(_name == self.brain_choice)
                _marker = self._card_markers.get(_name)
                if _marker is not None:
                    _marker.setVisible(_name == self.brain_choice)
        # E-F302 option D: the switch note moved to the dialog
        # chrome (see _switch_note in onboarding.py) — it sat
        # below the fold at the bottom of this scrolling page.
        return page

    def _google_signin_is_available(self) -> bool:
        """True when the Google sign-in button may open a real
        consent. The dialog derives `_google_signin_available`
        from google_signin_gate() at build time: open in Testing
        (approved test users, with the beta and expiry notices on
        the page) and once published, shut only when the release
        state is closed. Unset reads True, so a page built before
        the flag exists behaves as the shipped Testing build."""
        return getattr(self, "_google_signin_available", True) is True

    def _refresh_signin_page(self):
        """Syncs the sign-in page with the stored sign-in: the
        status line, and which buttons are live. Read-only —
        showing the page never signs anyone in or out.
        Commercial Phase 0: the "Continue with Google" button
        is hidden when VYUK's sign-in codes are not in this
        build at all (source checkout, or a release built
        without the freeze-time injection) — a button that can
        only return _NO_CODES is a dead button.
        Commercial Phase 1: the codes check is the merged
        sign-in's (core/google_signin.py) — the one consent this
        page runs."""
        try:
            from voice_assistant.core.gui_facade import (
                google_signin as _signin)

            codes = _signin.client_available() is True
        except Exception:
            codes = False
        try:
            from voice_assistant.core.gui_facade import gemini_oauth as _oauth

            signed_in = _oauth.is_signed_in() is True
            email = _clean_echo(
                _oauth.signed_in_email(), 120) if signed_in else None
        except Exception:  # noqa: BLE001 — no sign-in readable = signed out
            signed_in, email = False, None
        status = getattr(self, "ob_signin_status", None)
        if status is not None:
            if signed_in:
                status.setText(
                    f"Signed in as {email}." if email else
                    "Signed in with Google.")
                status.setStyleSheet(f"color: {OK};")
            elif not codes:
                status.setText(
                    "Google sign-in isn't set up in this build yet — "
                    "the release build includes it. The on-device "
                    "brain works without it.")
                status.setStyleSheet(f"color: {TEXT_MUTED};")
            else:
                status.setText("Not signed in yet.")
                status.setStyleSheet(f"color: {TEXT_MUTED};")
        gate = google_signin_gate(
            getattr(self, "_google_release_state", None))
        beta_notice = getattr(self, "ob_signin_beta_notice", None)
        if beta_notice is not None:
            beta_notice.setText(gate["beta_notice"])
            beta_notice.setVisible(
                bool(gate["testing"]) and not signed_in)
        expiry_line = getattr(self, "ob_signin_expiry_line", None)
        if expiry_line is not None:
            expiry_line.setText(gate["expiry_line"])
            expiry_line.setVisible(bool(gate["testing"]))
        signin = getattr(self, "ob_btn_signin", None)
        if signin is not None:
            signin.setVisible(signed_in or codes)
        # Phase 2 (D1 gate): while Google verification is still in
        # Testing, the sign-in button never opens a real consent
        # that fails for non-test users — it reads "coming soon"
        # instead. A signed-in test user is untouched (the button
        # keeps working for them); the skip button stays live.
        if (signin is not None and not signed_in
                and not self._google_signin_is_available()):
            signin.setVisible(True)
            signin.setEnabled(False)
            signin.setText("Google sign-in — coming soon")
            if status is not None:
                status.setText(
                    "Google sign-in is coming soon - the app is "
                    "still waiting on Google's verification, so "
                    "sign-in is open to test users only for now. "
                    "Email vyuk.support@gmail.com from the Google "
                    "account you want to use and ask to be added "
                    "as a test user. The on-PC brain works "
                    "without it.")
                status.setStyleSheet(f"color: {TEXT_MUTED};")
        signout = getattr(self, "ob_btn_signout", None)
        if signout is not None:
            signout.setVisible(signed_in)
        test = getattr(self, "ob_btn_test_signin", None)
        if test is not None:
            test.setVisible(signed_in)
        # P5: the skip button is the visible way on without
        # signing in — it shows exactly when it applies (not
        # signed in) and never when it doesn't.
        skip = getattr(self, "ob_btn_signin_skip", None)
        if skip is not None:
            skip.setVisible(not signed_in)

    def _signin_guard_state(self):
        lock = getattr(self, "_ob_signin_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._ob_signin_lock = lock
            self._ob_signin_gen = 0
            self._ob_signin_cancelled_gen = -1
            self._ob_signin_committed_gen = -1
            self._ob_signin_active_gen = -1
        return lock

    def _begin_signin_attempt(self):
        lock = self._signin_guard_state()
        with lock:
            self._ob_signin_gen += 1
            self._ob_signin_active_gen = self._ob_signin_gen
            return self._ob_signin_gen

    def _cancel_pending_signin(self):
        lock = self._signin_guard_state()
        with lock:
            active = self._ob_signin_active_gen
            if active < 0 or getattr(
                    self, "_ob_signin_running", False) is not True:
                return False
            self._ob_signin_cancelled_gen = active
            self._ob_signin_gen += 1
            return self._ob_signin_committed_gen == active

    def _signin_commit_guard(self, gen):
        lock = self._signin_guard_state()

        @contextlib.contextmanager
        def guard():
            verdict = {"allowed": False, "committed": False}
            with lock:
                verdict["allowed"] = (
                    gen == self._ob_signin_active_gen
                    and gen != self._ob_signin_cancelled_gen)
                yield verdict
                if verdict.get("committed"):
                    self._ob_signin_committed_gen = gen

        return guard

    def _signin_attempt_cancelled(self, gen):
        lock = self._signin_guard_state()
        with lock:
            return gen == self._ob_signin_cancelled_gen

    def _skip_signin(self):
        """P5: "Continue without signing in" — the canonical
        flow-side path (FlowMixin._advance_without_signin):
        records the durable Google + Gmail + Calendar declines,
        states the consequence on the status line, and advances.
        Phase 2 coordinator integration fix: the old body armed
        the one-shot handoff directly and bypassed that path."""
        self._advance_without_signin()

    def _confirm_account_replacement(self) -> bool:
        """True when a Google sign-in may proceed (A10). When an
        account is already connected, asks on the GUI thread
        whether to replace it — a second sign-in REPLACES the
        first (no multi-account support). The wording is the
        shared one from core/google_signin.replacement_warning_
        text, so the onboarding pages and the Settings world
        card cannot drift apart. True when nothing is connected
        (nothing to replace) or the user says Yes."""
        try:
            from voice_assistant.core.gui_facade import (
                google_signin as _signin)

            current = _clean_echo(
                _signin.current_account_email(), 120)
            if not current:
                return True
            text = _signin.replacement_warning_text(current)
        except Exception:
            return False
        from .design_system.dialogs import HudDialog

        return HudDialog.confirm(self, "Connect Google", text) is True

    def _signin_google(self):
        """\"Continue with Google\" (round-3 OAuth build): runs the
        installed-app OAuth flow on a worker thread (it opens the
        browser and waits for consent), then validates the sign-in
        with one models.get, and reports back on signin_completed
        so the status lands on the GUI thread. A second click
        while a flow runs is a no-op.
        Commercial Phase 1 (2026-12-03): this runs the ONE
        Google consent (core/google_signin.py) — the cloud brain
        AND the calendar/mail sending, in one consent. The
        validation below still checks the Gemini token only;
        this page reports the calendar side."""
        # Phase 2 (D1 gate): coming soon — never opens a real
        # Google consent while verification is pending.
        if not self._google_signin_is_available():
            return False
        if getattr(self, "_ob_signin_running", False) is True:
            return False
        # A10: warn BEFORE starting the flow (on the GUI thread):
        # a second sign-in REPLACES the first, and the warning
        # names the account it would replace — the Settings world
        # card already warns this way; the onboarding page did
        # not, so a re-sign-in here looked silent.
        if not self._confirm_account_replacement():
            return False
        gen = self._begin_signin_attempt()
        self._ob_signin_running = True
        btn = getattr(self, "ob_btn_signin", None)
        if btn is not None:
            btn.setEnabled(False)
            btn.setText("Waiting for Google…")
        label = getattr(self, "ob_signin_status", None)
        if label is not None:
            label.setText(
                "Your browser should have opened Google's sign-in — "
                "approve it there, then come back here.")
            label.setStyleSheet(f"color: {TEXT_MUTED};")

        def run():
            try:
                from voice_assistant.core.gui_facade import (
                    google_signin as _signin)

                message = _signin.connect_all(
                    commit_guard=self._signin_commit_guard(gen))
                if self._signin_attempt_cancelled(gen):
                    self.signin_completed.emit("cancelled", message)
                    return
                from voice_assistant.core.gui_facade import (
                    gemini_oauth as _oauth)

                if _oauth.is_signed_in() is not True:
                    self.signin_completed.emit("auth", message)
                    return
                ok, kind, detail = _oauth.validate_token()
                self.signin_completed.emit(
                    "ok" if ok is True else str(kind),
                    message if ok is True else detail)
            except Exception as exc:  # noqa: BLE001
                try:
                    self.signin_completed.emit("unknown", plain_error_text(exc))
                except Exception:  # noqa: BLE001
                    pass

        threading.Thread(target=run, daemon=True).start()
        return True

    def _on_signin_completed(self, kind: str, message: str):
        kind = kind if isinstance(kind, str) else "unknown"
        message = _clean_echo(message, 500)
        if kind == "cancelled" and getattr(
                self, "_ob_signin_running", False) is True:
            lock = self._signin_guard_state()
            with lock:
                active = self._ob_signin_active_gen
                cancelled = self._ob_signin_cancelled_gen
            if active != cancelled:
                return
        self._ob_signin_running = False
        btn = getattr(self, "ob_btn_signin", None)
        if btn is not None:
            btn.setEnabled(True)
            btn.setText("Continue with Google")
        self._refresh_signin_page()
        if kind == "cancelled":
            label = getattr(self, "ob_signin_status", None)
            if label is not None:
                label.setText(message)
                label.setStyleSheet(f"color: {TEXT_MUTED};")
            return
        if kind != "ok":
            # The refresh above shows the signed-in line when a
            # token exists; a failed validation still says so,
            # in full, on the status line.
            label = getattr(self, "ob_signin_status", None)
            if label is not None:
                label.setText(message)
                label.setStyleSheet(f"color: {DANGER};")

    def _test_signin(self):
        """Re-checks the stored sign-in (one models.get, the same
        verdict the Settings card runs) on a worker thread;
        reports on signin_test_completed."""
        if getattr(self, "_ob_signin_testing", False) is True:
            return
        self._ob_signin_testing = True
        btn = getattr(self, "ob_btn_test_signin", None)
        if btn is not None:
            btn.setEnabled(False)
            btn.setText("Testing…")
        label = getattr(self, "ob_signin_test_label", None)
        if label is not None:
            label.setText("Testing the sign-in with Google…")

        def run():
            try:
                from voice_assistant.core.gui_facade import (
                    gemini_oauth as _oauth)

                _ok, kind, message = _oauth.validate_token()
            except Exception as exc:  # noqa: BLE001
                kind, message = "unknown", plain_error_text(exc)
            self.signin_test_completed.emit(str(kind), str(message))

        threading.Thread(target=run, daemon=True).start()

    def _on_signin_test_completed(self, kind: str, message: str):
        kind = kind if isinstance(kind, str) else "unknown"
        message = _clean_echo(message, 500)
        self._ob_signin_testing = False
        btn = getattr(self, "ob_btn_test_signin", None)
        if btn is not None:
            btn.setEnabled(True)
            btn.setText("Test sign-in")
        label = getattr(self, "ob_signin_test_label", None)
        if label is not None:
            label.setText(message)
            label.setStyleSheet(
                f"color: {OK if kind == 'ok' else DANGER};")

    def _signout_google(self):
        """Signs out of Google (revokes + deletes the local token)
        and refreshes the page. Sync — disconnect() is local work
        plus one best-effort revoke with a 3 s timeout."""
        self._cancel_pending_signin()
        try:
            from voice_assistant.core.gui_facade import (
                gemini_oauth as _oauth)

            message = _clean_echo(_oauth.disconnect(), 500) or \
                "Signed out."
        except Exception as exc:
            message = f"Couldn't sign out. {plain_error_text(exc)}"
        self._refresh_signin_page()
        label = getattr(self, "ob_signin_status", None)
        if label is not None:
            label.setText(message)
            label.setStyleSheet(f"color: {TEXT_MUTED};")

    def _page_signin(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Round-3 OAuth build: the key page is gone — the wizard
        # offers one "Continue with Google" button running the
        # standard installed-app OAuth flow. No key to copy, no
        # paste step. (Commercial Phase 0: the old subtitle's
        # "on the same free tier as a key" is gone — Gemini API
        # quotas are per Google Cloud project, and VYUK's client
        # is one shared project, so the cloud brain is a shared,
        # limited allowance, not each user's own tier. See
        # core/gemini_oauth.py and COMMERCIAL_PHASE0.md.) The
        # wizard wall stays: this page is reached only when the
        # pending choice is cloud or both (see _page_applies).
        # P5: Continue without a sign-in no longer double-presses
        # — the visible "Continue without signing in" button
        # below is the way on (see FlowMixin._advance_from_signin_page).
        layout.addWidget(self._title_block(
            "Sign in with Google",
            "One tap, no key to copy: VYUK thinks with your Google account. "
            "One sign-in covers the cloud brain, Gmail and Calendar. "
            "Your sign-in is stored only on this device, never anywhere else."))
        self.ob_signin_status = QLabel("")
        self.ob_signin_status.setTextFormat(Qt.TextFormat.PlainText)
        self.ob_signin_status.setObjectName("muted")
        # The status line carries long single lines (the no-sign-in
        # warning is ~200 chars); without wrapping its sizeHint
        # blows out the shared QStackedWidget's minimum width and
        # every later wizard page renders cut off at the right
        # edge — the E-F303 lesson, kept for this label.
        self.ob_signin_status.setWordWrap(True)
        layout.addWidget(self.ob_signin_status)
        self.ob_signin_beta_notice = QLabel("")
        self.ob_signin_beta_notice.setObjectName("muted")
        self.ob_signin_beta_notice.setWordWrap(True)
        self.ob_signin_beta_notice.setAccessibleName(
            "Google sign-in beta notice")
        layout.addWidget(self.ob_signin_beta_notice)
        self.ob_signin_expiry_line = QLabel("")
        self.ob_signin_expiry_line.setObjectName("muted")
        self.ob_signin_expiry_line.setWordWrap(True)
        self.ob_signin_expiry_line.setAccessibleName(
            "Google sign-in expiry notice")
        layout.addWidget(self.ob_signin_expiry_line)
        self.ob_btn_signin = QPushButton("Continue with Google")
        self.ob_btn_signin.setObjectName("primaryBtn")
        self.ob_btn_signin.setMinimumHeight(34)  # v5.54 (DPI rule)
        self.ob_btn_signin.setAccessibleName("Continue with Google")
        self.ob_btn_signin.clicked.connect(self._signin_google)
        layout.addWidget(self.ob_btn_signin)
        # The sign-in is checked here, on this screen, before
        # Continue is trusted — a broken sign-in must say so now,
        # not on the first Connect.
        self.ob_btn_test_signin = QPushButton("Test sign-in")
        self.ob_btn_test_signin.setAccessibleName("Onboarding test sign-in")
        self.ob_btn_test_signin.setMinimumHeight(34)
        self.ob_btn_test_signin.clicked.connect(self._test_signin)
        layout.addWidget(self.ob_btn_test_signin)
        self.ob_signin_test_label = QLabel("")
        self.ob_signin_test_label.setTextFormat(Qt.TextFormat.PlainText)
        self.ob_signin_test_label.setObjectName("muted")
        self.ob_signin_test_label.setWordWrap(True)
        self.ob_signin_test_label.setAccessibleName("Onboarding sign-in test result")
        layout.addWidget(self.ob_signin_test_label)
        self.ob_btn_signout = QPushButton("Sign out")
        self.ob_btn_signout.setMinimumHeight(34)
        self.ob_btn_signout.clicked.connect(self._signout_google)
        layout.addWidget(self.ob_btn_signout)
        # P5: the visible way on without signing in — a real
        # secondary button, not a double-press on Continue. It
        # arms the skip and calls _next(); the flow records the
        # Google decline and advances.
        self.ob_btn_signin_skip = QPushButton(
            "Continue without signing in")
        self.ob_btn_signin_skip.setObjectName("chipBtn")
        self.ob_btn_signin_skip.setMinimumHeight(34)
        self.ob_btn_signin_skip.setAccessibleName(
            "Continue without signing in")
        self.ob_btn_signin_skip.clicked.connect(self._skip_signin)
        layout.addWidget(self.ob_btn_signin_skip)
        # Phase 2 (§2.5 Step 2): the skip states its consequence on
        # the page — the on-PC brain until sign-in, and where to
        # sign in later. The flow records the Google decline when
        # this button advances (see _advance_from_signin_page).
        skip_consequence = QLabel(
            "You'll use the on-PC brain until you sign in — "
            "Settings → Your world to sign in later.")
        skip_consequence.setObjectName("muted")
        skip_consequence.setWordWrap(True)
        skip_consequence.setAccessibleName(
            "Continue without signing in consequence")
        layout.addWidget(skip_consequence)
        # Round-3 wizard expansion: the middle of this page was
        # dead space at 1280/1920 — three honest lines on what the
        # sign-in unlocks, through the existing _choice_row helper
        # (no new stylesheet literals — the ceiling holds).
        # No filler, no fake content: each line is a real
        # consequence of the Gemini sign-in. The heading is bold
        # through its font, not a stylesheet.
        unlocks_head = QLabel("What this unlocks")
        _head_font = unlocks_head.font()
        _head_font.setBold(True)
        unlocks_head.setFont(_head_font)
        layout.addWidget(unlocks_head)
        layout.addWidget(self._choice_row(
            "✓", OK,
            "The cloud brain answers with Gemini — longer, sharper "
            "replies than the on-device brain."))
        layout.addWidget(self._choice_row(
            "✓", OK,
            "The voice switches to Gemini's voices for the cloud "
            "brain, in your home language."))
        layout.addWidget(self._choice_row(
            "✓", OK,
            "Sign-in stays on this device only — sign out any time "
            "from this page or Settings."))
        # Commercial Phase 1: the same consent also unlocks
        # the calendar and mail sending — one sign-in, both.
        # Phase 14 (14a): mail reading joins them (Testing).
        from voice_assistant.core.gui_facade import privacy_copy
        layout.addWidget(self._choice_row(
            "✓", OK,
            privacy_copy.GOOGLE_SERVICES_SUBTITLE
            + " Adding calendar events needs the same approval."))
        # One honest note about the free tier (the old key page's
        # free-key note, kept): Google may use conversations on a
        # free account to improve its products, and its reviewers
        # may read some of them.
        tier_hint = QLabel(
            "One honest note about the free tier: Google may use "
            "conversations on a free account to improve its "
            "products, and its reviewers may read some of them. A "
            "Google account with billing turned on is never used "
            "that way.")
        tier_hint.setObjectName("muted")
        tier_hint.setWordWrap(True)
        layout.addWidget(tier_hint)
        # Commercial Phase 4: the free-tier reality, on the
        # page where the cloud is offered — the cloud brain
        # runs on a shared, limited allowance, not each user's
        # own tier, and it is best-effort: the on-device brain
        # takes over when the allowance runs out for the day.
        allowance_hint = QLabel(
            "The cloud brain runs on a shared free allowance - "
            "50 cloud turns a day on this device, limited and "
            "best-effort, not unlimited. When it is used up for "
            "the day, the on-device brain takes over until it "
            "resets at midnight Pacific. Your own key for "
            "another provider is not counted against this "
            "limit.")
        allowance_hint.setObjectName("muted")
        allowance_hint.setWordWrap(True)
        layout.addWidget(allowance_hint)
        layout.addStretch()
        self._refresh_signin_page()
        return page

    def _page_mic(self) -> QWidget:
        # First-run onboarding (2026-11-16, D8): the mic ask moved
        # into the wizard — ask first, then the hear-back test.
        # The ask shows only when mic_first_use_ask_needed() holds
        # (denied, never decided, no session grant, not declined
        # this session); the test controls enable only when the mic
        # is usable (stored grant or session grant). Nothing here
        # writes on page entry — a page merely shown grants
        # nothing; the grant happens on the user's tap, through
        # the shared choice the Connect ask uses
        # (pf_permissions.apply_mic_first_use_choice).
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self._title_block(
            "Microphone",
            "First, can VYUK hear you? Then check the mic works."))
        # --- the ask (first-run onboarding, D8) ---
        self._mic_ask_block = QWidget()
        ask_layout = QVBoxLayout(self._mic_ask_block)
        ask_layout.setContentsMargins(0, 0, 0, 0)
        ask_layout.setSpacing(8)
        ask_copy = first_run_asks.ASK_COPY["microphone"]
        ask_title = QLabel(ask_copy["title"])
        ask_title.setObjectName("pageTitle")
        ask_title.setWordWrap(True)
        ask_layout.addWidget(ask_title)
        ask_body = QLabel(ask_copy["body"])
        ask_body.setObjectName("muted")
        ask_body.setWordWrap(True)
        ask_layout.addWidget(ask_body)
        ask_explainer = QLabel(ask_copy["explainer"])
        ask_explainer.setObjectName("muted")
        ask_explainer.setWordWrap(True)
        ask_layout.addWidget(ask_explainer)
        ask_row = QHBoxLayout()
        ask_row.setSpacing(8)
        self._mic_ask_buttons: dict[str, QPushButton] = {}
        for label, choice in (("Always allow", "always"),
                              ("Allow once", "allow_once"),
                              ("Open Settings", "settings"),
                              ("Not now", "not_now")):
            btn = QPushButton(label)
            btn.setAccessibleName(label)
            btn.setObjectName(
                "primaryBtn" if choice == "always" else "chipBtn")
            btn.clicked.connect(
                lambda _checked=False, c=choice: self._on_mic_ask(c))
            ask_row.addWidget(btn)
            self._mic_ask_buttons[choice] = btn
        ask_row.addStretch()
        ask_layout.addLayout(ask_row)
        layout.addWidget(self._mic_ask_block)
        # The save-did-not-stick note lives OUTSIDE the ask block:
        # the block hides once the ask is answered, which used to
        # hide the note with it (field-check fix #9 — a note
        # nobody can read is not a note).
        self._mic_note = QLabel("")
        self._mic_note.setTextFormat(Qt.TextFormat.PlainText)
        self._mic_note.setObjectName("muted")
        self._mic_note.setWordWrap(True)
        self._mic_note.setAccessibleName("Microphone ask note")
        self._mic_note.setVisible(False)
        layout.addWidget(self._mic_note)
        # --- the test (unchanged, Settings redesign §4a) ---
        self.ob_mic_level = _MicSegments()
        self.ob_mic_level.setAccessibleName("Microphone level")
        layout.addWidget(self.ob_mic_level)
        self._mic_status = QLabel("Press Test microphone, then speak.")
        self._mic_status.setTextFormat(Qt.TextFormat.PlainText)
        self._mic_status.setObjectName("muted")
        self._mic_status.setWordWrap(True)
        layout.addWidget(self._mic_status)
        self._audition_btn = QPushButton("Test microphone")
        self._audition_btn.setObjectName("chipBtn")
        self._audition_btn.setCheckable(True)
        self._audition_btn.clicked.connect(self._toggle_audition)
        layout.addWidget(self._audition_btn)
        # Settings redesign §4a: hear yourself back — the mic
        # test is not a meter only. Plays the last few seconds
        # the mic heard, resampled to the playback rate, so the
        # user hears what VYUK hears.
        self._hearback_btn = QPushButton("Hear yourself back")
        self._hearback_btn.setAccessibleName("Hear yourself back")
        self._hearback_btn.clicked.connect(self._hear_yourself_back)
        layout.addWidget(self._hearback_btn)
        self._hearback_status = QLabel("")
        self._hearback_status.setTextFormat(Qt.TextFormat.PlainText)
        self._hearback_status.setObjectName("muted")
        self._hearback_status.setWordWrap(True)
        self._hearback_status.setAccessibleName("Hear yourself back status")
        layout.addWidget(self._hearback_status)
        self.ob_mic_combo = QComboBox()
        self.ob_mic_combo.setAccessibleName("Microphone")
        self._mic_inputs_known = False
        self._mic_input_count = 0
        try:
            devs = audio_manager.get_devices()
            inputs = list(devs.get("inputs", []) or [])
            self._mic_inputs_known = True
            self._mic_input_count = len(inputs)
            if inputs:
                self.ob_mic_combo.addItem("Default microphone", None)
                for d in inputs:
                    self.ob_mic_combo.addItem(f"{d['name']}", d["index"])
            else:
                self.ob_mic_combo.addItem("No microphone found", None)
        except Exception:
            self.ob_mic_combo.addItem("Default microphone", None)
        self.ob_mic_combo.currentIndexChanged.connect(
            self._on_ob_mic_device_changed)
        layout.addWidget(self.ob_mic_combo)
        self._mic_off_note = QLabel("")
        self._mic_off_note.setTextFormat(Qt.TextFormat.PlainText)
        self._mic_off_note.setObjectName("muted")
        self._mic_off_note.setWordWrap(True)
        self._mic_off_note.setAccessibleName("Microphone off note")
        self._mic_off_note.setVisible(False)
        layout.addWidget(self._mic_off_note)
        self._mic_settings_btn = QPushButton(
            "Open Settings → Permissions")
        self._mic_settings_btn.setObjectName("chipBtn")
        self._mic_settings_btn.setAccessibleName(
            "Open Settings Permissions page")
        self._mic_settings_btn.clicked.connect(
            self._open_onboarding_mic_settings)
        self._mic_settings_btn.setVisible(False)
        layout.addWidget(self._mic_settings_btn)
        # P5 (D-ONBOARD): step 3 is voice — the voice pick lives
        # on this page, after the mic test. The mic check IS the
        # self-test: if you can hear yourself back, everything
        # works — so the page says so instead of sending the user
        # to a separate self-test page.
        voice_head = QLabel("Pick a voice")
        _vfont = voice_head.font()
        _vfont.setBold(True)
        voice_head.setFont(_vfont)
        layout.addWidget(voice_head)
        self._build_voice_picker(layout)
        self_test_note = QLabel(
            "This mic check is the self-test — if you can hear "
            "yourself back, everything works.")
        self_test_note.setObjectName("muted")
        self_test_note.setWordWrap(True)
        layout.addWidget(self_test_note)
        # Phase 2 (§2.5 Step 3): the first spoken test — mic meter
        # + hear-back + voice pick + one spoken command, on this
        # page. No separate self-test page: this check IS it.
        self._build_spoken_test(layout)
        # Phase 2 (D-INST-05): the download is a background status,
        # not a wizard page — one honest line, real numbers only,
        # refreshed whenever the mic page is shown.
        self._download_status = QLabel("")
        self._download_status.setTextFormat(Qt.TextFormat.PlainText)
        self._download_status.setObjectName("muted")
        self._download_status.setWordWrap(True)
        self._download_status.setAccessibleName(
            "Background download status")
        self._download_status.setVisible(False)
        layout.addWidget(self._download_status)
        layout.addStretch()
        self.mic_state = "unknown"
        self._refresh_mic_page()
        return page

    def _on_ob_mic_device_changed(self, _index: int) -> None:
        try:
            data = self.ob_mic_combo.currentData()
            if data is None:
                audio_manager.input_mode = "auto"
                qsettings_set_noted("audio/input_mode", "auto")
                qsettings_remove_noted("audio/input_device")
                qsettings_remove_noted("audio/input_device_name")
                index, name, _note = audio_manager.resolve_saved_input(
                    None, None)
                audio_manager.input_device = index
                audio_manager.input_device_name = name
            else:
                audio_manager.input_mode = "manual"
                audio_manager.input_device = int(data)
                name = self.ob_mic_combo.currentText()
                audio_manager.input_device_name = name
                qsettings_set_noted("audio/input_mode", "manual")
                qsettings_set_noted("audio/input_device", int(data))
                qsettings_set_noted("audio/input_device_name", name)
        except Exception:
            pass

    def _refresh_mic_page(self) -> None:
        """Re-read the live mic state into the mic page.

        The ask shows only when the first-use ask is needed; the
        test controls enable only when the mic is usable. A page
        merely shown never grants — this only reads. Called at
        build and after every ask answer."""
        try:
            needed = permission_grants.mic_first_use_ask_needed() is True
        except Exception:  # noqa: BLE001 — no ask, no test
            needed = False
        try:
            stored = permission_grants.get_state("microphone")
            stored = stored.strip().lower() \
                if isinstance(stored, str) else "unknown"
        except Exception:  # noqa: BLE001 — unknown reads as off
            stored = "unknown"
        try:
            session = permission_grants.has_session_grant(
                "microphone") is True
        except Exception:  # noqa: BLE001 — no session grant
            session = False
        walk_grants = getattr(self, "_walk_grants", {})
        if not isinstance(walk_grants, dict):
            walk_grants = {}
        walk = walk_grants.get("microphone")
        try:
            explicit_denied = stored == "denied" and \
                permission_grants.permission_never_decided(
                    "microphone") is not True
        except Exception:
            explicit_denied = False
        if explicit_denied:
            walk_grants.pop("microphone", None)
            walk = None
            session = False
        usable = (stored == "granted" or session
                  or walk in ("session", "durable"))
        if stored == "granted" or walk == "durable":
            self.mic_state = "granted"
        elif session or walk == "session":
            self.mic_state = "session"
        else:
            self.mic_state = stored
        ask_block = getattr(self, "_mic_ask_block", None)
        if ask_block is not None:
            ask_block.setVisible(needed)
        # Test microphone and the device picker need the mic — they
        # disable with it. Hear-yourself-back stays clickable:
        # its handler already reports the honest nothing-recorded
        # state (including the switched-off hint), so disabling
        # it would hide the explanation.
        _count = getattr(self, "_mic_input_count", 0)
        no_mic = (getattr(self, "_mic_inputs_known", False) is True
                  and (not isinstance(_count, int)
                       or isinstance(_count, bool) or _count <= 0))
        self._mic_no_device = no_mic
        for attr in ("_audition_btn", "ob_mic_combo"):
            widget = getattr(self, attr, None)
            if widget is not None:
                widget.setEnabled(usable and not no_mic)
        status = getattr(self, "_mic_status", None)
        if status is not None:
            if no_mic:
                status.setText(
                    "No microphone was found on this PC, so voice "
                    "cannot work yet. Plug one in or switch it on "
                    "in Windows sound settings, then reopen setup "
                    "to test it. You can finish setup now and type "
                    "to VYUK instead.")
            elif usable:
                status.setText("Press Test microphone, then speak.")
            else:
                # Never invite a press on the disabled Test
                # microphone button — the off note below carries
                # the message.
                status.setText("")
        off_note = getattr(self, "_mic_off_note", None)
        settings_btn = getattr(self, "_mic_settings_btn", None)
        if not usable and not needed and not no_mic:
            if off_note is not None:
                off_note.setText(
                    "The microphone is switched off. Switch it on "
                    "in Settings → Privacy → Microphone, then come back "
                    "to test it.")
                off_note.setVisible(True)
            if settings_btn is not None:
                settings_btn.setVisible(True)
        else:
            if off_note is not None:
                off_note.setVisible(False)
            if settings_btn is not None:
                settings_btn.setVisible(False)
        self._refresh_download_status()

    def _show_mic_note(self, message: str) -> None:
        """The save-did-not-stick note for the mic ask (the
        shared choice calls this when the durable save fails and
        the session grant stands instead)."""
        label = getattr(self, "_mic_note", None)
        if label is None:
            return
        text = _clean_echo(message, 500)
        label.setText(text)
        label.setVisible(bool(text))

    def _on_mic_ask(self, choice: str) -> str:
        """Apply one mic ask choice from the wizard's mic page.

        "Open Settings" opens the Permissions page (the dialog
        closes — the same path the mic row's settings button
        takes). Any other choice goes through the shared
        apply_mic_first_use_choice (the Connect ask's exact
        implementation), then the page re-reads its state.
        "Not now" is the one exception to the sharing: in
        first-run setup it is a durable decision, not a
        deferral — it writes microphone: denied through the
        Settings-only path first, so the Connect ask never
        re-fires (field-check #9). The Connect ask's own
        "Not now" stays session-only, as its suite pins it.
        Returns the applied choice."""
        if choice == "settings":
            self._open_onboarding_mic_settings()
            return "settings"
        if choice == "not_now":
            # "denied", not "unknown": check_tool lets an explicit
            # "unknown" mic record through, so only a denial keeps
            # the mic off. The session decline below still runs,
            # so this session is covered even if the durable
            # write fails (the user is told, and is asked again
            # at the next Connect instead of silently).
            try:
                from .pf_permissions import apply_permission_changes

                record = apply_permission_changes(
                    [], {"microphone": "denied"}, how="first-run setup")
                if "microphone" in (record.get("failed") or {}):
                    self._show_mic_note(
                        "Couldn't save that — you'll be asked again "
                        "next time you connect.")
            except Exception:  # noqa: BLE001 — the session decline
                pass           # below still covers this session
        try:
            from .pf_permissions import (
                apply_mic_first_use_choice as _apply_choice)

            result = _apply_choice(choice, notify=self._show_mic_note,
                                   how="first-run setup")
        except Exception:  # noqa: BLE001 — a broken apply denies
            result = "not_now"
        # Rethink Build 6: a mic grant made in this walk is a walk
        # grant — "always" is durable, "allow_once" is session-only
        # (including the durable-save fallback, which reports
        # "allow_once"). "not_now" grants nothing.
        if result == "always":
            self._record_walk_grant("microphone", "durable")
        elif result == "allow_once":
            self._record_walk_grant("microphone", "session")
        self._refresh_mic_page()
        return result

    def _toggle_audition(self) -> None:
        """Test microphone is mic audition only: while on, the
        segmented meter follows the live mic level; while off,
        the meter holds dark. It never plays a fake sample and
        never claims a level the mic did not produce."""
        active = self._audition_btn.isChecked()
        if active and getattr(self, "_mic_no_device", False):
            self._audition_btn.setChecked(False)
            self._mic_status.setText(
                "No microphone was found on this PC. Plug one in, "
                "then reopen setup to test it.")
            return
        self._audition_btn.setText("Stop test" if active else "Test microphone")
        if active:
            self._mic_status.setText("Listening… speak now.")
            self._mic_timer.start(50)
        else:
            self._mic_timer.stop()
            self.ob_mic_level.set_level(0.0)
            self._mic_status.setText("Press Test microphone, then speak.")

    def _hear_yourself_back(self):
        """Play the last ~2.5 s the mic heard (Settings redesign
        §4a). The ring buffer holds int16 at sample_rate_in
        (16 kHz); playback takes 24 kHz, so the audio is
        resampled with numpy — no new dependency. Honest at
        every step: nothing recorded, only silence, or speakers
        closed each say so instead of playing nothing."""
        label = getattr(self, "_hearback_status", None)
        try:
            chunks = audio_manager.get_recent_mic_audio(seconds=2.5)
        except Exception:  # noqa: BLE001 — a dead mic read is "nothing"
            chunks = []
        if not chunks:
            if label is not None:
                label.setText(
                    "Nothing recorded yet — press Test microphone and "
                    "speak first, then try again. If the microphone is "
                    "switched off in Settings, nothing can be recorded.")
            return
        try:
            import numpy as np

            mono = []
            for chunk in chunks:
                arr = np.asarray(chunk)
                if arr.ndim == 2:
                    arr = arr[:, 0]
                mono.append(arr.astype(np.int16))
            pcm = (np.concatenate(mono) if mono
                   else np.zeros(0, dtype=np.int16))
            if pcm.size == 0 or not np.any(pcm != 0):
                if label is not None:
                    label.setText(
                        "Only silence reached the microphone — speak "
                        "louder, or pick another microphone below.")
                return
            rate_in = int(getattr(audio_manager, "sample_rate_in",
                                  16000) or 16000)
            if rate_in != 24000:
                x_old = np.arange(pcm.size, dtype=np.float64)
                x_new = np.linspace(
                    0, pcm.size - 1,
                    int(pcm.size * 24000 / rate_in))
                pcm = np.interp(x_new, x_old,
                                pcm.astype(np.float64)).astype(np.int16)
            out_open = getattr(audio_manager, "_out_stream", None) is not None
            queued = audio_manager.enqueue_playback(pcm.tobytes())
            if label is not None:
                if out_open and queued > 0:
                    label.setText(
                        "Playing back what you just said — that's "
                        "how VYUK hears you.")
                elif queued > 0:
                    label.setText(
                        "The recording is queued but the speakers "
                        "aren't open right now — check your output "
                        "device and try again.")
                else:
                    label.setText(
                        "Couldn't play it back — the speakers aren't "
                        "open right now.")
        except Exception:  # noqa: BLE001 — a failed playback says so
            if label is not None:
                label.setText("Couldn't play it back — try again.")

    def _update_mic_level(self):
        raw = 0.0 if audio_manager.is_muted is True \
            else audio_manager.mic_level
        try:
            level = float(raw)
        except Exception:
            level = 0.0
        if isinstance(raw, bool) or level != level \
                or level in (float("inf"), float("-inf")):
            level = 0.0
        level = max(0.0, min(1.0, level))
        self.ob_mic_level.set_level(level)
        if level <= 0.0:
            self._mic_status.setText(
                "No signal yet — speak louder, or pick another "
                "microphone below.")
        else:
            self._mic_status.setText("Signal live — the segments follow your voice.")
        # Conversion Wave 9: mic-meter peak is proof-run evidence.
        _peak = getattr(self, "_w9_mic_peak", 0)
        if not isinstance(_peak, int) or isinstance(_peak, bool):
            _peak = 0
        self._w9_mic_peak = max(_peak, int(level * 100))

    def _build_voice_picker(self, layout) -> bool:
        """P5: the voice picker controls — the radios, the sample
        button and its status. Built once, into the layout given:
        the mic page (step 3) builds it, and the deferred voice
        page shows a pointer line instead of a second copy
        (widgets have one parent). Returns False when the picker
        already exists."""
        if getattr(self, "ob_voice_buttons", None):
            return False
        self.ob_voice_buttons: list[QRadioButton] = []
        for voice in config.available_voices:
            rb = QRadioButton(voice)
            rb.setStyleSheet(
                f"QRadioButton {{ padding: 9px 12px; background: {GLASS};"
                f" border: 1px solid {BORDER};"
                f" border-radius: {RADIUS_BTN}px; }}")
            rb.setChecked(voice == config.voice_name)
            self.ob_voice_buttons.append(rb)
            layout.addWidget(rb)
        # Settings redesign §4a: hear a sample of the picked
        # voice. The only always-available speaker is the PC's
        # own voice (pyttsx3) — the label says that honestly: it
        # is a stand-in until the real voice is ready; the cloud
        # voice is heard properly on the first Connect.
        self._voice_sample_btn = QPushButton("Hear a sample")
        self._voice_sample_btn.setAccessibleName("Hear a voice sample")
        self._voice_sample_btn.clicked.connect(self._play_voice_sample)
        layout.addWidget(self._voice_sample_btn)
        self._voice_sample_status = QLabel("")
        self._voice_sample_status.setTextFormat(Qt.TextFormat.PlainText)
        self._voice_sample_status.setObjectName("muted")
        self._voice_sample_status.setWordWrap(True)
        self._voice_sample_status.setAccessibleName("Voice sample status")
        layout.addWidget(self._voice_sample_status)
        return True

    def _page_voice(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        layout.addWidget(self._title_block(
            "Pick a voice",
            "These are Google's voices, for the cloud brain. The sample "
            "plays in the PC's voice — a stand-in until the real voice "
            "is ready; you'll hear the picked voice properly on your "
            "first Connect. The on-device voice is chosen with the "
            "language, and either can be changed any time in Settings."))
        # P5: the picker lives on the mic page (step 3) now — this
        # deferred page only ever shows it when the mic page did
        # not build first (a bare page, a test). Otherwise it
        # points at where the pick already happened.
        if not self._build_voice_picker(layout):
            picked = QLabel(
                "You already picked a voice on the Voice step — "
                "change it any time in Settings.")
            picked.setObjectName("muted")
            picked.setWordWrap(True)
            layout.addWidget(picked)
        layout.addStretch()
        return page

    def _play_voice_sample(self):
        """Read one sentence aloud in the PC's voice (Settings
        redesign §4a). speak_text is the always-available
        speaker; it threads internally and returns its own
        status string when reading aloud isn't available."""
        label = getattr(self, "_voice_sample_status", None)
        picked = None
        for rb in getattr(self, "ob_voice_buttons", []):
            if rb.isChecked():
                picked = rb.text()
                break
        sentence = None
        try:
            from voice_assistant.core.gui_facade import (
                wizard_strings as _ws)

            sentence = _ws.sample_sentence(
                str(getattr(config, "preferred_language", "en-gb")
                    or "en-gb"))
        except Exception:  # noqa: BLE001 — English stands
            sentence = None
        if not sentence:
            sentence = ("Hello, I'm VYUK — your voice assistant. I can "
                        "help with your day, your files, and your computer.")
        try:
            from voice_assistant.core.gui_facade import speak_text as _speak

            result = _speak(sentence)
        except Exception:  # noqa: BLE001 — a failed sample says so
            if label is not None:
                label.setText(
                    "Couldn't play a sample — reading aloud isn't "
                    "available in this build.")
            return
        if label is not None:
            text = str(result or "")
            low = text.lower()
            if ("isn't available" in low or "not available" in low
                    or "failed" in low or "couldn't confirm" in low):
                label.setText(
                    "Couldn't play a sample — the PC's voice engine "
                    "didn't start here. You'll hear the cloud voice "
                    "properly on your first Connect.")
            elif picked:
                label.setText(
                    f"Playing a sample in the PC's voice — a stand-in "
                    f"for {picked} until the real voice is ready. "
                    f"You'll hear {picked} properly on your first "
                    f"Connect.")
            else:
                label.setText(
                    "Playing a sample in the PC's voice — a stand-in "
                    "until the real voice is ready. You'll hear the "
                    "cloud voice properly on your first Connect.")

    def _persist_voice_choice(self) -> None:
        """D-INST-08 (L-12): Finish makes the voice pick durable —
        one save_env_setting("VOICE_NAME") in .env, matching
        core/config_spec.py:187 — plus the in-process config field
        so this run agrees. Called by the flow's Finish step (see
        FlowMixin._next); the page itself only stages the pick, so
        Skip/close loses it like every other staged pick. No pick
        (no radios built) records nothing."""
        picked = None
        for rb in getattr(self, "ob_voice_buttons", []) or []:
            try:
                if rb.isChecked():
                    picked = rb.text()
                    break
            except Exception:  # noqa: BLE001 — an unreadable radio
                continue
        if not picked:
            return
        try:
            from voice_assistant.core.gui_facade import save_env_setting

            save_env_setting("VOICE_NAME", picked)
        except Exception:  # noqa: BLE001
            record = getattr(self, "_record_persist_failure", None)
            if callable(record):
                record("voice choice")
        try:
            config.voice_name = picked
        except Exception:  # noqa: BLE001 — the .env write stands
            pass

    def _build_spoken_test(self, layout) -> None:
        """Phase 2 (§2.5 Step 3): the first spoken test — one
        spoken command, answered by voice when the voice is ready,
        in text while it is still downloading. The mic meter +
        hear-back above are the ears check; this is the turn
        check. Built once, on the mic page."""
        head = QLabel("Try speaking")
        _font = head.font()
        _font.setBold(True)
        head.setFont(_font)
        layout.addWidget(head)
        prompt = QLabel(
            "Say \u201cWhat can you do?\u201d — VYUK answers by voice "
            "when the voice is ready, or in text while the voice is "
            "still downloading.")
        prompt.setObjectName("muted")
        prompt.setWordWrap(True)
        layout.addWidget(prompt)
        self._spoken_test_btn = QPushButton("Listen and answer")
        self._spoken_test_btn.setObjectName("chipBtn")
        self._spoken_test_btn.setAccessibleName("Try speaking")
        self._spoken_test_btn.clicked.connect(self._run_spoken_test)
        layout.addWidget(self._spoken_test_btn)
        self._spoken_test_status = QLabel("")
        self._spoken_test_status.setTextFormat(Qt.TextFormat.PlainText)
        self._spoken_test_status.setObjectName("muted")
        self._spoken_test_status.setWordWrap(True)
        self._spoken_test_status.setAccessibleName("Spoken test result")
        layout.addWidget(self._spoken_test_status)

    @staticmethod
    def _voice_downloading_line() -> str:
        """The honest fallback when the voice is not ready yet —
        the lite _getting_ready_line() pattern, extended to the
        wizard: the CURRENT pack stage named in plain words +
        real byte counts from pack_progress(), never a percentage
        that isn't known. Falls back to a plain line when the
        pack cannot be read."""
        try:
            from voice_assistant.core.gui_facade import local_assets

            progress = local_assets.pack_progress()
        except Exception:
            return ("Voice is not ready yet — VYUK answers in "
                    "text until setup finishes.")
        if not isinstance(progress, dict) \
                or progress.get("state") != "downloading":
            return ("Voice is not ready yet — its download has not "
                    "finished. VYUK answers in text until setup "
                    "finishes.")
        by_stage = _progress_by_stage(progress)
        for stage, plain in (("ears", "ears (speech recognition)"),
                             ("voice", "voice"),
                             ("brain", "brain")):
            info = by_stage.get(stage) or {}
            if info.get("state") == "downloading":
                try:
                    from voice_assistant.core.gui_facade import format_bytes

                    done_b = _bounded_bytes(info.get("done_bytes"))
                    total = info.get("total_bytes")
                    if total:
                        return (f"Voice is still downloading — the {plain} "
                                f"is {format_bytes(done_b)} of "
                                f"{format_bytes(_bounded_bytes(total))} so far. VYUK "
                                "answers in text until it lands.")
                    if done_b:
                        return (f"Voice is still downloading — the {plain} "
                                f"is {format_bytes(done_b)} in so far. "
                                "VYUK answers in text until it lands.")
                except Exception:  # noqa: BLE001 — the plain stage line
                    pass
                return (f"Voice is still downloading — the {plain} is "
                        "still landing. VYUK answers in text until it "
                        "lands.")
        return ("Voice is not ready yet — VYUK answers in text "
                "until setup finishes.")

    def _voice_ready_for_test(self) -> bool:
        """True when a spoken reply can actually be spoken: the
        on-device voice is ready, or the cloud voice is (signed
        in with Google). Neither is a playback proof — playback
        is the reply's job, and a failed playback says so in
        text instead of pretending."""
        try:
            from voice_assistant.core.gui_facade import local_assets

            if local_assets.voice_ready() is True:
                return True
        except Exception:  # noqa: BLE001 — fall through to the cloud
            pass
        try:
            from voice_assistant.core.gui_facade import (
                gemini_oauth as _oauth)

            return _oauth.is_signed_in() is True
        except Exception:  # noqa: BLE001 — unreadable reads as unready
            return False

    @staticmethod
    def _spoken_test_reply(heard: str) -> str:
        """The spoken test's answer: the capabilities line for
        "what can you do", a plain acknowledgement otherwise.
        Never a fake transcript — `heard` is the real STT text."""
        heard = _clean_echo(heard, 200)
        low = heard.lower()
        if "what can you do" in low:
            return ("I can open apps, read your screen, handle files, "
                    "check your mail and calendar, and answer questions "
                    "— just talk to me.")
        return (f"Heard you — \u201c{heard}\u201d. Say \u201cWhat can you "
                "do?\u201d and I'll show you what I can do.")

    def _run_spoken_test(self) -> str:
        """One spoken test turn. Returns the branch taken ("heard" |
        "downloading" | "nothing-heard" | "unheard" | "mic-off") so
        tests can pin it without a microphone. The status label
        always carries the same words the return names.

        Mic off -> the exact fix path. Ears or voice not ready ->
        the answer in text plus the downloading line (never
        silence, never a fake voice). Both ready -> transcribe
        what the mic heard recently and speak the reply; nothing
        heard, or nothing understood, says so and invites another
        try. The transcription runs synchronously on this button
        press (a few seconds of audio, one Whisper pass) — the
        status says so first, so the pause is never a dead UI."""
        status = getattr(self, "_spoken_test_status", None)

        def _say(text: str, result: str) -> str:
            if status is not None:
                status.setText(text)
            return result

        if getattr(self, "mic_state", "unknown") not in (
                "granted", "session"):
            return _say(
                "The microphone is switched off. Switch it on in "
                "Settings → Privacy → Microphone, then try again.",
                "mic-off")
        try:
            from voice_assistant.core.gui_facade import local_assets

            ears_ready = local_assets.whisper_ready() is True
        except Exception:  # noqa: BLE001 — unready reads as downloading
            ears_ready = False
        if not ears_ready or not self._voice_ready_for_test():
            reply = self._spoken_test_reply("What can you do?")
            return _say(reply + " " + self._voice_downloading_line(),
                        "downloading")
        if status is not None:
            status.setText("Listening — transcribing what you said…")
            try:
                from PySide6.QtWidgets import QApplication

                QApplication.processEvents()
            except Exception:  # noqa: BLE001 — the label stands anyway
                pass
        try:
            chunks = audio_manager.get_recent_mic_audio(seconds=5.0)
        except Exception:  # noqa: BLE001 — a dead mic read is "nothing"
            chunks = []
        pcm = b""
        try:
            import numpy as np

            mono = []
            for chunk in chunks or []:
                arr = np.asarray(chunk)
                if arr.ndim == 2:
                    arr = arr[:, 0]
                mono.append(arr.astype(np.int16))
            if mono:
                pcm = np.concatenate(mono).tobytes()
        except Exception:  # noqa: BLE001 — no audio, no transcript
            pcm = b""
        if not pcm or not any(pcm):
            return _say(
                "Nothing heard yet — press Test microphone, speak, "
                "then try again.",
                "nothing-heard")
        btn = getattr(self, "_spoken_test_btn", None)
        if btn is not None:
            btn.setEnabled(False)
        outcome = {}

        def _work():
            try:
                from voice_assistant.core.voice import asr as _asr

                raw = _asr.transcribe_text(pcm)
                heard = raw.strip() if isinstance(raw, str) else ""
            except Exception:
                heard = ""
            if not heard:
                outcome["text"] = (
                    "Couldn't make out what was said — speak a "
                    "little louder, then try again.")
                return
            reply = self._spoken_test_reply(heard)
            try:
                from voice_assistant.core.gui_facade import (
                    speak_text as _speak)
                result = _speak(reply)
            except Exception:
                result = ""
            low = str(result or "").lower()
            spoken = isinstance(result, str) and not any(
                w in low for w in (
                    "isn't available", "not available", "failed",
                    "couldn't confirm"))
            if spoken:
                outcome["text"] = f"Heard: \u201c{heard}\u201d — {reply}"
            else:
                outcome["text"] = (
                    f"Heard: \u201c{heard}\u201d — {reply} (Spoken "
                    "aloud isn't available right now, so the reply "
                    "is in text.)")

        def _poll():
            if "text" not in outcome:
                QTimer.singleShot(200, _poll)
                return
            try:
                if btn is not None:
                    btn.setEnabled(True)
                if status is not None:
                    status.setText(outcome["text"])
            except RuntimeError:
                pass

        threading.Thread(target=_work, daemon=True).start()
        QTimer.singleShot(200, _poll)
        return "listening"

    def _refresh_download_status(self) -> None:
        """D-INST-05: the one-line background-download status on
        Step 3 — real stage + real byte counts from
        pack_progress(), never a fake percentage. Hidden when the
        pack is complete (nothing downloading) or unreadable."""
        label = getattr(self, "_download_status", None)
        if label is None:
            return
        try:
            from voice_assistant.core.gui_facade import local_assets

            progress = local_assets.pack_progress()
        except Exception:  # noqa: BLE001 — hidden, never a stale line
            label.setVisible(False)
            return
        if isinstance(progress, dict) and progress.get("complete") is True:
            label.setVisible(False)
            return
        # Installer Phase 3 (F3): the wake word ("Hey VYUK")
        # needs the Vosk model, which lands with the voice stage
        # of this same download — until it does, the mic button
        # is the way to talk, and this status line says so. The
        # note is one grounded sentence from core/degradation
        # (arriving / paused / didn't-finish, or "" when there
        # is nothing honest to say); a failure to read it never
        # hides the download status itself.
        try:
            from voice_assistant.core.gui_facade import (
                degradation as _degradation)

            wake_note = _clean_echo(
                _degradation.wake_word_note(), 300)
        except Exception:  # noqa: BLE001 — status stands without it
            wake_note = ""
        by_stage = _progress_by_stage(progress)
        for stage, plain in (("ears", "ears"), ("voice", "voice"),
                             ("brain", "brain")):
            info = by_stage.get(stage) or {}
            if info.get("state") == "downloading":
                try:
                    from voice_assistant.core.gui_facade import format_bytes

                    done_b = _bounded_bytes(info.get("done_bytes"))
                    total = info.get("total_bytes")
                    if total:
                        text = (f"Downloading in the background — {plain}: "
                                f"{format_bytes(done_b)} of "
                                f"{format_bytes(_bounded_bytes(total))}.")
                    elif done_b:
                        text = (f"Downloading in the background — {plain}: "
                                f"{format_bytes(done_b)} so far.")
                    else:
                        text = (f"Downloading in the background — "
                                f"{plain} still landing.")
                except Exception:  # noqa: BLE001 — the plain stage line
                    text = (f"Downloading in the background — {plain} "
                            "still landing.")
                if wake_note:
                    text += " " + wake_note
                label.setText(text)
                label.setVisible(True)
                return
        _state = progress.get("state") \
            if isinstance(progress, dict) else None
        if _state == "downloading":
            _fallback = ("Downloading in the background — the "
                         "one-time setup is still landing.")
        elif _state == "paused":
            _fallback = ("Setup download paused — resume it in "
                         "Settings, on the brain card.")
        elif _state in ("failed", "error"):
            _fallback = ("Setup download failed — retry it in "
                         "Settings, on the brain card.")
        else:
            _fallback = ("Setup download has not started yet — "
                         "start it in Settings, on the brain card.")
        label.setText(_fallback
                      + (f" {wake_note}" if wake_note else ""))
        label.setVisible(True)

    def _build_language_radios(self, layout) -> None:
        """P5: the language picker controls — the radios and the
        scope note. Shared by the deferred language page and the
        hello page (step 1), which is built after it, so the
        hello page's controls are the ones _next reads. The scope
        note is the wizard_strings constant, never a retyped
        copy, so the suite pins the exact words the user reads."""
        current = str(getattr(config, "preferred_language", "en-gb")
                      or "en-gb")
        self.ob_language_buttons: list[QRadioButton] = []

        def _pick_language(code: str) -> None:
            try:
                from voice_assistant.core.gui_facade import (
                    apply_language_session)

                apply_language_session(code)
            except Exception:  # noqa: BLE001 — the pick stands
                pass
            try:
                self._apply_wizard_language()
            except Exception:  # noqa: BLE001 — chrome is a nicety
                pass

        for entry in LANGUAGES:
            rb = QRadioButton(entry.label)
            rb.setStyleSheet(
                f"QRadioButton {{ padding: 6px 12px; background: {GLASS};"
                f" border: 1px solid {BORDER};"
                f" border-radius: {RADIUS_BTN}px; }}")
            rb.setChecked(entry.code == current)
            rb.setProperty("language_code", entry.code)
            rb.toggled.connect(
                lambda _checked, _code=entry.code: (
                    _pick_language(_code) if _checked else None))
            self.ob_language_buttons.append(rb)
            layout.addWidget(rb)
        # Loophole batch 7 (#17): the scope note — what the pick
        # does and does not translate, stated on the page itself.
        self.ob_language_scope_note = QLabel(
            _wizard_strings.LANGUAGE_PAGE_SCOPE_NOTE)
        self.ob_language_scope_note.setObjectName("muted")
        self.ob_language_scope_note.setWordWrap(True)
        self.ob_language_scope_note.setAccessibleName(
            "Language scope note")
        layout.addWidget(self.ob_language_scope_note)

    def _page_language(self) -> QWidget:
        # v5.41: the home-language step. The pick becomes the home
        # language — its curated Kokoro voice (core/languages)
        # becomes the voice VYUK answers in by default.
        # Round-3 wizard expansion: this is the FIRST page of the
        # main flow, not a detour page — and the pick applies to
        # the session at once (apply_language_session sets the
        # in-process language + voice and re-labels the wizard
        # chrome, so the nav buttons and stage names follow it).
        # The durable write still happens only at Finish (see _next),
        # exactly like the brain choice: Skip records nothing,
        # and installs that already onboarded never see it again.
        # Loophole batch 7 (#17): the chrome is ALL that follows
        # the pick — page titles and bodies stay English. The old
        # comment here said "the rest of the wizard follows it";
        # it does not, and the page now says so plainly (the
        # scope note below), instead of letting the pick imply a
        # fully translated wizard.
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addWidget(self._title_block(
            "Which language do you prefer?",
            "The language VYUK speaks and answers in by default. "
            "When a reply comes out in another language, VYUK "
            "switches voices on its own — and you can change this "
            "any time in Settings."))
        self._build_language_radios(layout)
        layout.addStretch()
        return page

    def _build_name_field(self, layout) -> None:
        """P5: the name field controls — the edit and its note.
        Shared by the deferred name page and the hello page
        (step 1), which is built after it, so the hello page's
        field is the one _next reads. The name stages in
        _pending_name until Finish (like the brain pick) and then
        persists as USER_NAME in .env (see _persist_name_choice);
        leaving it blank records nothing."""
        self._name_edit = QLineEdit()
        self._name_edit.setMaxLength(60)
        self._name_edit.setPlaceholderText("Your first name")
        self._name_edit.setAccessibleName("Your name")
        try:
            stored = " ".join(
                str(getattr(config, "user_name", "") or "").split()
            )[:60].strip()
        except Exception:  # noqa: BLE001 — a blank field stands
            stored = ""
        if stored:
            self._name_edit.setText(stored)
            self._pending_name = stored
        self._name_edit.textChanged.connect(
            lambda text: setattr(
                self, "_pending_name", str(text or "").strip()))
        layout.addWidget(self._name_edit)
        note = QLabel(
            "Leave it blank and VYUK will greet you without a name — "
            "you can add it any time in Settings.")
        note.setObjectName("muted")
        note.setWordWrap(True)
        layout.addWidget(note)

    def _page_hello(self) -> QWidget:
        """P5 (D-ONBOARD): step 1 — Say hello. The orb, the
        honest time, the language picker and the name field, on
        one page. Built after the language and name pages, so
        its controls are the ones the flow reads; the deferred
        pages keep their own copies for Settings/deep links."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        try:
            from .visualizer import OrbVisualizer

            orb = OrbVisualizer(page)
            orb.set_state("IDLE")
            orb.setMinimumSize(170, 170)
            orb.setMaximumSize(240, 240)
            layout.addWidget(orb, alignment=Qt.AlignmentFlag.AlignCenter)
            self._hello_orb = orb
        except Exception:  # noqa: BLE001 — the title stands without it
            self._hello_orb = None
        if self._pack_incomplete():
            _hello_body = (
                "A calm voice assistant that listens, remembers, "
                "and gets things done - right from your desktop. "
                "Setup itself takes a few minutes. Continuing "
                "starts a one-time background download of "
                + self._pack_size_text() + ". VYUK keeps working "
                "while it downloads, and you can pause it. If "
                "this PC reports a metered connection, the "
                "download waits instead; VYUK cannot always "
                "tell, so on a capped connection use Download "
                "later below.")
        else:
            _hello_body = (
                "A calm voice assistant that listens, remembers, "
                "and gets things done - right from your desktop. "
                "Setup itself takes a few minutes.")
        layout.addWidget(self._title_block(
            f"Meet {config.assistant_name}", _hello_body))
        if self._pack_incomplete():
            self._download_later_checkbox = QCheckBox(
                "Download later - do not start the download now")
            self._download_later_checkbox.setAccessibleName(
                "Download the on-PC brain later")
            self._download_later_checkbox.toggled.connect(
                lambda checked: setattr(
                    self, "_download_deferred", bool(checked)))
            layout.addWidget(self._download_later_checkbox)
            _later_note = QLabel(
                "You can start it any time from Settings, on "
                "the brain card. Nothing else in setup changes.")
            _later_note.setObjectName("muted")
            _later_note.setWordWrap(True)
            layout.addWidget(_later_note)
        lang_head = QLabel("Language")
        _lfont = lang_head.font()
        _lfont.setBold(True)
        lang_head.setFont(_lfont)
        layout.addWidget(lang_head)
        self._build_language_radios(layout)
        name_head = QLabel("What should VYUK call you?")
        _nfont = name_head.font()
        _nfont.setBold(True)
        name_head.setFont(_nfont)
        layout.addWidget(name_head)
        from voice_assistant.core.gui_facade import privacy_copy
        name_note = QLabel(privacy_copy.NAME_PAGE_SUBTITLE)
        name_note.setObjectName("muted")
        name_note.setWordWrap(True)
        layout.addWidget(name_note)
        self._build_name_field(layout)
        layout.addStretch()
        return page

    def _page_name(self) -> QWidget:
        """Round-3 wizard expansion: the name ask — no name ask
        existed anywhere in the wizard (the detour "profile"
        page is a tool-profile picker, not a name ask). The name
        stages in _pending_name until Finish (like the brain
        pick) and then persists as USER_NAME in .env (see
        _persist_name_choice); the Home greeting and the
        briefing header read config.user_name. Leaving it blank
        records nothing — VYUK greets you without a name, and
        you can add it any time in Settings."""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        # L-31 (loophole batch 8): the subtitle lives in
        # core/privacy_copy.py (NAME_PAGE_SUBTITLE). "The name is
        # never shared anywhere" was false: the name rides the
        # memory block and the briefing tool result in a cloud turn.
        from voice_assistant.core.gui_facade import privacy_copy
        layout.addWidget(self._title_block(
            "What should VYUK call you?",
            privacy_copy.NAME_PAGE_SUBTITLE))
        self._build_name_field(layout)
        # Phase 2: the home-city field is gone from this step —
        # it lives in Settings → Privacy/region now. The wizard
        # never asks for it, and no dead field is left behind.
        layout.addStretch()
        return page

    def _page_mac_first_run(self) -> QWidget:
        """The Mac first-run guide page (darwin only).

        Built only on macOS (see gui/onboarding.py); first page
        of the permissions stage, so a first-run Mac user reads
        the Gatekeeper + permission steps in plain words BEFORE
        the system prompts fire on the ask pages that follow.
        Informational only — Continue moves on, nothing here
        grants anything and nothing here triggers a prompt.
        The lines come from mac_first_run_guide_lines() below,
        so the guide and the first-use prompts share one text.
        """
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self._title_block(
            "Before your Mac asks…",
            "Your Mac will ask you to allow a few things, one at "
            "a time, as VYUK first needs them. Each one is listed "
            "below in plain words — before the prompt appears — "
            "so nothing surprises you. Saying no to one only "
            "stops the feature that needed it; VYUK tells you "
            "where to turn it on later."))
        for line in mac_first_run_guide_lines():
            lbl = QLabel(line)
            lbl.setObjectName("muted")
            lbl.setWordWrap(True)
            layout.addWidget(lbl)
        layout.addStretch()
        return page

    def _record_walk_grant(self, pid: str, kind: str) -> None:
        """Note a grant made during this walk (pid -> "durable" |
        "session") for the permissions page's Take back."""
        grants = getattr(self, "_walk_grants", None)
        if not isinstance(grants, dict):
            grants = {}
            self._walk_grants = grants
        if pid not in first_run_asks.ASK_COPY \
                and pid != "microphone":
            return
        if kind not in ("durable", "session"):
            return
        grants[pid] = kind

    def _page_ask(self, permission_id: str) -> QWidget:
        """One just-in-time ask page (camera / screen / files).

        Phase 2: no longer a wizard page — the ask fires when the
        feature first needs it, through this same helper.

        One ask, one Yes, one Skip. The Yes writes through the
        Settings-only path (apply_permission_changes /
        add_folder with via="settings") on the tap — never on
        page entry. Skip writes nothing: the permission stays
        undecided (files: VYUK asks each time instead; camera /
        screen: stay off until switched on in Settings). The
        page carries ``ask_result`` ("unanswered" until answered)
        and ``chosen_folder`` (files only). Field-check #11: a
        page whose permission is already decided (an explicit
        granted/denied record in the store — a resumed wizard)
        hides the ask and names the state instead of re-asking,
        as the mic page already does; the state is read at build,
        and a resumed dialog builds fresh pages, so the read is
        current. Field-check fix #21: "decided" means an explicit
        record — get_state() fail-closes a missing camera record
        to "denied", which is NOT a decision (never-decided), so
        the ask still shows on a fresh install or when the store
        holds no camera record yet. A corrupt store still hides
        the ask (D2 no-ask-again, as the mic page does)."""
        if permission_id not in first_run_asks.ASK_COPY:
            raise ValueError("unknown permission ask")
        copy = first_run_asks.ASK_COPY[permission_id]
        page = QWidget()
        page.permission_id = permission_id
        page.ask_result = "unanswered"
        page.chosen_folder = ""
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        layout.addWidget(self._title_block(copy["title"], copy["body"]))
        row = QHBoxLayout()
        row.setSpacing(8)
        yes_label = str(copy["buttons"][0])
        yes_btn = QPushButton(yes_label)
        yes_btn.setObjectName("primaryBtn")
        yes_btn.setAccessibleName(yes_label)
        yes_btn.clicked.connect(
            lambda _checked=False, p=page, pid=permission_id:
                self._on_ask_answer(p, pid, "yes"))
        row.addWidget(yes_btn)
        skip_btn = QPushButton("Not now")
        skip_btn.setObjectName("chipBtn")
        skip_btn.setAccessibleName("Not now")
        skip_btn.clicked.connect(
            lambda _checked=False, p=page, pid=permission_id:
                self._on_ask_answer(p, pid, "skip"))
        row.addWidget(skip_btn)
        row.addStretch()
        layout.addLayout(row)
        confirm = QLabel("")
        confirm.setTextFormat(Qt.TextFormat.PlainText)
        confirm.setObjectName("muted")
        confirm.setWordWrap(True)
        confirm.setAccessibleName("Ask answer")
        confirm.setVisible(False)
        layout.addWidget(confirm)
        page._confirm_label = confirm
        page._yes_button = yes_btn
        page._skip_button = skip_btn
        try:
            _state = permission_grants.get_state(permission_id)
            _decided = not permission_grants.permission_never_decided(
                permission_id)
        except Exception:  # noqa: BLE001 — undecided reads as ask
            _state = "unknown"
            _decided = False
        if _state in ("granted", "denied") and _decided:
            # Already decided — hide the ask, name the state.
            confirm.setText(self._decided_ask_line(
                permission_id, _state))
            confirm.setVisible(True)
            self._hide_ask_buttons(page)
        layout.addStretch()
        return page

    @staticmethod
    def _decided_ask_line(permission_id: str, state: str) -> str:
        """The state line for an already-decided ask page (#11).

        Mirrors the Yes-confirm wording, so a resumed wizard
        reads the same as a just-answered one."""
        if permission_id == "camera":
            if state == "granted":
                return ("Done — camera permission is already on. "
                        "If no camera is connected, connect one "
                        "before using it. You can "
                        "switch it off any time in Settings → "
                        "Permissions.")
            return ("The camera is switched off. You can switch it "
                    "on any time in Settings → Permissions.")
        if permission_id == "screen":
            if state == "granted":
                return ("Done — VYUK can already keep what is on screen. "
                        "You can switch it off any time in Settings → "
                        "Permissions.")
            return ("Keeping what is on screen is switched off. "
                    "You can switch it on any time in Settings → "
                    "Permissions.")
        if permission_id == "files":
            if state == "granted":
                return ("Done — VYUK can already use your files. You can "
                        "add more folders later in Settings → Permissions.")
            return ("Files are switched off. You can switch them on any "
                    "time in Settings → Permissions.")
        return ("That permission isn't recognised — nothing was "
                "switched on.")

    @staticmethod
    def _hide_ask_buttons(page) -> None:
        for attr in ("_yes_button", "_skip_button"):
            btn = getattr(page, attr, None)
            if btn is not None:
                btn.setVisible(False)

    def _on_ask_answer(self, page, permission_id: str,
                       answer: str) -> str:
        """Apply one ask answer. Returns the result
        ("granted" | "folder" | "skipped" | "failed") and shows
        the confirmation line. A failed write keeps the buttons
        visible so the user can retry; a skip or a grant hides
        them — the ask is answered either way."""
        confirm = getattr(page, "_confirm_label", None)
        if permission_id not in first_run_asks.ASK_COPY:
            page.ask_result = "failed"
            if confirm is not None:
                confirm.setText(
                    "That permission isn't recognised — nothing "
                    "was switched on.")
                confirm.setVisible(True)
            return "failed"
        if getattr(page, "ask_result", "unanswered") in (
                "granted", "folder", "skipped"):
            return page.ask_result

        def _say(text: str) -> None:
            if confirm is not None:
                confirm.setText(text)
                confirm.setVisible(True)

        if answer not in ("yes", "skip"):
            page.ask_result = "failed"
            _say("That answer wasn't recognised — nothing was "
                 "switched on. Use the buttons above, or switch "
                 "it on in Settings → Permissions.")
            return "failed"
        if answer == "skip":
            page.ask_result = "skipped"
            if permission_id == "files":
                _say("Not now — skipped. VYUK will ask you each time "
                     "instead.")
            else:
                _say("Not now — skipped. You can switch it on any "
                     "time in Settings → Permissions.")
            self._hide_ask_buttons(page)
            return "skipped"
        if permission_id == "files":
            folder = _pick_folder(self)
            if not isinstance(folder, str) or not folder.strip() \
                    or len(folder) > 4096 or "\x00" in folder:
                # Picker cancelled — a skip, not a grant.
                page.ask_result = "skipped"
                _say("No folder picked — skipped. VYUK will ask you "
                     "each time instead.")
                self._hide_ask_buttons(page)
                return "skipped"
            try:
                ok = permission_grants.add_folder(
                    folder, via="settings") is True
            except Exception:  # noqa: BLE001 — a failed add says so
                ok = False
            if not ok:
                page.ask_result = "failed"
                _say("Couldn't add that folder — try Settings → "
                     "Permissions.")
                return "failed"
            # Field-check #8: the folder alone grants nothing —
            # the permission is the gate, and the confirm below
            # claims "VYUK can use" the folder. Grant files too,
            # through the same Settings-only path the
            # camera/screen Yes uses (NOT grant_folder_and_files:
            # its only caller is the confirm dialog's folder
            # button, pinned by the rethink-Build-4 suite).
            try:
                from .pf_permissions import apply_permission_changes

                record = apply_permission_changes(
                    [], {"files": "granted"}, how="first-run setup")
                granted_ok = "files" not in (record.get("failed") or {})
            except Exception:  # noqa: BLE001 — a failed flip says so
                granted_ok = False
            if not granted_ok:
                page.ask_result = "failed"
                _say("Folder added, but the files permission "
                     "didn't switch on — try Settings → "
                     "Permissions.")
                return "failed"
            page.ask_result = "folder"
            page.chosen_folder = folder
            self._record_walk_grant("files", "durable")
            _say(f"Done — VYUK can use {_clean_echo(folder, 300)}. "
                 "You can add more "
                 "later in Settings → Permissions.")
            self._hide_ask_buttons(page)
            return "folder"
        try:
            from .pf_permissions import apply_permission_changes

            record = apply_permission_changes(
                [], {permission_id: "granted"},
                how="first-run setup")
            ok = permission_id not in (record.get("failed") or {})
        except Exception:  # noqa: BLE001 — a failed flip says so
            ok = False
        if not ok:
            page.ask_result = "failed"
            _say("Couldn't switch it on — try Settings → "
                 "Permissions.")
            return "failed"
        page.ask_result = "granted"
        self._record_walk_grant(permission_id, "durable")
        if permission_id == "camera":
            _say("Done — camera permission is on. If no camera is connected, connect one before using it. You can switch it off "
                 "any time in Settings → Permissions.")
        elif permission_id == "screen":
            _say("Done — VYUK can keep what is on screen. You can "
                 "switch it off any time in Settings → Permissions.")
        else:
            _say("Done — switched on. You can switch it off any "
                 "time in Settings → Permissions.")
        self._hide_ask_buttons(page)
        return "granted"

    def _open_onboarding_mic_settings(self) -> None:
        """User-pressed path to the Permissions page (B6).

        Emits open_permissions_requested (the main window shows
        the Permissions page, stack 4 — the same page the
        first-use mic ask opens) and accepts the dialog, so the
        page is visible instead of hidden behind the modal
        dialog. Never grants, never flips, never pops the
        first-use ask."""
        sig = getattr(self, "open_permissions_requested", None)
        try:
            if sig is not None:
                sig.emit()
        except Exception:  # noqa: BLE001 — the dialog still closes
            pass
        try:
            self.accept()
        except Exception:  # noqa: BLE001 — never break onboarding
            pass

    @staticmethod
    def _pack_incomplete() -> bool:
        """True when any pack piece is still missing — pure pack
        state (v5.23: the brain choice hasn't been persisted yet at
        dialog build time, so the old engine check no longer belongs
        here; whether the Setting up page APPLIES is the flow's
        decision, in _page_applies). Any failure reads as "no page"
        — onboarding must never break on a progress check."""
        try:
            from voice_assistant.core.gui_facade import local_assets

            return not (local_assets.whisper_ready() is True
                        and local_assets.voice_ready() is True
                        and local_assets.brain_ready() is True)
        except Exception:  # noqa: BLE001
            return False

    @staticmethod
    def _setup_body_text(done: bool) -> str:
        if done is True:
            return "All set — VYUK is at its best."
        size_clause = ""
        try:
            from voice_assistant.core.gui_facade import local_assets

            eff = local_assets.effective_model()
            tier = local_assets.MODEL_TIERS.get(eff.get("tier") or "")
            gb = float(tier["gb"]) if isinstance(tier, dict) else 0
            if tier and gb == gb and 0 < gb <= 100:
                size_clause = (
                    " - about %g GB for the brain on %s, plus "
                    "smaller ears and voice downloads"
                    % (gb, str(eff.get("tier") or "")[:40].capitalize()))
        except Exception:  # noqa: BLE001 — the size is a nicety
            size_clause = ""
        # Commercial Phase 2: a Lite-bundled install on a PC that
        # qualifies for a bigger brain says so here, with the plain
        # fact that Lite keeps working until the bigger one lands.
        # The upgrade line is a nicety — any failure leaves the
        # body text exactly as it was.
        upgrade_clause = ""
        try:
            from voice_assistant.core.gui_facade import install_polish
            from voice_assistant.core.gui_facade import local_assets as _la

            bundled_path = _la.bundled_model_path()
            bundled_tier = (install_polish.tier_of_filename(
                bundled_path.name) if bundled_path is not None else None)
            eff2 = _la.effective_model()
            ram_tier = _la.auto_tier_for_ram(_la.total_ram_gb())
            downloaded_tier = None if _la.model_is_bundled() \
                else eff2.get("tier")
            line = install_polish.upgrade_line(
                bundled_tier=bundled_tier, ram_tier=ram_tier,
                downloaded_tier=downloaded_tier)
            if line:
                upgrade_clause = " " + line
        except Exception:  # noqa: BLE001 — the upgrade line is a nicety
            upgrade_clause = ""
        return (f"One-time setup{size_clause}. VYUK already works while "
                "this finishes; waiting here just means VYUK is at its "
                "best from your first word." + upgrade_clause)

    def _page_setup(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        title = QLabel("Setting up")
        title.setObjectName("pageTitle")
        layout.addWidget(title)
        self.setup_body = QLabel(self._setup_body_text(done=False))
        self.setup_body.setObjectName("muted")
        self.setup_body.setWordWrap(True)
        layout.addWidget(self.setup_body)
        # Phase 2: this page is a status view, not a wait — the
        # download runs in the background and the app opens
        # either way.
        setup_note = QLabel(
            "Downloading in the background — this is a status view, "
            "not a wait. VYUK already works while it finishes.")
        setup_note.setTextFormat(Qt.TextFormat.PlainText)
        setup_note.setObjectName("muted")
        setup_note.setWordWrap(True)
        self.setup_note = setup_note
        layout.addWidget(setup_note)
        self._setup_rows = {}
        for stage, name in (("ears", "Ears — speech recognition"),
                            ("voice", "Voice"),
                            ("brain", "Brain")):
            row = QHBoxLayout()
            name_lbl = QLabel(name)
            state_lbl = QLabel("Waiting")
            state_lbl.setObjectName("muted")
            state_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
            row.addWidget(name_lbl)
            row.addStretch()
            row.addWidget(state_lbl)
            layout.addLayout(row)
            self._setup_rows[stage] = state_lbl
        self.setup_progress = QProgressBar()
        self.setup_progress.setAccessibleName(
            "Offline setup progress")
        self.setup_progress.setRange(0, 100)
        self.setup_progress.setValue(0)
        self.setup_progress.setTextVisible(False)
        self.setup_progress.setFixedHeight(8)
        self.setup_progress.setStyleSheet(
            f"QProgressBar {{ background: {GLASS}; border: none;"
            f" border-radius: {RADIUS_BTN}px; }}"
            f"QProgressBar::chunk {{ background: {ACCENT};"
            f" border-radius: {RADIUS_BTN}px; }}")
        layout.addWidget(self.setup_progress)
        # P5: a visible Pause during the download — the audit's
        # "Pause built then hidden" gap, in the wizard. Pause is
        # cancel-with-resume (the Settings card's
        # _pause_offline_download does the same): the download
        # resumes where it left off, and the stage rows repaint
        # to Paused on the next poll.
        self.btn_setup_pause = QPushButton("Pause download")
        self.btn_setup_pause.setObjectName("chipBtn")
        self.btn_setup_pause.setMinimumHeight(34)
        self.btn_setup_pause.clicked.connect(self._pause_setup_download)
        self.btn_setup_pause.setVisible(False)
        layout.addWidget(self.btn_setup_pause)
        # v4.2: rotating feature cards BELOW the stage rows — the
        # first-run wait is the one moment a new user is watching, so
        # the page cycles through what VYUK can do while the pack
        # lands. Phase G: the card area is labelled as what it is —
        # a SIMULATED showcase (descriptions of capabilities, not a
        # live demo), so nothing here reads as a real turn.
        self.setup_showcase_tag = QLabel(
            "SIMULATED SHOWCASE — descriptions of what VYUK can do, "
            "not a live demo.")
        self.setup_showcase_tag.setObjectName("muted")
        self.setup_showcase_tag.setWordWrap(True)
        layout.addWidget(self.setup_showcase_tag)
        self.setup_feature_card = QWidget()
        self.setup_feature_card.setStyleSheet(
            f"QWidget {{ background: {GLASS};"
            f" border: 1px solid {BORDER};"
            f" border-radius: {RADIUS_CARD}px; }}")
        card_layout = QVBoxLayout(self.setup_feature_card)
        card_layout.setContentsMargins(14, 10, 14, 10)
        card_layout.setSpacing(4)
        self.setup_feature_title = QLabel("")
        self.setup_feature_title.setStyleSheet(
            "background: transparent; border: none; font-weight: 600;")
        card_layout.addWidget(self.setup_feature_title)
        self.setup_feature_body = QLabel("")
        self.setup_feature_body.setObjectName("muted")
        self.setup_feature_body.setWordWrap(True)
        self.setup_feature_body.setStyleSheet(
            "background: transparent; border: none;")
        card_layout.addWidget(self.setup_feature_body)
        self.setup_feature_indicator = QLabel("")
        self.setup_feature_indicator.setObjectName("cardHint")
        self.setup_feature_indicator.setStyleSheet(
            "background: transparent; border: none; letter-spacing: 3px;")
        card_layout.addWidget(self.setup_feature_indicator)
        layout.addWidget(self.setup_feature_card)
        self._show_feature_card(0)
        layout.addStretch()
        self._refresh_setup_page()
        return page

    def _show_feature_card(self, index: int):
        """Shows feature card `index` (wraps around) in the Setting
        up page's card area: title, one line, and the dot indicator."""
        cards = self.FEATURE_CARDS
        self._feature_index = index % len(cards)
        title, body = cards[self._feature_index]
        self.setup_feature_title.setText(title)
        self.setup_feature_body.setText(body)
        self.setup_feature_indicator.setText(
            " ".join("●" if i == self._feature_index else "○"
                     for i in range(len(cards))))

    def _advance_feature_card(self):
        self._show_feature_card(self._feature_index + 1)

    def _refresh_setup_page(self):
        """Repaints the Setting up page from pack_progress() — real
        stage states and byte-derived percentages only."""
        rows = getattr(self, "_setup_rows", None)
        if not rows:
            return
        try:
            from voice_assistant.core.gui_facade import local_assets

            progress = local_assets.pack_progress()
        except Exception:  # noqa: BLE001 — a broken probe leaves the page as-is
            return
        by_stage = _progress_by_stage(progress)
        for stage, lbl in rows.items():
            info = by_stage.get(stage) or {}
            state = info.get("state", "waiting")
            if not isinstance(state, str):
                state = "waiting"
            state = state.strip().lower()
            pct = _bounded_pct(info.get("pct"))
            if state == "done":
                text = "✓ Done"
            elif info.get("error"):
                text = "Failed — retry in Settings, on the brain card"
            elif state == "paused":
                text = "Paused"
            elif state in ("downloading", "partial"):
                # Commercial Phase 2: real byte counts next to the
                # percentage — "Downloading… 812 MB of 2.5 GB (32%)".
                # A stage with no known total says how much has
                # landed instead of inventing a number; any failure
                # here falls back to the old percentage-only text.
                try:
                    from voice_assistant.core.gui_facade import format_bytes

                    verb = ("Downloading…" if state == "downloading"
                            else "Partly downloaded…")
                    total = info.get("total_bytes")
                    done_b = _bounded_bytes(info.get("done_bytes"))
                    if total:
                        pct_text = (f" ({pct}%)"
                                    if pct is not None else "")
                        text = (f"{verb} {format_bytes(done_b)} of "
                                f"{format_bytes(_bounded_bytes(total))}{pct_text}")
                    elif done_b:
                        text = f"{verb} {format_bytes(done_b)} so far"
                    else:
                        text = verb
                except Exception:  # noqa: BLE001 — fall back, never break the page
                    text = (f"Downloading… {pct}%" if pct is not None
                            else "Downloading…")
            else:
                text = "Waiting"
            lbl.setText(text)
        overall = _bounded_pct(progress.get("overall_pct")) \
            if isinstance(progress, dict) else None
        if overall is None:
            self.setup_progress.setRange(0, 0)
        else:
            self.setup_progress.setRange(0, 100)
            self.setup_progress.setValue(overall)
        if isinstance(progress, dict) and progress.get("complete") is True:
            self.setup_body.setText(self._setup_body_text(done=True))
        note = getattr(self, "setup_note", None)
        if note is not None:
            top = progress.get("state") \
                if isinstance(progress, dict) else None
            any_error = any((by_stage.get(s) or {}).get("error")
                            for s in rows)
            if isinstance(progress, dict) and progress.get("complete") is True:
                note.setText("Setup download finished.")
            elif top in ("failed", "error") or any_error:
                detail = _clean_echo(progress.get("last_error"), 300)
                note.setText(
                    "Setup download failed"
                    + (f": {detail}" if detail else "")
                    + " Check your connection and free disk space, "
                    "then retry it in Settings, on the brain card. "
                    "You can finish setup now; the parts that need "
                    "the download stay off until it lands.")
            elif top == "paused":
                note.setText(
                    "Setup download paused — resume it in Settings, "
                    "on the brain card. You can finish setup now.")
            elif top == "downloading":
                note.setText(
                    "Downloading in the background — this is a "
                    "status view, not a wait. VYUK already works "
                    "while it finishes.")
            else:
                note.setText(
                    "Setup download has not started yet — start it "
                    "in Settings, on the brain card. You can finish "
                    "setup now.")
        # P5: Pause shows only while a stage is actually
        # downloading — never on a finished or waiting page.
        pause = getattr(self, "btn_setup_pause", None)
        if pause is not None:
            _running = (isinstance(progress, dict)
                        and progress.get("state") == "downloading"
                        and progress.get("complete") is not True and any(
                (by_stage.get(s) or {}).get("state")
                in ("downloading", "partial")
                for s in ("ears", "voice", "brain")))
            pause.setVisible(_running)

    def _pause_setup_download(self):
        """Pause the pack download (cancel-with-resume, like the
        Settings card): the manager resumes where it left off,
        and the stage rows repaint to Paused on the next poll."""
        try:
            from voice_assistant.core.gui_facade import downloads

            downloads.cancel()
        except Exception:  # noqa: BLE001 — the rows still say Paused
            pass
        self._refresh_setup_page()

    # Phase 4: _page_done was here (Step 4 orb moment). REMOVED —
    # the Done moment lives on Home now (first_task_done_card in
    # gui/window_home_hud.py), set on first-task success, not in
    # the wizard. The Wave-9 first-run proof widget was already
    # absent from the Done page (P5 removed it — Phase 2 log §2):
    # there was no widget remnant to remove here. The only W9
    # remnant in this file is the _w9_mic_peak counter in
    # _update_mic_level (mic page) — proof-run evidence
    # collection, not a widget, and it stays. Do not re-add a
    # Done page here: the wizard ends at Step 3 (voice), and the
    # integration that drops the first_task step from
    # gui/onboarding.py / gui/onboarding_flow.py owns the step
    # map (see the Phase 4 slice-A report).
