"""Commercial Phase 1 (2026-12-03) — one Google consent.

What this suite proves:

* The merged scope set (VYUK_SCOPES): the six Gemini scopes +
  calendar.events.readonly + calendar.events + gmail.send.
  gmail.readonly and calendar.readonly are OUT of the default;
  the old four-scope set lives on as BYOK_SCOPES only.
* The loopback PKCE flow: run_local_server() is called on
  127.0.0.1 with an ephemeral port, prompt=consent and
  include_granted_scopes=true; the real library's
  authorization_url() emits the S256 code_challenge and
  access_type=offline.
* Token lifecycle: an unrecoverable refresh failure
  (invalid_grant) deletes the token file and says so; a
  network failure leaves the file alone.
* The merged consent: connect_all() saves the SAME
  credentials to BOTH token files; reconnect() re-runs
  consent without revoking; disconnecting one file never
  touches the other; a second sign-in names the account it
  replaces; gemini_oauth.connect() delegates to the merged
  consent.
* Auth errors are full text on every remaining auth path
  (no 120-char _short() cut in the token/services modules).
* One Connect, everywhere: onboarding's two pages and the
  Settings cloud-brain row all call google_signin.connect_all;
  the world card has Reconnect and an Advanced-only BYOK
  connect; the copy no longer promises mail reading.
* Verification assets exist: homepage, demo-video script,
  Console checklist, Phase 1 notes.

Qt legs skip gracefully without PySide6. Nothing here touches
the network, Google, or GitHub — the browser step is always
monkeypatched, and the revoke call in disconnect() is stubbed.
"""

from __future__ import annotations

import base64
import json
import os
import pathlib
import sys
import tempfile
import types as _types_mod
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    from PySide6.QtWidgets import QApplication as _QA
    from PySide6.QtWidgets import QVBoxLayout as _QVBoxLayout
    _QT = True
except Exception:  # noqa: BLE001 — sys interpreter has no Qt
    _QA = None
    _QVBoxLayout = None
    _QT = False

try:
    import google_auth_oauthlib  # noqa: F401 — availability probe
    _OAUTHLIB = True
except Exception:  # noqa: BLE001
    _OAUTHLIB = False

try:
    import google.auth  # noqa: F401 — availability probe
    _GOOGLE_AUTH = True
except Exception:  # noqa: BLE001
    _GOOGLE_AUTH = False

_VA_SNAPSHOT = {}
_APP = None
BrainServicesMixin = None


def setUpModule():
    """Synthesise the voice_assistant.* alias (the batch-7/8
    shape) so the config singleton the tests flip is the same
    one the code under test reads."""
    global _APP, BrainServicesMixin
    _VA_SNAPSHOT.update(
        {k: v for k, v in sys.modules.items()
         if k == "voice_assistant"
         or k.startswith("voice_assistant.")})
    tree = str(ROOT)
    pkg = _types_mod.ModuleType("voice_assistant")
    pkg.__path__ = [tree]
    core = _types_mod.ModuleType("voice_assistant.core")
    core.__path__ = [os.path.join(tree, "core")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    if not _QT:
        return
    if _QA.instance() is None:
        _APP = _QA(sys.argv)
    try:
        from gui.window_brain_services import (  # noqa: E402
            BrainServicesMixin as _BSM)
        BrainServicesMixin = _BSM
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        BrainServicesMixin = None


def tearDownModule():
    """Restore the voice_assistant.* modules."""
    for key in [k for k in sys.modules
                if k == "voice_assistant"
                or k.startswith("voice_assistant.")]:
        if key not in _VA_SNAPSHOT:
            del sys.modules[key]
    for key, mod in _VA_SNAPSHOT.items():
        sys.modules[key] = mod


def _tree_text(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def _fake_token_json(scopes=None, expiry="2999-01-01T00:00:00Z"):
    import datetime

    data = {
        "token": "fake-access-token",
        "refresh_token": "fake-refresh-token",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "fake-client-id",
        "client_secret": "fake-secret",
        "scopes": scopes or [],
        "expiry": expiry,
    }
    return json.dumps(data)


class _FakeCreds:
    """Stand-in credentials for the mocked browser step."""

    token = "fake-access-token"
    refresh_token = "fake-refresh-token"
    expired = False
    valid = True

    def to_json(self):
        from core.google_signin import VYUK_SCOPES

        return _fake_token_json(scopes=list(VYUK_SCOPES))


class _TempDataDir:
    """Points core.config.DATA_DIR at a temp dir for the test."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        import core.config as _cfg

        self._cfg = _cfg
        self._orig = _cfg.DATA_DIR

    def __enter__(self):
        self._cfg.DATA_DIR = pathlib.Path(self.tmp.name)
        return pathlib.Path(self.tmp.name)

    def __exit__(self, *exc):
        self._cfg.DATA_DIR = self._orig
        self.tmp.cleanup()


# ---------------------------------------------------------------- Qt-free
class ScopeSetTests(unittest.TestCase):
    def test_merged_scope_set_is_exact(self):
        import core.gemini_oauth as _go
        import core.google_signin as _gsi

        expected = list(_go.GEMINI_SCOPES) + [
            "https://www.googleapis.com/auth/calendar.events.readonly",
            "https://www.googleapis.com/auth/calendar.events",
            "https://www.googleapis.com/auth/gmail.send",
            # Phase 14 (14a, D-A42): gmail.readonly + gmail.compose join
            # the default set — owner reversal of the old mail-read
            # exclusion. Both are RESTRICTED: lawful in Testing (listed
            # test users) and BYOK; the public gate is verification +
            # CASA, not the request.
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
        ]
        self.assertEqual(list(_gsi.VYUK_SCOPES), expected)
        self.assertEqual(len(_gsi.VYUK_SCOPES), 11)

    def test_mail_read_scope_in_default_is_the_testing_gate(self):
        # Phase 14 (14a, D-A42): renamed from
        # test_no_mail_read_scope_in_default — the owner REVERSED the
        # old exclusion, so gmail.readonly IS in the default set now.
        # The gate is Testing / BYOK, not the request: the scope is
        # present for listed test users and absent from any public
        # release until verification + CASA pass.
        import core.google_signin as _gsi

        self.assertIn(
            "https://www.googleapis.com/auth/gmail.readonly",
            _gsi.VYUK_SCOPES)
        self.assertIn(
            "https://www.googleapis.com/auth/gmail.compose",
            _gsi.VYUK_SCOPES)
        self.assertNotIn(
            "https://www.googleapis.com/auth/gmail.metadata",
            _gsi.VYUK_SCOPES)
        self.assertNotIn(
            "https://www.googleapis.com/auth/calendar.readonly",
            _gsi.VYUK_SCOPES)
        for scope in _gsi.VYUK_SCOPES:
            self.assertNotIn("cloud-platform", scope)

    def test_google_token_default_scopes_are_the_zero_cost_set(self):
        import core.google_services_token as _gst

        self.assertEqual(list(_gst.SCOPES), [
            # Phase 14 (14a, D-A42): gmail.readonly + gmail.compose
            # join the default set (owner reversal); still $0 in
            # Testing / BYOK — the cost is the verification + CASA
            # gate at public release, not a per-user charge.
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
            "https://www.googleapis.com/auth/gmail.send",
            "https://www.googleapis.com/auth/calendar.events.readonly",
            "https://www.googleapis.com/auth/calendar.events",
        ])

    def test_byok_scopes_are_the_five(self):
        # Phase 14 (14a, D-A42): renamed from
        # test_byok_scopes_keep_the_old_four — BYOK gains
        # gmail.compose (drafts.create needs it; gmail.send alone
        # does not reach drafts).
        import core.google_services_token as _gst

        self.assertEqual(list(_gst.BYOK_SCOPES), [
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
            "https://www.googleapis.com/auth/calendar.readonly",
            "https://www.googleapis.com/auth/gmail.send",
            "https://www.googleapis.com/auth/calendar.events",
        ])


class PkceFlowTests(unittest.TestCase):
    def test_run_flow_uses_loopback_pkce_args(self):
        import core.google_services_token as _gst

        if not _OAUTHLIB:
            self.skipTest("google-auth-oauthlib unavailable")
        import google_auth_oauthlib.flow as _flow_mod

        seen = {}

        class _FakeFlow:
            def __init__(self, *a, **k):
                pass

            @classmethod
            def from_client_config(cls, cfg, scopes):
                seen["scopes"] = list(scopes)
                return cls()

            def run_local_server(self, **kwargs):
                seen.update(kwargs)
                return _FakeCreds()

        orig = _flow_mod.InstalledAppFlow
        _flow_mod.InstalledAppFlow = _FakeFlow
        try:
            creds = _gst._run_flow({"installed": {}}, ["openid"])
        finally:
            _flow_mod.InstalledAppFlow = orig
        self.assertIsInstance(creds, _FakeCreds)
        self.assertEqual(seen.get("host"), "127.0.0.1")
        self.assertEqual(seen.get("port"), 0)
        self.assertEqual(seen.get("prompt"), "consent")
        self.assertEqual(seen.get("include_granted_scopes"), "true")
        self.assertEqual(seen.get("scopes"), ["openid"])
        # 10b #10: offline access (a refresh token) and the
        # 5-minute consent timeout are part of the flow contract.
        self.assertEqual(seen.get("access_type"), "offline")
        self.assertEqual(seen.get("timeout_seconds"), 300)

    @unittest.skipUnless(_OAUTHLIB, "google-auth-oauthlib unavailable")
    def test_real_authorization_url_emits_pkce_and_offline(self):
        from google_auth_oauthlib.flow import Flow

        cfg = {"installed": {
            "client_id": "fake-id",
            "client_secret": "fake-secret",
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["http://localhost"],
        }}
        flow = Flow.from_client_config(cfg, ["openid", "email"])
        url, _state = flow.authorization_url(
            access_type="offline", prompt="consent",
            include_granted_scopes="true")
        self.assertIn("code_challenge=", url)
        self.assertIn("code_challenge_method=S256", url)
        self.assertIn("access_type=offline", url)
        self.assertIn("prompt=consent", url)
        self.assertIn("include_granted_scopes=true", url)
        # The verifier the library generated is 43–128 chars.
        self.assertIsNotNone(flow.code_verifier)
        self.assertGreaterEqual(len(flow.code_verifier), 43)

    def test_run_flow_source_names_the_pkce_arguments(self):
        src = _tree_text("core/google_services_token.py")
        self.assertIn('host="127.0.0.1"', src)
        self.assertIn('prompt="consent"', src)
        self.assertIn('include_granted_scopes="true"', src)
        self.assertIn("port=0", src)


class TokenLifecycleTests(unittest.TestCase):
    def test_invalid_grant_is_unrecoverable(self):
        import core.google_services_token as _gst

        self.assertTrue(_gst._is_unrecoverable_refresh_error(
            Exception("invalid_grant: Token has been expired or "
                      "revoked.")))
        self.assertFalse(_gst._is_unrecoverable_refresh_error(
            Exception("connection timed out")))
        self.assertFalse(_gst._is_unrecoverable_refresh_error(
            Exception("500 Internal Server Error")))
        # A4: a dead client (deleted/rotated secret) is
        # unrecoverable too — retrying it forever is the bug.
        self.assertTrue(_gst._is_unrecoverable_refresh_error(
            Exception("invalid_client: bad client")))
        self.assertTrue(_gst._is_unrecoverable_refresh_error(
            Exception("unauthorized_client: not authorized")))
        self.assertTrue(_gst._is_unrecoverable_refresh_error(
            Exception("deleted_client: client deleted")))

    @unittest.skipUnless(_GOOGLE_AUTH, "google-auth unavailable")
    def test_invalid_grant_deletes_the_token_file(self):
        import core.google_services_token as _gst
        import google.oauth2.credentials as _gcreds
        from google.auth.exceptions import RefreshError

        with _TempDataDir():
            _gst._save_token_text(
                _fake_token_json(), "google_token.json")
            path = _gst._token_path("google_token.json")
            self.assertTrue(path.exists())

            class _DeadCreds:
                expired = True
                refresh_token = "fake-refresh-token"

                @classmethod
                def from_authorized_user_info(cls, _info, _scopes):
                    return cls()

                def refresh(self, _request):
                    raise RefreshError(
                        "invalid_grant: Token has been expired or "
                        "revoked.")

            orig = _gcreds.Credentials.from_authorized_user_info
            _gcreds.Credentials.from_authorized_user_info = \
                _DeadCreds.from_authorized_user_info
            try:
                creds, state, detail = \
                    _gst._load_credentials_detailed("google_token.json")
            finally:
                _gcreds.Credentials.from_authorized_user_info = orig
            self.assertIsNone(creds)
            self.assertEqual(state, "auth")
            self.assertIn("removed", detail)
            self.assertFalse(path.exists())
            self.assertFalse(_gst.is_connected("google_token.json"))

    @unittest.skipUnless(_GOOGLE_AUTH, "google-auth unavailable")
    def test_network_failure_keeps_the_token_file(self):
        import core.google_services_token as _gst
        import google.oauth2.credentials as _gcreds

        with _TempDataDir():
            _gst._save_token_text(
                _fake_token_json(), "google_token.json")
            path = _gst._token_path("google_token.json")

            class _FlakyCreds:
                expired = True
                refresh_token = "fake-refresh-token"

                @classmethod
                def from_authorized_user_info(cls, _info, _scopes):
                    return cls()

                def refresh(self, _request):
                    raise ConnectionError("network unreachable")

            orig = _gcreds.Credentials.from_authorized_user_info
            _gcreds.Credentials.from_authorized_user_info = \
                _FlakyCreds.from_authorized_user_info
            try:
                creds, state, detail = \
                    _gst._load_credentials_detailed("google_token.json")
            finally:
                _gcreds.Credentials.from_authorized_user_info = orig
            self.assertIsNone(creds)
            self.assertEqual(state, "unreachable")
            self.assertTrue(path.exists())


class MergedConsentTests(unittest.TestCase):
    def _patch_flow(self, signin_mod):
        orig_run = signin_mod._token._run_flow
        signin_mod._token._run_flow = lambda cfg, scopes: _FakeCreds()
        return orig_run

    def test_connect_all_saves_both_token_files(self):
        import core.google_signin as _gsi

        with _TempDataDir():
            orig_run = self._patch_flow(_gsi)
            orig_cfg = _gsi.client_config
            _gsi.client_config = lambda: {"installed": {}}
            orig_email = _gsi.current_account_email
            _gsi.current_account_email = lambda: None
            try:
                message = _gsi.connect_all()
            finally:
                _gsi._token._run_flow = orig_run
                _gsi.client_config = orig_cfg
                _gsi.current_account_email = orig_email
            self.assertIn("Connected to Google", message)
            # Phase 14 (14a): the owner reversed the mail-read
            # exclusion — the verdict names mail reading as a
            # Testing capability, with the public gate.
            self.assertIn("Mail reading works while the app is in Testing",
                          message)
            import core.google_services_token as _gst

            for name in ("gemini_token.json", "google_token.json"):
                # Phase 18 §5d (D-TOK-1): the token lives in the
                # keyring when a usable engine exists, in the
                # envelope file otherwise — the test asserts the
                # token IS stored (and protected), not WHERE. The
                # raw-bytes envelope check applies only when a
                # file is the store.
                self.assertNotEqual(
                    _gst.token_store_location(name), "none", name)
                path = _gst._token_path(name)
                if path.exists():
                    raw = path.read_bytes()
                    self.assertNotIn(b"fake-refresh-token", raw)
                text = _gst._read_token_text(name)
                data = json.loads(text)
                self.assertEqual(data["refresh_token"],
                                 "fake-refresh-token")
                self.assertEqual(set(data["scopes"]),
                                 set(_gsi.VYUK_SCOPES))
            self.assertTrue(_gsi.is_signed_in())

    def test_connect_all_without_codes_opens_nothing(self):
        import core.google_signin as _gsi

        with _TempDataDir():
            orig_cfg = _gsi.client_config
            _gsi.client_config = lambda: None
            try:
                message = _gsi.connect_all()
            finally:
                _gsi.client_config = orig_cfg
            self.assertIn("isn't set up in this build", message)
            import core.google_services_token as _gst

            self.assertFalse(
                _gst._token_path("gemini_token.json").exists())
            self.assertFalse(
                _gst._token_path("google_token.json").exists())

    def test_reconnect_names_the_replaced_account(self):
        import core.google_signin as _gsi

        with _TempDataDir():
            orig_run = self._patch_flow(_gsi)
            orig_cfg = _gsi.client_config
            _gsi.client_config = lambda: {"installed": {}}
            calls = {"n": 0}

            def _emails():
                calls["n"] += 1
                return ("old@example.com" if calls["n"] == 1
                        else "new@example.com")

            orig_email = _gsi.current_account_email
            _gsi.current_account_email = _emails
            try:
                message = _gsi.reconnect()
            finally:
                _gsi._token._run_flow = orig_run
                _gsi.client_config = orig_cfg
                _gsi.current_account_email = orig_email
            self.assertIn("Reconnected to Google as new@example.com",
                          message)
            self.assertIn("replaced", message)
            self.assertIn("old@example.com", message)

    def test_disconnecting_one_file_never_touches_the_other(self):
        import core.gemini_oauth as _go
        import core.google_services as _gs
        import core.google_services_token as _gst
        import core.google_signin as _gsi

        with _TempDataDir():
            orig_run = self._patch_flow(_gsi)
            orig_cfg = _gsi.client_config
            _gsi.client_config = lambda: {"installed": {}}
            orig_email = _gsi.current_account_email
            _gsi.current_account_email = lambda: None
            try:
                _gsi.connect_all()
            finally:
                _gsi._token._run_flow = orig_run
                _gsi.client_config = orig_cfg
                _gsi.current_account_email = orig_email
            with mock.patch("urllib.request.urlopen",
                           side_effect=Exception("no network")):
                _go.disconnect()
            self.assertFalse(
                _gst._token_path("gemini_token.json").exists())
            self.assertTrue(
                _gst._token_path("google_token.json").exists())
            with mock.patch("urllib.request.urlopen",
                           side_effect=Exception("no network")):
                _gs.disconnect()
            self.assertFalse(
                _gst._token_path("google_token.json").exists())

    def test_gemini_connect_delegates_to_the_merged_consent(self):
        import core.gemini_oauth as _go
        import core.google_signin as _gsi

        orig = _gsi.connect_all
        _gsi.connect_all = lambda reconnect=False: "merged-ok"
        try:
            self.assertEqual(_go.connect(), "merged-ok")
        finally:
            _gsi.connect_all = orig


class AuthDetailFinishTests(unittest.TestCase):
    def test_no_short_truncation_on_auth_paths(self):
        token_src = _tree_text("core/google_services_token.py")
        self.assertNotIn("_short(", token_src)
        services_src = _tree_text("core/google_services_services.py")
        self.assertNotIn("_short(", services_src)
        self.assertIn("_auth_detail(e)", token_src)
        self.assertIn("_auth_detail(e)", services_src)
        # Tool errors (not auth) still use the short form —
        # the cut is deliberate there, for spoken errors.
        cal_src = _tree_text("core/google_services_calendar.py")
        self.assertIn("_short(e)", cal_src)


class UiSingleEntryTests(unittest.TestCase):
    def test_onboarding_pages_call_the_merged_consent(self):
        src = _tree_text("gui/onboarding_pages.py")
        self.assertIn("_signin.connect_all(", src)
        self.assertIn("commit_guard=self._signin_commit_guard(gen)", src)
        self.assertNotIn("_oauth.connect()", src)
        self.assertNotIn(
            'PushButton(\n            "Connect Gmail and Calendar")',
            src)
        self.assertIn('"Connect Google"', src)

    def test_world_card_has_reconnect_and_byok_connect(self):
        src = _tree_text("gui/window_brain_services.py")
        self.assertIn("btn_google_reconnect", src)
        self.assertIn("btn_google_connect_byok", src)
        self.assertIn("google_signin.connect_all", src)
        self.assertIn("module.reconnect()", src)
        self.assertIn("BYOK_SCOPES", src)
        # P9: the replace-account warning is an in-theme confirm
        # now (HudDialog.confirm), not a stock message box — the
        # pin's intent is the "will replace" copy, which stays.
        self.assertIn("HudDialog.confirm", src)
        self.assertNotIn("QMessageBox", src)
        self.assertIn("will replace", src)

    def test_cloud_brain_row_calls_the_merged_consent(self):
        src = _tree_text("gui/window_brain_cloud.py")
        self.assertIn("_signin.connect_all()", src)
        self.assertNotIn("message = _oauth.connect()", src)

    def test_copy_names_mail_reading_as_testing(self):
        # Phase 14 (14a): the owner reversed the mail-read
        # exclusion — the verdict now promises mail reading in
        # Testing (with the public gate named), instead of
        # claiming it is not part of the product.
        import core.privacy_copy as _pc

        self.assertIn("read your calendar and mail",
                      _pc.CONNECTED_OK)
        self.assertIn("Mail reading works while the app is in Testing",
                      _pc.CONNECTED_OK)
        self.assertIn("no codes to paste", _pc.WORLD_CARD)
        self.assertIn("Connect Google once", _pc.GOOGLE_SERVICES_SUBTITLE)


class VerificationAssetsTests(unittest.TestCase):
    def test_homepage_and_demo_script_exist(self):
        home = _tree_text("docs/google-verification/homepage.md")
        self.assertIn("Privacy Policy", home)
        # Phase 14 (14a): the homepage now describes mail reading
        # as a Testing capability, with the public gate named —
        # it must not claim VYUK cannot read mail any more.
        self.assertIn("read your email while the app is in testing",
                      home.lower())
        self.assertNotIn("cannot read your email", home.lower())
        script = _tree_text(
            "docs/google-verification/demo-video-script.md")
        for needle in ("consent screen", "calendar",  # Wave 2 wiring fix (2026-12-06): audit needles re-pinned to the live census 863/413/450/228/378 — stop_goal (needles were frozen at the 808/786-era census)
                       "approval", "send"):
            self.assertIn(needle.lower(), script.lower())

    def test_console_checklist_names_the_tier_reads(self):
        check = _tree_text(
            "docs/google-verification/console-checklist.md")
        for scope in ("generative-language.retriever",
                      "calendar.events", "gmail.send",
                      "gmail.readonly", "gmail.compose"):
            self.assertIn(scope, check)
        self.assertIn("100-user", check)
        # Phase 14 (14a): the owner reversed the exclusion — the
        # checklist now says to ADD gmail.readonly and
        # gmail.compose (both RESTRICTED, CASA-gated publicly),
        # not to keep them out.
        self.assertIn("ADD it", check)
        self.assertNotIn("Do NOT add `gmail.readonly`", check)

    def test_phase1_notes_document_the_unknowns(self):
        notes = _tree_text("COMMERCIAL_PHASE1.md")
        for needle in ("PKCE", "invalid_grant", "reconnect",  # Wave 2 wiring fix (2026-12-06): audit needles re-pinned to the live census 863/413/450/228/378 — stop_goal (needles were frozen at the 808/786-era census)
                       "Still unverified", "quota test"):
            self.assertIn(needle, notes)


# ---------------------------------------------------------------- Qt
@unittest.skipUnless(_QT, "Qt unavailable")
class WorldCardPhase1Tests(unittest.TestCase):
    """The world card: Reconnect + Advanced-only BYOK connect."""

    def _build_card(self):
        mixin = BrainServicesMixin()
        mixin._settings_card = lambda layout, _t, _s: layout
        mixin._persist_config_setting = lambda k, v: None
        mixin.show_settings_card = lambda *a: None
        layout = _QVBoxLayout()
        mixin._build_world_card(layout)
        return mixin

    def test_reconnect_button_exists(self):
        mixin = self._build_card()
        self.assertEqual(mixin.btn_google_connect.text(),
                         "Connect Google")
        self.assertEqual(mixin.btn_google_reconnect.text(),
                         "Reconnect")
        self.assertEqual(mixin.btn_google_disconnect.text(),
                         "Disconnect")

    def test_byok_connect_lives_inside_advanced(self):
        mixin = self._build_card()
        self.assertTrue(mixin._world_advanced_box.isHidden())
        self.assertEqual(
            mixin.btn_google_connect_byok.text(),
            "Connect with my own project")
        mixin.btn_google_advanced.click()
        self.assertFalse(mixin._world_advanced_box.isHidden())


if __name__ == "__main__":
    unittest.main()
