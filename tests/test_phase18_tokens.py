"""Shipped unit tests — Phase 18 §5d (token hygiene) + §4d
(verified deletion).

Covers, headlessly (real Windows field-check stays owed):
* scope enforcement (D-TOK-2): connect() refuses an unknown
  scope before any browser opens; the default set is the exact
  $0 set with no mail-read scope;
* the temp-file fallback is gone (D-TOK-5): a credential class
  without from_authorized_user_info raises instead of ever
  writing a plaintext token to disk;
* the keyring move (D-TOK-1): save goes to the keyring when a
  usable engine exists (no file); a pre-migration envelope file
  is moved on first read and the file is overwritten-then-
  unlinked; with no engine the envelope file is the fallback
  and Doctor names it as such;
* verified disconnect (D-TOK-4): keyring + file + scan, with a
  sentence that names what remains when a step fails, and the
  myaccount.google.com clause when revocation could not be
  reached; disconnect_all() wipes both tokens;
* delete_api_key (§4d): the same five steps for API keys —
  keyring + tombstone-then-remove .env line + in-memory clear
  + verified scan + sentence;
* the self-scan (§4c, D-KEY-3): key-shaped strings are found
  and masked in place, the report never echoes them, the hash
  chain is report-only, and secret stores are never scanned;
* token-use-site enumeration (D-TOK-3): the files that touch
  the token, and the hosts the token may go to, are pinned —
  a new use site fails this test.

Stdlib unittest only. Run via tests/run_tests.py.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import pathlib
import re
import tempfile
import unittest
from unittest import mock

_PACKAGE_ROOT = pathlib.Path(__file__).resolve().parent.parent
_DOCTOR_PATH = _PACKAGE_ROOT / "doctor.py"


def _load_doctor():
    spec = importlib.util.spec_from_file_location(
        "doctor_under_test", _DOCTOR_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_token_json(scopes=None, expiry="2999-01-01T00:00:00Z"):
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
    """Stand-in credentials for the mocked browser step. The
    scopes the flow was asked for ride in to_json(), as the real
    flow's credentials carry the granted set."""

    def __init__(self, scopes=None):
        self._scopes = scopes

    token = "fake-access-token"
    refresh_token = "fake-refresh-token"
    expired = False
    valid = True

    def to_json(self):
        from core.google_signin import VYUK_SCOPES

        scopes = (list(self._scopes) if self._scopes is not None
                  else list(VYUK_SCOPES))
        return _fake_token_json(scopes=scopes)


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


class PasswordDeleteError(Exception):
    """Fake keyring delete error (name-matched by KeyringStore:
    it treats exactly "PasswordDeleteError" as a missing entry)."""


class _FakeKeyringBackend:
    """In-memory keyring backend for the token/key tests."""

    def __init__(self):
        self.store: dict[tuple[str, str], str] = {}

    def set_password(self, service, username, secret):
        self.store[(service, username)] = secret

    def get_password(self, service, username):
        return self.store.get((service, username))

    def delete_password(self, service, username):
        try:
            del self.store[(service, username)]
        except KeyError:
            raise PasswordDeleteError(
                f"no secret for {service}/{username}") from None


class _DummyResp:
    def close(self):
        pass


def _patch_urlopen_ok():
    return mock.patch("urllib.request.urlopen",
                      return_value=_DummyResp())


def _patch_urlopen_fails():
    return mock.patch("urllib.request.urlopen",
                      side_effect=Exception("no network"))


class _ScanRedirect:
    """Points the audit chain (and the self-scan's default paths)
    at a temp dir, so a test's scan never touches real logs."""

    def __init__(self, path):
        self.path = pathlib.Path(path)

    def __enter__(self):
        from core import audit_chain

        audit_chain.configure(data_dir=self.path)
        return self.path

    def __exit__(self, *exc):
        from core import audit_chain

        audit_chain.reset_configuration()


class ScopeEnforcementTests(unittest.TestCase):
    def test_default_scopes_are_the_exact_set(self):
        import core.google_services_token as _gst

        # Phase 14 (14a, D-A42, 2026-12-05): gmail.readonly +
        # gmail.compose join the default set — email reading needs
        # readonly, drafts.create needs compose (gmail.send alone
        # does not reach drafts). Both are RESTRICTED: the public
        # gate is the release checklist (verification + CASA, or a
        # written route-D exemption), not the request. In Testing
        # mode (2 test users) requesting them is lawful. The test
        # name drops "zero-cost": the set is exact, and the $0
        # claim for PUBLIC mail-read is false until CASA passes
        # or route D is answered in writing.
        self.assertEqual(list(_gst.SCOPES), [
            "https://www.googleapis.com/auth/gmail.readonly",
            "https://www.googleapis.com/auth/gmail.compose",
            "https://www.googleapis.com/auth/gmail.send",
            "https://www.googleapis.com/auth/calendar.events.readonly",
            "https://www.googleapis.com/auth/calendar.events",
        ])
        self.assertNotIn(
            "https://www.googleapis.com/auth/calendar.readonly",
            _gst.SCOPES)

    def test_connect_refuses_an_unknown_scope_before_any_flow(self):
        import core.google_services_token as _gst

        calls = []

        def _flow(cfg, scopes):
            calls.append(scopes)
            return _FakeCreds()

        orig = _gst._run_flow
        _gst._run_flow = _flow
        try:
            result = _gst.connect(
                client_config={"installed": {}},
                scopes=["https://www.googleapis.com/auth/drive"])
        finally:
            _gst._run_flow = orig
        self.assertEqual(calls, [])
        self.assertIn("doesn't use", result)
        self.assertIn("drive", result)

    def test_connect_with_byok_scopes_saves_them(self):
        import core.google_services_token as _gst

        orig = _gst._run_flow
        _gst._run_flow = lambda cfg, scopes: _FakeCreds(list(scopes))
        try:
            with _TempDataDir():
                result = _gst.connect(
                    client_config={"installed": {}},
                    scopes=list(_gst.BYOK_SCOPES))
                self.assertIn("Connected", result)
                text = _gst._read_token_text("google_token.json")
                data = json.loads(text)
                self.assertEqual(set(data["scopes"]),
                                 set(_gst.BYOK_SCOPES))
        finally:
            _gst._run_flow = orig


class TempFileFallbackTests(unittest.TestCase):
    def test_class_without_the_constructor_raises(self):
        import core.google_services_token as _gst

        class _NoConstructor:
            pass

        with _TempDataDir() as tmp:
            with self.assertRaises(TypeError):
                _gst._credentials_from_token_text(
                    _NoConstructor,
                    _fake_token_json(scopes=list(_gst.SCOPES)))
            # No plaintext temp file was ever created in the
            # token's directory.
            self.assertEqual(list(tmp.glob("*.token.tmp")), [])

    def test_class_with_the_constructor_loads(self):
        import core.google_services_token as _gst

        class _WithConstructor:
            @staticmethod
            def from_authorized_user_info(info, scopes):
                return ("loaded", info["refresh_token"], scopes)

        loaded, refresh, scopes = _gst._credentials_from_token_text(
            _WithConstructor,
            _fake_token_json(scopes=list(_gst.SCOPES)))
        self.assertEqual(loaded, "loaded")
        self.assertEqual(refresh, "fake-refresh-token")
        self.assertEqual(scopes, list(_gst.SCOPES))


class KeyringMigrationTests(unittest.TestCase):
    def setUp(self):
        from core.desktop import keyring_store as _ks

        self._ks = _ks
        self._fake = _FakeKeyringBackend()
        _ks.set_backend(self._fake)

    def tearDown(self):
        self._ks.reset_backend()

    def test_save_goes_to_the_keyring_not_a_file(self):
        import core.google_services_token as _gst

        with _TempDataDir() as tmp:
            _gst._save_token_text(
                _fake_token_json(scopes=list(_gst.SCOPES)),
                "google_token.json")
            self.assertFalse((tmp / "google_token.json").exists())
            self.assertEqual(
                _gst.token_store_location("google_token.json"),
                "keyring")
            text = _gst._read_token_text("google_token.json")
            data = json.loads(text)
            self.assertEqual(data["refresh_token"],
                             "fake-refresh-token")
            self.assertTrue(_gst.is_connected("google_token.json"))

    def test_file_token_migrates_on_first_read(self):
        import core.google_services_token as _gst
        from core import secrets_store

        with _TempDataDir() as tmp:
            path = tmp / "google_token.json"
            path.write_text(
                secrets_store.protect_text(
                    _fake_token_json(scopes=list(_gst.SCOPES))),
                encoding="utf-8")
            self.assertEqual(
                _gst.token_store_location("google_token.json"),
                "envelope-file")
            text = _gst._read_token_text("google_token.json")
            data = json.loads(text)
            self.assertEqual(data["refresh_token"],
                             "fake-refresh-token")
            # The migration is one-time and leaves no copy: the
            # file is overwritten-then-unlinked, the keyring holds
            # the token.
            self.assertFalse(path.exists())
            self.assertEqual(
                _gst.token_store_location("google_token.json"),
                "keyring")
            self.assertEqual(
                _gst._read_token_text("google_token.json"), text)

    def test_keyring_token_loads_credentials(self):
        import importlib.util

        try:
            _spec = importlib.util.find_spec("google.oauth2")
        except ModuleNotFoundError:
            _spec = None
        if _spec is None:
            self.skipTest("google auth libraries not installed")
        import core.google_services_token as _gst

        with _TempDataDir():
            _gst._save_token_text(
                _fake_token_json(scopes=list(_gst.SCOPES)),
                "google_token.json")
            creds, state, _detail = _gst._load_credentials_detailed(
                "google_token.json")
            self.assertEqual(state, "ok")
            self.assertIsNotNone(creds)

    def test_no_engine_means_the_envelope_file_fallback(self):
        import core.google_services_token as _gst

        self._ks.reset_backend()
        try:
            with _TempDataDir() as tmp:
                _gst._save_token_text(
                    _fake_token_json(scopes=list(_gst.SCOPES)),
                    "google_token.json")
                self.assertTrue((tmp / "google_token.json").exists())
                self.assertEqual(
                    _gst.token_store_location("google_token.json"),
                    "envelope-file")
                text = _gst._read_token_text("google_token.json")
                self.assertEqual(
                    json.loads(text)["refresh_token"],
                    "fake-refresh-token")
        finally:
            self._ks.set_backend(self._fake)


class VerifiedDisconnectTests(unittest.TestCase):
    def setUp(self):
        from core.desktop import keyring_store as _ks

        self._ks = _ks
        self._fake = _FakeKeyringBackend()
        _ks.set_backend(self._fake)

    def tearDown(self):
        self._ks.reset_backend()

    def test_disconnect_wipes_keyring_and_file_with_a_sentence(self):
        import core.google_services_token as _gst

        with _TempDataDir() as tmp, _ScanRedirect(tmp):
            _gst._save_token_text(
                _fake_token_json(scopes=list(_gst.SCOPES)),
                "google_token.json")
            self.assertEqual(
                _gst.token_store_location("google_token.json"),
                "keyring")
            with _patch_urlopen_ok():
                sentence = _gst.disconnect("google_token.json")
            self.assertIn("no trace of the Google sign-in", sentence)
            self.assertIn("keyring", sentence)
            self.assertEqual(
                _gst.token_store_location("google_token.json"),
                "none")
            self.assertFalse(_gst.is_connected("google_token.json"))

    def test_disconnect_names_the_revoke_failure(self):
        import core.google_services_token as _gst

        with _TempDataDir() as tmp, _ScanRedirect(tmp):
            _gst._save_token_text(
                _fake_token_json(scopes=list(_gst.SCOPES)),
                "google_token.json")
            with _patch_urlopen_fails():
                sentence = _gst.disconnect("google_token.json")
            self.assertIn("no trace of the Google sign-in", sentence)
            self.assertIn("myaccount.google.com", sentence)
            self.assertEqual(
                _gst.token_store_location("google_token.json"),
                "none")

    def test_disconnect_of_a_file_token(self):
        import core.google_services_token as _gst

        self._ks.reset_backend()
        try:
            with _TempDataDir() as tmp, _ScanRedirect(tmp):
                _gst._save_token_text(
                    _fake_token_json(scopes=list(_gst.SCOPES)),
                    "google_token.json")
                self.assertTrue((tmp / "google_token.json").exists())
                with _patch_urlopen_ok():
                    sentence = _gst.disconnect("google_token.json")
                self.assertIn("no trace of the Google sign-in",
                              sentence)
                self.assertFalse((tmp / "google_token.json").exists())
        finally:
            self._ks.set_backend(self._fake)

    def test_disconnect_all_wipes_both_tokens(self):
        import core.google_signin as _gsi
        import core.google_services_token as _gst

        with _TempDataDir() as tmp, _ScanRedirect(tmp):
            for name in ("google_token.json", "gemini_token.json"):
                _gst._save_token_text(
                    _fake_token_json(scopes=list(_gst.SCOPES)), name)
            with _patch_urlopen_ok():
                sentence = _gsi.disconnect_all()
            self.assertIn("no trace of the Gemini sign-in", sentence)
            self.assertIn("no trace of the Google sign-in", sentence)
            self.assertEqual(_gst.token_store_location(
                "google_token.json"), "none")
            self.assertEqual(_gst.token_store_location(
                "gemini_token.json"), "none")
            self.assertFalse(_gsi.is_signed_in())

    def test_disconnect_of_nothing_is_still_a_clean_sentence(self):
        import core.google_services_token as _gst

        with _TempDataDir() as tmp, _ScanRedirect(tmp):
            with _patch_urlopen_ok():
                sentence = _gst.disconnect("google_token.json")
            self.assertIn("no trace of the Google sign-in", sentence)


class DeleteApiKeyTests(unittest.TestCase):
    def setUp(self):
        from core import config_env as _ce
        from core.config import config as _singleton
        from core.desktop import keyring_store as _ks

        self._ce = _ce
        self._tmp = tempfile.TemporaryDirectory()
        self._tmp_path = pathlib.Path(self._tmp.name)
        self._orig_root = _ce._project_root
        _ce._project_root = lambda: self._tmp_path
        self._data = _TempDataDir()
        self._data.__enter__()
        self._scan = _ScanRedirect(self._tmp_path)
        self._scan.__enter__()
        self._ks = _ks
        self._fake = _FakeKeyringBackend()
        _ks.set_backend(self._fake)
        self._saved_singleton = {
            "api_key": _singleton.api_key,
            "groq_api_key": _singleton.groq_api_key,
            # Wave 3c (W-19): the OpenAI delete test plants an
            # OpenAI key — its singleton field + env var restore
            # with the others.
            "openai_api_key": _singleton.openai_api_key,
        }
        self._saved_env = {
            k: os.environ.get(k)
            for k in ("GEMINI_API_KEY", "GROQ_API_KEY",
                      "OPENAI_API_KEY")
        }

    def tearDown(self):
        from core.config import config as _singleton

        self._ks.reset_backend()
        self._scan.__exit__(None, None, None)
        self._data.__exit__(None, None, None)
        self._ce._project_root = self._orig_root
        for key, value in self._saved_singleton.items():
            setattr(_singleton, key, value)
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def _plant_gemini_key(self, key="fake-gemini-key-0123456789"):
        from core.config import AppConfig
        from core.config_env import _write_env

        _write_env({"GEMINI_API_KEY": key})
        os.environ["GEMINI_API_KEY"] = key
        self._ks.set_secret("VYUK", "byok:gemini", key)
        return AppConfig()

    def test_delete_gemini_key_verifies_every_copy(self):
        key = "fake-gemini-key-0123456789"
        cfg = self._plant_gemini_key(key)
        self.assertEqual(cfg.api_key, key)
        sentence = cfg.delete_api_key("gemini")
        self.assertTrue(
            sentence.startswith(
                "Deleted — no trace of the Gemini key found in the "
                "keyring, settings, or logs."),
            sentence)
        env_text = (self._tmp_path / ".env").read_text(
            encoding="utf-8")
        self.assertNotIn("GEMINI_API_KEY", env_text)
        self.assertNotIn(key, env_text)
        self.assertNotIn("GEMINI_API_KEY", os.environ)
        self.assertEqual(cfg.api_key, "")
        res = self._ks.get_secret("VYUK", "byok:gemini")
        self.assertFalse(res.get("ok", False))

    def test_delete_groq_key(self):
        from core.config import AppConfig
        from core.config_env import _write_env

        key = "fake-groq-key-9876543210"
        _write_env({"GROQ_API_KEY": key})
        os.environ["GROQ_API_KEY"] = key
        self._ks.set_secret("VYUK", "byok:groq", key)
        cfg = AppConfig()
        self.assertEqual(cfg.groq_api_key, key)
        sentence = cfg.delete_api_key("groq")
        self.assertTrue(
            sentence.startswith(
                "Deleted — no trace of the Groq key found in the "
                "keyring, settings, or logs."),
            sentence)
        self.assertNotIn(
            "GROQ_API_KEY",
            (self._tmp_path / ".env").read_text(encoding="utf-8"))
        self.assertNotIn("GROQ_API_KEY", os.environ)
        self.assertEqual(cfg.groq_api_key, "")

    def test_delete_with_no_keyring_entry_still_verifies(self):
        # The current production shape: the key lives in .env,
        # never reached the keyring (migration is §4c). The
        # keyring half is already-gone, not a failure.
        from core.config import AppConfig
        from core.config_env import _write_env

        self._ks.reset_backend()
        try:
            key = "fake-gemini-key-0123456789"
            _write_env({"GEMINI_API_KEY": key})
            os.environ["GEMINI_API_KEY"] = key
            cfg = AppConfig()
            sentence = cfg.delete_api_key("gemini")
            self.assertTrue(
                sentence.startswith(
                    "Deleted — no trace of the Gemini key found in "
                    "the keyring, settings, or logs."),
                sentence)
        finally:
            self._ks.set_backend(self._fake)

    def test_delete_openai_key(self):
        # Wave 3c (W-19): the BYOK providers join the delete
        # table — an OpenAI key deletes, verified, like Groq's.
        from core.config import AppConfig
        from core.config_env import _write_env

        key = "fake-openai-key-0123456789"
        _write_env({"OPENAI_API_KEY": key})
        os.environ["OPENAI_API_KEY"] = key
        self._ks.set_secret("VYUK", "byok:openai", key)
        cfg = AppConfig()
        self.assertEqual(cfg.openai_api_key, key)
        sentence = cfg.delete_api_key("openai")
        self.assertTrue(
            sentence.startswith(
                "Deleted — no trace of the OpenAI key found in the "
                "keyring, settings, or logs."),
            sentence)
        self.assertNotIn(
            "OPENAI_API_KEY",
            (self._tmp_path / ".env").read_text(encoding="utf-8"))
        self.assertNotIn("OPENAI_API_KEY", os.environ)
        self.assertEqual(cfg.openai_api_key, "")

    def test_delete_unknown_provider_refuses_plainly(self):
        from core.config import AppConfig
        from core.config_env import _write_env

        key = "fake-gemini-key-0123456789"
        _write_env({"GEMINI_API_KEY": key})
        cfg = AppConfig()
        sentence = cfg.delete_api_key("acme")
        self.assertIn("No key stored for 'acme'", sentence)
        self.assertIn(
            "GEMINI_API_KEY",
            (self._tmp_path / ".env").read_text(encoding="utf-8"))


class SelfScanTests(unittest.TestCase):
    def test_scan_masks_a_key_shaped_string_in_place(self):
        from core import audit

        with tempfile.TemporaryDirectory() as tmp:
            log = pathlib.Path(tmp) / "activity.log"
            planted = "sk-proj-" + "Ab3" * 15
            log.write_text(
                "2026-12-05 10:00:00 | ok | nothing here\n"
                f"2026-12-05 10:01:00 | leak | key {planted} seen\n"
                "2026-12-05 10:02:00 | ok | nothing here either\n",
                encoding="utf-8")
            report = audit.scan_logs_for_secrets([log])
            self.assertEqual(report["files_scanned"], 1)
            self.assertEqual(report["hits"], [
                {"file": "activity.log", "line": 2}])
            self.assertEqual(report["masked"], 1)
            self.assertNotIn(planted, str(report))
            lines = log.read_text(encoding="utf-8").splitlines()
            self.assertNotIn(planted, lines[1])
            self.assertIn("[redacted]", lines[1])
            self.assertEqual(
                lines[0],
                "2026-12-05 10:00:00 | ok | nothing here")
            self.assertEqual(
                lines[2],
                "2026-12-05 10:02:00 | ok | nothing here either")

    def test_scan_of_a_clean_log_reports_nothing(self):
        from core import audit

        with tempfile.TemporaryDirectory() as tmp:
            log = pathlib.Path(tmp) / "activity.log"
            before = ("2026-12-05 10:00:00 | ok | nothing here\n"
                      "2026-12-05 10:01:00 | ok | still nothing\n")
            log.write_text(before, encoding="utf-8")
            report = audit.scan_logs_for_secrets([log])
            self.assertEqual(report["hits"], [])
            self.assertEqual(report["masked"], 0)
            self.assertEqual(log.read_text(encoding="utf-8"), before)

    def test_scan_never_touches_a_secret_store(self):
        from core import audit

        with tempfile.TemporaryDirectory() as tmp:
            env = pathlib.Path(tmp) / ".env"
            planted = "sk-proj-" + "Ab3" * 15
            env.write_text(f"GEMINI_API_KEY={planted}\n",
                           encoding="utf-8")
            token = pathlib.Path(tmp) / "google_token.json"
            token.write_text(f'{{"token": "{planted}"}}\n',
                             encoding="utf-8")
            report = audit.scan_logs_for_secrets([env, token])
            self.assertEqual(report["files_scanned"], 0)
            self.assertEqual(report["hits"], [])
            self.assertEqual(
                [s["reason"] for s in report["skipped"]],
                ["secret-store", "secret-store"])
            self.assertIn(planted, env.read_text(encoding="utf-8"))
            self.assertIn(planted, token.read_text(encoding="utf-8"))

    def test_scan_reports_but_never_rewrites_the_chain(self):
        from core import audit

        with tempfile.TemporaryDirectory() as tmp:
            chain = pathlib.Path(tmp) / "records.jsonl"
            planted = "sk-proj-" + "Ab3" * 15
            before = ('{"kind": "audit", "note": "plain line"}\n'
                      f'{{"kind": "audit", "note": "{planted}"}}\n')
            chain.write_text(before, encoding="utf-8")
            report = audit.scan_logs_for_secrets([chain])
            self.assertEqual(report["hits"], [
                {"file": "records.jsonl", "line": 2}])
            self.assertEqual(report["masked"], 0)
            # The chained line is untouched — rewriting it would
            # break chain verification.
            self.assertEqual(chain.read_text(encoding="utf-8"), before)

    def test_scan_with_mask_off_reports_without_rewriting(self):
        from core import audit

        with tempfile.TemporaryDirectory() as tmp:
            log = pathlib.Path(tmp) / "x.log"
            planted = "sk-proj-" + "Ab3" * 15
            log.write_text(f"leak {planted}\n", encoding="utf-8")
            report = audit.scan_logs_for_secrets([log], mask=False)
            self.assertEqual(len(report["hits"]), 1)
            self.assertEqual(report["masked"], 0)
            self.assertIn(planted, log.read_text(encoding="utf-8"))

    def test_scan_skips_a_missing_file(self):
        from core import audit

        with tempfile.TemporaryDirectory() as tmp:
            missing = pathlib.Path(tmp) / "nope.log"
            report = audit.scan_logs_for_secrets([missing])
            self.assertEqual(report["files_scanned"], 0)
            self.assertEqual(report["skipped"], [
                {"file": "nope.log", "reason": "missing"}])


class TokenUseSiteTests(unittest.TestCase):
    def test_token_read_sites_are_pinned(self):
        # D-TOK-3: the token is read in exactly these files. A
        # new read site — a new place the token could leave from
        # — fails this test until it is named here.
        found = set()
        for base in ("core", "gui"):
            for path in (_PACKAGE_ROOT / base).rglob("*.py"):
                if "__pycache__" in path.parts:
                    continue
                text = path.read_text(encoding="utf-8",
                                      errors="replace")
                if ("_read_token_text" in text
                        or "_load_credentials" in text):
                    found.add(str(path.relative_to(_PACKAGE_ROOT)))
        # Phase 14 (14a): core/google_services_gmail.py reads
        # the token to build the Gmail service for mail triage
        # and drafts — a legitimate read site, named here.
        self.assertEqual(found, {
            "core/gemini_oauth.py",
            "core/google_services.py",
            "core/google_services_gmail.py",
            "core/google_services_services.py",
            "core/google_services_token.py",
            "core/youtube_upload.py",
            "gui/window_pages_views.py",
        })

    def test_token_goes_only_to_google_hosts(self):
        # D-TOK-3: every https:// host named in the token
        # modules is a Google endpoint. A token sent anywhere
        # else is refused in code — this test is the refusal's
        # tripwire: a new host fails it.
        allowed = {
            "accounts.google.com",
            "oauth2.googleapis.com",
            "openidconnect.googleapis.com",
            "www.googleapis.com",
            "gmail.googleapis.com",
        }
        host_re = re.compile(r"https://([A-Za-z0-9.-]+)")
        all_hosts = set()
        for rel in ("core/google_services_token.py",
                    "core/gemini_oauth.py",
                    "core/google_signin.py"):
            text = (_PACKAGE_ROOT / rel).read_text(encoding="utf-8")
            hosts = set(host_re.findall(text))
            all_hosts |= hosts
            self.assertEqual(hosts, hosts & allowed,
                             f"{rel} names a non-Google host: "
                             f"{sorted(hosts - allowed)}")
        # The token does go to Google hosts somewhere (a file
        # with no host at all, like google_signin.py, is
        # compliant — it only means that file names no endpoint).
        self.assertTrue(all_hosts)


class DoctorTokenStoreTests(unittest.TestCase):
    def _run_check(self):
        doctor = _load_doctor()
        doctor._counts = {"PASS": 0, "WARN": 0, "FAIL": 0}
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            doctor.check_secrets_storage()
        return dict(doctor._counts), buf.getvalue()

    def _patch_va_data_dir(self, path):
        """doctor.py reads voice_assistant.core.* — a SECOND copy
        of the core modules in tests that import top-level core.*
        (doctor._register_package points the voice_assistant
        package at the same tree, but Python still builds a
        second module object.) Point that copy's DATA_DIR at the
        temp dir too, or the check reads the real data dir.
        Returns the previous DATA_DIR for restore."""
        doctor = _load_doctor()
        doctor._register_package()
        import voice_assistant.core.config as _va_cfg

        orig = _va_cfg.DATA_DIR
        _va_cfg.DATA_DIR = pathlib.Path(path)
        return orig

    def test_doctor_names_the_envelope_fallback(self):
        with _TempDataDir() as tmp:
            import core.google_services_token as _gst

            _gst._save_token_text(
                _fake_token_json(scopes=list(_gst.SCOPES)),
                "google_token.json")
            orig_va = self._patch_va_data_dir(tmp)
            try:
                counts, out = self._run_check()
            finally:
                import voice_assistant.core.config as _va_cfg

                _va_cfg.DATA_DIR = orig_va
            self.assertEqual(counts["FAIL"], 0)
            self.assertIn("Google sign-in: envelope file", out)
            self.assertIn("keyring unavailable", out)

    def test_doctor_names_the_keyring_store(self):
        from core.desktop import keyring_store as _ks

        fake = _FakeKeyringBackend()
        _ks.set_backend(fake)
        try:
            with _TempDataDir() as tmp:
                import core.google_services_token as _gst

                _gst._save_token_text(
                    _fake_token_json(scopes=list(_gst.SCOPES)),
                    "google_token.json")
                orig_va = self._patch_va_data_dir(tmp)
                import voice_assistant.core.desktop.keyring_store as _va_ks

                _va_ks.set_backend(fake)
                try:
                    counts, out = self._run_check()
                finally:
                    import voice_assistant.core.config as _va_cfg

                    _va_cfg.DATA_DIR = orig_va
                    _va_ks.reset_backend()
                self.assertEqual(counts["FAIL"], 0)
                self.assertIn("Google sign-in: keyring", out)
        finally:
            _ks.reset_backend()


if __name__ == "__main__":
    unittest.main()
