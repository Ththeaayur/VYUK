"""Settings redesign (2026-11-16, §4a + R3): the Connect screen.

One screen, one meaning (§6.4): the free Google sign-in — the
same one-tap consent as onboarding Step 2 and Settings → How
VYUK thinks. The same screen is reachable in one tap from Home
and deep-linked from every "can't reach the cloud" error — the
pain recurs whenever the connection breaks, so the repair flow
is where it recurs.

No key box lives here any more (P5): provider keys live only
in Settings → Advanced → "Your own model keys" (Phase 11), and
this dialog carries only the one-line signpost pointing there.
The word "Connect" is never used for key entry.

The pure helpers below (key_test_verdict, diagnose_key) stay:
they are the shared plain-words wording for a key test, pinned
by the suites and reused by the Advanced key rows. This dialog
no longer calls them — it signs in, tests the sign-in, and
signs out, through the same Google consent the wizard runs.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from .plain_error import plain_error_text
from .design_system.dialogs import HudDialog

def key_test_verdict(kind: str, message: str,
                     provider: str = "gemini") -> str:
    """One honest sentence for a key-test verdict kind.

    Pure (no Qt, no network): kind + the diagnostic's message
    in, plain words out. The "ok" and "model" kinds carry
    their detail in the message; every other kind has a fixed
    plain-words line. The provider names the fixed lines
    (Gemini's name Google; a BYOK provider names itself).
    """
    kind = (kind or "").strip().lower()
    message = (message or "").strip()
    provider = (provider or "gemini").strip().lower()
    display = "Google"
    if provider != "gemini":
        try:
            from voice_assistant.core.gui_facade import (
                TEXT_PROVIDER_TABLE as _table)

            row = _table.get(provider)
            display = str(row["display"]) if row else provider
        except Exception:  # noqa: BLE001
            display = provider
    if kind == "ok":
        return message or "Key works — connected."
    if kind == "model":
        if provider == "gemini" and ("live voice" in message.lower()
                                     or "bidi" in message.lower()):
            return ("Key works for normal requests, but Google "
                    "refused it for live voice. Pick another "
                    "voice option, or sign in again.")
        if provider == "gemini":
            return ("Key works, but that voice option is not "
                    "available. VYUK will try another when you "
                    "connect.")
        return message or ("Key works, but that voice option "
                           "is not available. Pick another in "
                           "Settings.")
    if kind == "auth":
        if "not signed in" in message.lower():
            return ("Not signed in with Google yet. Sign in, "
                    "then test again.")
        if provider == "gemini":
            return ("Google rejected that key. Paste it again "
                    "carefully, or sign in with Google instead.")
        return (f"{display} rejected that key. Paste it again "
                "carefully.")
    if kind == "network":
        return (f"VYUK could not reach {display} from this "
                "PC. Check the internet connection, then test "
                "again.")
    if kind == "quota":
        if provider == "gemini":
            return ("The cloud voice allowance is used up for "
                    "now. Wait a while, or use the on-device "
                    "brain meanwhile.")
        return (f"The {display} allowance is used up for now. "
                "Wait a while, or check the key in Settings.")
    if kind == "library":
        if provider == "gemini":
            return ("Part of VYUK needed for the cloud brain "
                    "is missing, so the key cannot be tested "
                    "here. Reinstall VYUK, then test again.")
        return ("The key check is not available in this "
                "build. Reinstall VYUK, then test again.")
    if message:
        from .plain_error import sanitize_error_text

        clean = sanitize_error_text(message, limit=160)
        if clean:
            return "VYUK could not verify the key. " + clean
    return ("VYUK could not verify the key. Check the "
            "connection, then test again.")


def diagnose_key(key: str, provider: str = "gemini"):
    """Run the key check synchronously (the caller threads it).

    Returns (kind, message) — kind in ok/auth/network/quota/
    model/library/unknown. Never raises: a broken probe reads
    as "unknown" with the error as its message.
    """
    key = (key or "").strip()
    provider = (provider or "gemini").strip().lower()
    if not key:
        return "unknown", ""
    try:
        if provider != "gemini":
            # Wave 2 Track A (Phase 11, 11-7): every BYOK provider
            # validates through the one validator (the Groq-only
            # spelling was its wrapper).
            from voice_assistant.core.gui_facade import cloud_text_client as _ctc

            helper = getattr(_ctc, "validate_provider_key", None)
            if helper is None:
                return "library", ""
            return helper(provider, key)
        from voice_assistant.core.gui_facade import cloud_diag as _cd
        from voice_assistant.core.gui_facade import config as _config

        report = _cd.diagnose_cloud(key, str(_config.model_name or ""))
        rest, live = report["rest"], report["live"]
        if rest["status"] == "pass" and live["status"] == "pass":
            return ("ok",
                    "Key works. Live voice works with this key.")
        if live["status"] == "fail":
            return live["kind"], (f"{rest['detail']} "
                                  f"{live['detail']}")
        if rest["status"] == "fail":
            return rest["kind"], rest["detail"]
        return "unknown", report["summary"] + " " + live["detail"]
    except Exception as exc:  # noqa: BLE001 — a broken probe is unknown
        return "unknown", plain_error_text(exc)


class ConnectDialog(HudDialog):
    """The Connect screen as a standalone dialog (repair flow).

    One meaning (§6.4): the free Google sign-in — the same
    one-tap consent the wizard's Step 2 runs and Settings →
    How VYUK thinks offers. Sign in, test the sign-in, sign
    out. No key box, no provider picker: keys live only in
    Settings → Advanced → "Your own model keys" (Phase 11),
    and this dialog carries only the one-line signpost to it.

    ``parent`` is the MainWindow when opened from the app: the
    "Open Settings" button asks the parent to show the "How
    VYUK thinks" card. Without a MainWindow parent the dialog
    still signs in and out — it just skips the Settings jump.
    """

    signin_completed = Signal(str, str)
    signin_test_completed = Signal(str, str)
    open_settings_requested = Signal()

    def __init__(self, parent=None):
        super().__init__(parent, title="Connect VYUK")
        self.setAccessibleName("Connect dialog")
        layout = self.content_layout()
        layout.setSpacing(8)

        head = QLabel(
            "Sign in once with Google and VYUK thinks in the cloud — "
            "the same sign-in switches on your calendar and mail "
            "sending. The cloud brain runs on a shared free "
            "allowance, not unlimited — the on-device brain takes "
            "over when it's used up. Your sign-in is stored only on this device, never anywhere else.")
        head.setObjectName("muted")
        head.setWordWrap(True)
        layout.addWidget(head)

        self.signin_status = QLabel("")
        self.signin_status.setObjectName("muted")
        self.signin_status.setWordWrap(True)
        self.signin_status.setAccessibleName("Sign-in status")
        layout.addWidget(self.signin_status)

        self.btn_signin = QPushButton("Sign in with Google")
        self.btn_signin.setObjectName("primaryBtn")
        self.btn_signin.setMinimumHeight(34)
        self.btn_signin.setAccessibleName("Sign in with Google")
        self.btn_signin.clicked.connect(self._signin_google)
        layout.addWidget(self.btn_signin)

        self.btn_test_signin = QPushButton("Test sign-in")
        self.btn_test_signin.setAccessibleName("Test sign-in")
        self.btn_test_signin.setMinimumHeight(34)
        self.btn_test_signin.clicked.connect(self._test_signin)
        layout.addWidget(self.btn_test_signin)

        self.signin_test_label = QLabel("")
        self.signin_test_label.setObjectName("muted")
        self.signin_test_label.setWordWrap(True)
        self.signin_test_label.setAccessibleName("Sign-in test result")
        layout.addWidget(self.signin_test_label)

        self.btn_signout = QPushButton("Sign out")
        self.btn_signout.setMinimumHeight(34)
        self.btn_signout.setAccessibleName("Sign out")
        self.btn_signout.clicked.connect(self._signout_google)
        layout.addWidget(self.btn_signout)

        signpost = QLabel(
            "Use your own key for another provider instead? "
            "Add one in Settings → Advanced → Your own model "
            "keys.")
        signpost.setObjectName("cardHint")
        signpost.setWordWrap(True)
        layout.addWidget(signpost)

        self.btn_open_settings = QPushButton(
            "Open Settings → How VYUK thinks")
        self.btn_open_settings.setObjectName("chipBtn")
        self.btn_open_settings.clicked.connect(
            self.open_settings_requested.emit)
        layout.addWidget(self.btn_open_settings)

        self.signin_completed.connect(self._on_signin_completed)
        self.signin_test_completed.connect(
            self._on_signin_test_completed)
        self._signin_running = False
        self._signin_testing = False
        self._refresh()

    # ------------------------------------------------------------ internals

    def _refresh(self):
        """Syncs the dialog with the stored sign-in: the status
        line, and which buttons are live. Read-only — showing
        the dialog never signs anyone in or out. The sign-in
        button is hidden when VYUK's sign-in codes are not in
        this build at all — a button that can only fail is a
        dead button."""
        try:
            from voice_assistant.core.gui_facade import (
                google_signin as _signin)

            codes = _signin.client_available()
        except Exception:  # noqa: BLE001 — no sign-in readable = no codes
            codes = True
        try:
            from voice_assistant.core.gui_facade import gemini_oauth as _oauth

            signed_in = _oauth.is_signed_in()
            email = _oauth.signed_in_email() if signed_in else None
        except Exception:  # noqa: BLE001 — no sign-in readable = signed out
            signed_in, email = False, None
        status = getattr(self, "signin_status", None)
        if status is not None:
            if signed_in:
                status.setText(
                    f"Signed in as {email}." if email else
                    "Signed in with Google.")
            elif not codes:
                status.setText(
                    "Google sign-in isn't set up in this build yet — "
                    "the release build includes it. The on-device "
                    "brain works without it.")
            else:
                status.setText("Not signed in yet.")
        signin = getattr(self, "btn_signin", None)
        if signin is not None:
            signin.setVisible(not signed_in and codes)
        test = getattr(self, "btn_test_signin", None)
        if test is not None:
            test.setVisible(signed_in)
        signout = getattr(self, "btn_signout", None)
        if signout is not None:
            signout.setVisible(signed_in)

    def _signin_google(self):
        """Runs the installed-app OAuth flow on a worker thread
        (it opens the browser and waits for consent), then
        validates the sign-in with one models.get, and reports
        back on signin_completed so the verdict lands on the GUI
        thread. A second click while a flow runs is a no-op."""
        if getattr(self, "_signin_running", False):
            return
        self._signin_running = True
        btn = getattr(self, "btn_signin", None)
        if btn is not None:
            btn.setEnabled(False)
            btn.setText("Waiting for Google…")
        label = getattr(self, "signin_status", None)
        if label is not None:
            label.setText(
                "Your browser should have opened Google's sign-in — "
                "approve it there, then come back here.")

        def run():
            try:
                from voice_assistant.core.gui_facade import (
                    google_signin as _signin)

                message = _signin.connect_all()
                from voice_assistant.core.gui_facade import (
                    gemini_oauth as _oauth)

                if not _oauth.is_signed_in():
                    self.signin_completed.emit("auth", message)
                    return
                ok, kind, detail = _oauth.validate_token()
                self.signin_completed.emit(
                    "ok" if ok else kind,
                    message if ok else detail)
            except Exception as exc:  # noqa: BLE001
                self.signin_completed.emit("unknown", plain_error_text(exc))

        threading.Thread(target=run, daemon=True).start()

    def _on_signin_completed(self, kind: str, message: str):
        self._signin_running = False
        btn = getattr(self, "btn_signin", None)
        if btn is not None:
            btn.setEnabled(True)
            btn.setText("Sign in with Google")
        self._refresh()
        if kind != "ok":
            label = getattr(self, "signin_status", None)
            if label is not None:
                label.setText(message)

    def _test_signin(self):
        """Re-checks the stored sign-in (one models.get) on a
        worker thread; reports on signin_test_completed."""
        if getattr(self, "_signin_testing", False):
            return
        self._signin_testing = True
        btn = getattr(self, "btn_test_signin", None)
        if btn is not None:
            btn.setEnabled(False)
            btn.setText("Testing…")
        label = getattr(self, "signin_test_label", None)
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
        self._signin_testing = False
        btn = getattr(self, "btn_test_signin", None)
        if btn is not None:
            btn.setEnabled(True)
            btn.setText("Test sign-in")
        label = getattr(self, "signin_test_label", None)
        if label is not None:
            label.setText(message)

    def _signout_google(self):
        """Signs out of Google (revokes + deletes the local token)
        and refreshes the dialog. Sync — disconnect() is local
        work plus one best-effort revoke with a 3 s timeout."""
        try:
            from voice_assistant.core.gui_facade import (
                gemini_oauth as _oauth)

            message = _oauth.disconnect()
        except Exception as exc:  # noqa: BLE001
            message = f"Couldn't sign out. {plain_error_text(exc)}"
        self._refresh()
        label = getattr(self, "signin_status", None)
        if label is not None:
            label.setText(message)
