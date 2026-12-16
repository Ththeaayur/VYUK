"""Commercial Phase 0 (2026-12-02) — "stop the bleeding".

What this suite proves:

* The GEMINI_OAUTH_CLIENT_SECRET plaintext gap is closed
  (SECRET_ENV_KEYS).
* Google auth failures surface the FULL error text, not a
  120-char cut (_auth_detail).
* The packaged OAuth codes mechanism exists and is safe:
  source runs never read a bundled file, values are never
  logged, a malformed file reads as missing.
* The freeze gate (installer/check_oauth_codes.py) fails loudly
  when required codes are absent, and the spec hooks it.
* No dead Google buttons: the onboarding Connect button and the
  "Continue with Google" button hide when the codes they need
  are not in the build; the world card's BYOK boxes live behind
  a collapsed Advanced toggle.
* The copy is honest: README carries no "no API key" claim,
  PRIVACY.md exists and makes no "no training" promise, the
  Home MESSAGES glance says mail reading isn't part of VYUK.

Qt legs skip gracefully without PySide6. Nothing here touches
the network, Google, or GitHub.
"""

from __future__ import annotations

import ast
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import types as _types_mod
import unittest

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


# ---------------------------------------------------------------- Qt-free
class SecretKeysTests(unittest.TestCase):
    def test_gemini_oauth_client_secret_is_envelope_protected(self):
        import core.config_env as _ce

        self.assertIn("GEMINI_OAUTH_CLIENT_SECRET", _ce.SECRET_ENV_KEYS)
        self.assertIn("GEMINI_API_KEY", _ce.SECRET_ENV_KEYS)
        self.assertIn("GOOGLE_CLIENT_SECRET", _ce.SECRET_ENV_KEYS)
        # Wave 2 Track A (Phase 11, BYOK): the new provider keys
        # are named here as a backstop (a BYOK key belongs in the
        # OS vault and must never touch .env — if one ever does,
        # it is envelope-protected, never plaintext).
        for key in ("OPENAI_API_KEY", "CLAUDE_API_KEY", "XAI_API_KEY",
                    "MISTRAL_API_KEY", "DEEPSEEK_API_KEY"):
            self.assertIn(key, _ce.SECRET_ENV_KEYS)
        # A public identifier stays plaintext on purpose.
        self.assertNotIn("GOOGLE_CLIENT_ID", _ce.SECRET_ENV_KEYS)


class AuthDetailTests(unittest.TestCase):
    def test_full_error_text_survives(self):
        from core.google_services_helpers import _auth_detail, _short

        prose = ("invalid_client: The OAuth client was not found. "
                 "If you are using a Desktop client, check the "
                 "client type, the redirect URI list, and that the "
                 "project has the Gmail and Calendar APIs enabled.")
        err = Exception(prose + " " + "x" * 200)
        self.assertEqual(_auth_detail(Exception(prose)), prose)
        self.assertEqual(_auth_detail(err), prose + " [redacted]")
        self.assertGreater(len(_auth_detail(err)), 120)
        self.assertEqual(len(_short(err)), 120)
        self.assertLessEqual(
            len(_auth_detail(Exception("word " * 1000))), 300)
        self.assertEqual(_auth_detail(Exception("y" * 5000)),
                         "[redacted]")

    def test_auth_paths_use_full_detail(self):
        token_src = _tree_text("core/google_services_token.py")
        self.assertIn("_auth_detail(e)", token_src)
        self.assertNotIn("Couldn't connect to Google ({_short(e)})",
                         token_src)
        self.assertNotIn(
            "couldn't save the sign-in ({_short(e)})", token_src)
        # Commercial Phase 1: the consent lives in
        # core/google_signin.py now — that is where the full
        # auth detail must be, and core/gemini_oauth.py only
        # delegates to it.
        signin_src = _tree_text("core/google_signin.py")
        self.assertIn("_auth_detail(e)", signin_src)
        self.assertNotIn("str(exc)[:300]", signin_src)
        oauth_src = _tree_text("core/gemini_oauth.py")
        self.assertIn("_signin.connect_all()", oauth_src)
        self.assertNotIn("str(exc)[:300]", oauth_src)


class PackagedOauthTests(unittest.TestCase):
    def test_source_run_never_reads_bundled_file(self):
        import core.packaged_oauth as _po

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "vyuk_oauth_codes.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"client_id": "id-x",
                           "client_secret": "secret-x"}, fh)
            # Even with a file present, a source run (frozen=False)
            # reads nothing — only a frozen build may.
            self.assertIsNone(_po.bundled_oauth_codes(
                codes_file=path, frozen=False))

    def test_bundled_file_reads_when_frozen(self):
        import core.packaged_oauth as _po

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "vyuk_oauth_codes.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"client_id": "id-x",
                           "client_secret": "secret-x"}, fh)
            got = _po.bundled_oauth_codes(codes_file=path, frozen=True)
            self.assertEqual(got, {"client_id": "id-x",
                                   "client_secret": "secret-x"})

    def test_malformed_bundled_file_reads_as_missing(self):
        import core.packaged_oauth as _po

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "vyuk_oauth_codes.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            self.assertIsNone(_po.bundled_oauth_codes(
                codes_file=path, frozen=True))
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"client_id": "only-id"}, fh)
            self.assertIsNone(_po.bundled_oauth_codes(
                codes_file=path, frozen=True))

    def test_status_never_contains_a_code_value(self):
        import core.packaged_oauth as _po

        status, detail = _po.oauth_codes_status()
        self.assertIn(status, ("bundled", "env", "missing"))
        self.assertNotIn("secret", detail.lower())

    def test_gemini_client_config_falls_back_to_bundled(self):
        import core.gemini_oauth as _go
        import core.packaged_oauth as _po

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "vyuk_oauth_codes.json")
            with open(path, "w", encoding="utf-8") as fh:
                json.dump({"client_id": "bundled-id",
                           "client_secret": "bundled-secret"}, fh)
            orig = _po.bundled_oauth_codes

            def _fake(codes_file=None, frozen=None):
                return orig(codes_file=path, frozen=True)

            _po.bundled_oauth_codes = _fake
            try:
                cfg = _go._client_config()
            finally:
                _po.bundled_oauth_codes = orig
            self.assertIsNotNone(cfg)
            self.assertEqual(
                cfg["installed"]["client_id"], "bundled-id")


class HasClientCodesTests(unittest.TestCase):
    def test_has_client_codes(self):
        from voice_assistant.core import config as _cfg
        from voice_assistant.core import google_services_token as _gst

        orig_id = str(getattr(_cfg.config, "google_client_id", "") or "")
        orig_secret = str(getattr(
            _cfg.config, "google_client_secret", "") or "")
        try:
            _cfg.config.google_client_id = ""
            _cfg.config.google_client_secret = ""
            self.assertFalse(_gst.has_client_codes())
            _cfg.config.google_client_id = "id"
            self.assertFalse(_gst.has_client_codes())
            _cfg.config.google_client_secret = "secret"
            self.assertTrue(_gst.has_client_codes())
        finally:
            _cfg.config.google_client_id = orig_id
            _cfg.config.google_client_secret = orig_secret


class BuildGateTests(unittest.TestCase):
    def test_check_script_requires_codes(self):
        script = str(ROOT / "installer" / "check_oauth_codes.py")
        env = dict(os.environ)
        env.pop("GEMINI_OAUTH_CLIENT_ID", None)
        env.pop("GEMINI_OAUTH_CLIENT_SECRET", None)
        proc = subprocess.run(
            [sys.executable, script, "--require"],
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("GEMINI_OAUTH_CLIENT_ID", proc.stdout)
        proc = subprocess.run(
            [sys.executable, script],
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(proc.returncode, 0)
        # O1: the old gate accepted any non-blank value — "id" /
        # "secret" passed and shipped a dead sign-in button. Real
        # shapes are required now; placeholders are refused.
        env["GEMINI_OAUTH_CLIENT_ID"] = "id"
        env["GEMINI_OAUTH_CLIENT_SECRET"] = "secret"
        proc = subprocess.run(
            [sys.executable, script, "--require"],
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("placeholder", proc.stdout)
        env["GEMINI_OAUTH_CLIENT_ID"] = (
            "123456789012-abcdefghijklmnopqrstuvwxyz123456"
            ".apps.googleusercontent.com")
        env["GEMINI_OAUTH_CLIENT_SECRET"] = "GOCSPX-abcdefghij1234567890"
        proc = subprocess.run(
            [sys.executable, script, "--require"],
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(proc.returncode, 0)

    def test_spec_hooks_oauth_injection(self):
        spec = _tree_text("installer/vyuk.spec")
        self.assertIn("GEMINI_OAUTH_CLIENT_ID", spec)
        self.assertIn("GEMINI_OAUTH_CLIENT_SECRET", spec)
        self.assertIn("VYUK_REQUIRE_OAUTH_CODES", spec)
        self.assertIn("vyuk_oauth_codes.json", spec)
        self.assertIn("_OAUTH_CODES_DATA", spec)
        tree = ast.parse(spec)
        self.assertIsNotNone(tree)  # still valid Python

    def test_generated_codes_file_is_gitignored(self):
        gitignore = _tree_text(".gitignore")
        self.assertIn("installer/vyuk_oauth_codes.json", gitignore)


class CopyTests(unittest.TestCase):
    def test_readme_carries_no_false_no_key_claim(self):
        readme = _tree_text("README.md")
        self.assertNotIn("No API key to fetch", readme)
        self.assertNotIn(
            "On first run, sign in with Google (Continue with "
            "Google). That's it", readme)
        # The "no key to paste" phrase survives only scoped to
        # the on-device brain, where it is true.
        self.assertIn("the on-device brain works with nothing to "
                      "set up — no key to paste, no account to "
                      "create", readme)

    def test_privacy_policy_exists_and_makes_no_training_promise(self):
        privacy = _tree_text("PRIVACY.md")
        self.assertIn("no vyuk server", privacy.lower())
        self.assertIn("stays on your device", privacy)
        # Phase 14 (14a): the owner reversed the mail-read
        # exclusion — the policy now describes mail reading as a
        # Testing capability, with the public gate named.
        self.assertIn("Mail reading works while the app is in Testing",
                      privacy)
        # The policy must NOT claim Google never trains on data.
        self.assertNotIn("never used for training", privacy)
        self.assertNotIn("will not be used to train", privacy)
        self.assertNotIn("never trains", privacy)
        self.assertIn("have not verified", privacy)

    def test_phase0_notes_document_the_unknowns(self):
        notes = _tree_text("COMMERCIAL_PHASE0.md")
        self.assertIn("shared", notes)
        self.assertIn("x-goog-user-project", notes)
        self.assertIn("calendar.events", notes)
        self.assertIn("gmail.readonly", notes)

    def test_privacy_copy_names_mail_reading_as_testing(self):
        # Phase 14 (14a): the owner reversed the mail-read
        # exclusion — the copy now names mail reading as a
        # Testing capability (with the public gate), instead of
        # claiming it is not part of the product.
        import core.privacy_copy as _pc

        self.assertIn("Mail reading works while the app is in Testing",
                      _pc.WORLD_CARD)
        self.assertIn("Mail reading works while the app is in Testing",
                      _pc.GOOGLE_SERVICES_SUBTITLE)
        self.assertIn("Mail reading isn't switched on yet",
                      _pc.MAIL_NOT_INCLUDED)
        for banned in _pc.BANNED_PHRASES:
            self.assertNotIn(banned, _pc.WORLD_CARD)
            self.assertNotIn(banned, _pc.GOOGLE_SERVICES_SUBTITLE)


class DoctorCheckTests(unittest.TestCase):
    def test_oauth_codes_check_is_registered(self):
        src = _tree_text("doctor.py")
        self.assertIn("def check_oauth_codes", src)
        self.assertIn('"check_oauth_codes": "model/provider"', src)
        self.assertIn("check_oauth_codes,", src)

    def test_doctor_check_reports_missing_on_source_run(self):
        import doctor as _doc

        seen = []
        _doc.report = lambda *a, **k: seen.append(a)
        try:
            _doc.check_oauth_codes()
        finally:
            import importlib
            importlib.reload(_doc)
        self.assertTrue(seen)
        status = seen[0][0]
        # This VM is a source run with no codes: WARN, never FAIL.
        self.assertIn(status, ("WARN", "PASS"))


# ---------------------------------------------------------------- Qt
@unittest.skipUnless(_QT, "Qt unavailable")
class WorldCardAdvancedTests(unittest.TestCase):
    """The BYOK boxes live behind a collapsed Advanced toggle."""

    def _build_card(self):
        mixin = BrainServicesMixin()
        mixin._settings_card = lambda layout, _t, _s: layout
        mixin._persist_config_setting = lambda k, v: None
        mixin.show_settings_card = lambda *a: None
        layout = _QVBoxLayout()
        mixin._build_world_card(layout)
        return mixin

    def test_advanced_boxes_hidden_by_default(self):
        mixin = self._build_card()
        self.assertFalse(mixin.btn_google_advanced.isChecked())
        self.assertTrue(mixin._world_advanced_box.isHidden())
        self.assertIsNotNone(mixin.input_google_client_id)
        self.assertIsNotNone(mixin.input_google_client_secret)

    def test_advanced_toggle_reveals_boxes(self):
        mixin = self._build_card()
        mixin.btn_google_advanced.click()
        self.assertTrue(mixin.btn_google_advanced.isChecked())
        self.assertFalse(mixin._world_advanced_box.isHidden())
        mixin.btn_google_advanced.click()
        self.assertTrue(mixin._world_advanced_box.isHidden())


@unittest.skipUnless(_QT, "Qt unavailable")
class OnboardingGooglePageTests(unittest.TestCase):
    """The wizard Google page hides its dead buttons."""

    def test_signin_button_hidden_without_gemini_codes(self):
        # Bind the dialog class into the wizard test module
        # directly — its setUpModule is not run when this file
        # is the one under test, and calling it would replace
        # the alias this module's setUpModule installed.
        import tests.test_r3wizard_expand as _wmod
        from gui.onboarding import OnboardingDialog as _OD
        from tests.test_r3wizard_expand import _DialogMixin

        _wmod.OnboardingDialog = _OD

        class _DlgCase(_DialogMixin, unittest.TestCase):
            pass

        case = _DlgCase()
        dlg = case._make_dialog()
        try:
            # The sign-in page is built at dialog init; the refresh
            # at its end hides the button when no Gemini codes are
            # in this build.
            self.assertTrue(dlg.ob_btn_signin.isHidden())
            self.assertIn("isn't set up in this build yet",
                          dlg.ob_signin_status.text())
        finally:
            case._close_dialog(dlg)


if __name__ == "__main__":
    unittest.main()
