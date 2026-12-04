"""Tier 3 (Google auth) fix regressions — debug sweep, 2026-12-04.

Every test here pins a Tier 3 fix with fake tokens, fake
services and stubs only: no network, no live Google calls, no
real account. google-auth is required for the credential tests
(they skip without it); the rest run on the stdlib alone.
"""
import json
import os
import pathlib
import re
import tempfile
import unittest
from unittest import mock

_GOOGLE_AUTH = True
try:
    import google.oauth2.credentials  # noqa: F401
except Exception:  # noqa: BLE001
    _GOOGLE_AUTH = False

_GMAIL_READ = "https://www.googleapis.com/auth/gmail.readonly"


def _fake_token_json(scopes=None, expiry="2999-01-01T00:00:00Z",
                     refresh_token="fake-refresh-token"):
    data = {
        "token": "fake-access-token",
        "refresh_token": refresh_token,
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "fake-client-id",
        "client_secret": "fake-secret",
        "scopes": scopes or [],
        "expiry": expiry,
    }
    return json.dumps(data)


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


class _Req:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error

    def execute(self):
        if self.error is not None:
            raise self.error
        return self.response


class _FakeGmailMessages:
    def __init__(self, total, calls, error=None):
        self.total = total
        self.calls = calls
        self.error = error

    def list(self, **kwargs):
        self.calls.append(dict(kwargs))
        if self.error is not None:
            return _Req(error=self.error)
        page = {"messages": [{"id": "msg-%d" % i}
                             for i in range(self.total)],
                "resultSizeEstimate": self.total}
        return _Req(page)

    def get(self, **kwargs):
        mid = kwargs.get("id") or "msg-0"
        i = int(mid.split("-")[1]) if mid.startswith("msg-") else 0
        return _Req({
            "payload": {"headers": [
                {"name": "From", "value": "sender%d@example.com" % i},
                {"name": "Subject", "value": "Subject %d" % i},
                {"name": "Date",
                 "value": "Thu, 12 Nov 2026 10:00:00 +0000"},
            ]},
            "snippet": "preview %d" % i,
        })


class _FakeGmail:
    def __init__(self, total=3, calls=None, error=None):
        self.calls = calls if calls is not None else []
        self._messages = _FakeGmailMessages(total, self.calls, error)

    def users(self):
        return self

    def messages(self):
        return self._messages


def _event(i, when, **extra):
    ev = {
        "id": "ev-%d" % i,
        "summary": "Event %d" % i,
        "start": {"dateTime": when},
        "end": {"dateTime": when},
        "updated": "2026-11-12T10:00:00Z",
    }
    ev.update(extra)
    return ev


class _FakeCalendar:
    """calendarList + events().list, recording calendarId args."""

    def __init__(self, events, calls, calendars=None):
        self.events_list = list(events)
        self.calls = calls
        self.calendars = calendars

    def calendarList(self):
        return self

    def events(self):
        return self

    def list(self, **kwargs):
        if "calendarId" not in kwargs:
            items = self.calendars
            if items is None:
                items = [{"id": "primary", "primary": True}]
            return _Req({"items": items})
        self.calls.append(dict(kwargs))
        page = {"items": self.events_list}
        return _Req(page)

    def get(self, **kwargs):
        return _Req(self.events_list[0] if self.events_list else {})

    def insert(self, **kwargs):
        return _Req({"id": "new-ev", "htmlLink": "https://x/"})

    def delete(self, **kwargs):
        return _Req({})


# ---------------------------------------------------------------- A1
class DisconnectTests(unittest.TestCase):
    def test_shared_refresh_token_skips_revocation(self):
        import core.google_services_token as _gst

        calls = []
        with _TempDataDir():
            _gst._save_token_text(
                _fake_token_json(refresh_token="shared-refresh"),
                "gemini_token.json")
            _gst._save_token_text(
                _fake_token_json(refresh_token="shared-refresh"),
                "google_token.json")
            with mock.patch("urllib.request.urlopen",
                           side_effect=lambda *a, **k: calls.append(a)):
                message = _gst.disconnect("gemini_token.json", "signed out")
            self.assertEqual(calls, [])  # no revoke call at all
            self.assertFalse(
                _gst._token_path("gemini_token.json").exists())
            # The other side stays connected.
            self.assertTrue(
                _gst._token_path("google_token.json").exists())
            self.assertIn("stays connected", message)

    def test_different_refresh_token_revokes(self):
        import core.google_services_token as _gst

        calls = []
        with _TempDataDir():
            _gst._save_token_text(
                _fake_token_json(refresh_token="refresh-A"),
                "gemini_token.json")
            _gst._save_token_text(
                _fake_token_json(refresh_token="refresh-B"),
                "google_token.json")

            class _Resp:
                def close(self):
                    pass

            with mock.patch("urllib.request.urlopen",
                           side_effect=lambda *a, **k: (
                               calls.append(a), _Resp())[1]):
                message = _gst.disconnect("gemini_token.json",
                                          "signed out")
            self.assertEqual(len(calls), 1)  # revoke attempted
            self.assertEqual(message, "signed out")
            self.assertFalse(
                _gst._token_path("gemini_token.json").exists())
            self.assertTrue(
                _gst._token_path("google_token.json").exists())


# ------------------------------------------------------- B1/B2 gating
class GmailReadGateTests(unittest.TestCase):
    def _gate_with_scopes(self, scopes):
        """A real gate: _resolve_service faked to a fake Gmail
        service, the scope decision made from a real token file."""
        import core.google_services_services as _svc

        fake = _FakeGmail(3)
        orig = _svc._resolve_service
        _svc._resolve_service = lambda api, version: (fake, "ok", "")
        self.addCleanup(setattr, _svc, "_resolve_service", orig)
        return fake

    @unittest.skipUnless(_GOOGLE_AUTH, "google-auth unavailable")
    def test_token_without_gmail_readonly_is_refused_up_front(self):
        import core.google_services_gmail as gmail
        import core.google_signin as _gsi

        with _TempDataDir():
            fake = self._gate_with_scopes(list(_gsi.VYUK_SCOPES))
            import core.google_services_token as _gst

            _gst._save_token_text(
                _fake_token_json(scopes=list(_gsi.VYUK_SCOPES)),
                "google_token.json")
            out = gmail.unread_email(limit=8)
            self.assertIn(
                "Mail reading isn't part of the free sign-in", out)
            # The API was never attempted.
            self.assertEqual(fake.calls, [])

    @unittest.skipUnless(_GOOGLE_AUTH, "google-auth unavailable")
    def test_token_with_gmail_readonly_proceeds(self):
        import core.google_services_gmail as gmail
        import core.google_signin as _gsi

        with _TempDataDir():
            fake = self._gate_with_scopes(
                list(_gsi.VYUK_SCOPES) + [_GMAIL_READ])
            import core.google_services_token as _gst

            _gst._save_token_text(_fake_token_json(
                scopes=list(_gsi.VYUK_SCOPES) + [_GMAIL_READ]),
                "google_token.json")
            out = gmail.unread_email(limit=8)
            self.assertEqual(out.count("• "), 3)
            self.assertEqual(len(fake.calls), 1)

    @unittest.skipUnless(_GOOGLE_AUTH, "google-auth unavailable")
    def test_403_scope_refusal_is_not_a_transient_failure(self):
        import core.google_services_gmail as gmail
        import core.google_signin as _gsi

        with _TempDataDir():
            fake = _FakeGmail(0, error=Exception(
                "403 insufficientPermissions"))
            import core.google_services_services as _svc

            orig = _svc._resolve_service
            _svc._resolve_service = lambda a, v: (fake, "ok", "")
            self.addCleanup(setattr, _svc, "_resolve_service", orig)
            import core.google_services_token as _gst

            _gst._save_token_text(_fake_token_json(
                scopes=list(_gsi.VYUK_SCOPES) + [_GMAIL_READ]),
                "google_token.json")
            out = gmail.unread_email(limit=8)
            self.assertIn(
                "Mail reading isn't part of the free sign-in", out)
            self.assertNotIn("just now", out)
            self.assertEqual(len(fake.calls), 1)  # never retried
            out2 = gmail.search_email("invoice", limit=8)
            self.assertIn(
                "Mail reading isn't part of the free sign-in", out2)


# --------------------------------------------------- A7/A8/A13 tokens
@unittest.skipUnless(_GOOGLE_AUTH, "google-auth unavailable")
class TokenLifecycleTests(unittest.TestCase):
    def test_expired_token_without_refresh_token_is_auth(self):
        import core.google_services_token as _gst

        with _TempDataDir():
            _gst._save_token_text(
                _fake_token_json(expiry="2020-01-01T00:00:00Z",
                                 refresh_token=""),
                "google_token.json")
            creds, state, detail = _gst._load_credentials_detailed()
            self.assertIsNone(creds)
            self.assertEqual(state, "auth")
            self.assertIn("no refresh token", detail)

    def test_save_failure_after_refresh_keeps_credentials(self):
        import core.google_services_token as _gst
        from google.oauth2.credentials import Credentials

        with _TempDataDir():
            _gst._save_token_text(
                _fake_token_json(expiry="2020-01-01T00:00:00Z"),
                "google_token.json")
            orig_refresh = Credentials.refresh
            orig_save = _gst._save_credentials

            def _fake_refresh(self, request, **kwargs):
                self.token = "refreshed-token"

            _gst._save_credentials = mock.Mock(
                side_effect=RuntimeError("disk full"))
            Credentials.refresh = _fake_refresh
            try:
                creds, state, detail = (
                    _gst._load_credentials_detailed())
            finally:
                Credentials.refresh = orig_refresh
                _gst._save_credentials = orig_save
            self.assertIsNotNone(creds)
            self.assertEqual(creds.token, "refreshed-token")
            self.assertEqual(state, "ok")
            self.assertIn("couldn't save the refreshed sign-in", detail)

    def test_stored_scopes_survive_load(self):
        import core.google_services_token as _gst
        from google.oauth2.credentials import Credentials

        stored = ["https://www.googleapis.com/auth/gmail.send"]
        text = _fake_token_json(scopes=stored)
        creds = _gst._credentials_from_token_text(
            Credentials, text, None, "google_token.json")
        self.assertIsNotNone(creds)
        self.assertEqual(list(creds.scopes or []), stored)

    def test_unrecoverable_client_errors(self):
        import core.google_services_token as _gst

        for msg in ("invalid_client: bad client",
                    "unauthorized_client: not authorized",
                    "deleted_client: client deleted"):
            self.assertTrue(
                _gst._is_unrecoverable_refresh_error(Exception(msg)),
                msg)
        self.assertFalse(_gst._is_unrecoverable_refresh_error(
            Exception("connection timed out")))


# ------------------------------------------------------- A2/A3/A10
class ConnectAllTests(unittest.TestCase):
    def _fake_creds(self, granted_scopes=None):
        class _Creds:
            def __init__(self):
                self.granted_scopes = granted_scopes

            def to_json(self):
                return _fake_token_json()

        return _Creds()

    def _patch_flow(self, signin, creds):
        import core.google_services_token as _gst

        orig_run = _gst._run_flow
        orig_cfg = signin.client_config
        orig_email = signin.current_account_email
        _gst._run_flow = lambda config, scopes: creds
        signin.client_config = lambda: {"installed": {}}
        signin.current_account_email = lambda: None
        self.addCleanup(setattr, _gst, "_run_flow", orig_run)
        self.addCleanup(setattr, signin, "client_config", orig_cfg)
        self.addCleanup(setattr, signin, "current_account_email",
                        orig_email)

    def test_second_save_failure_rolls_back_the_first(self):
        import core.google_services_token as _gst
        import core.google_signin as _gsi

        with _TempDataDir():
            _gst._save_token_text(
                _fake_token_json(refresh_token="old-refresh"),
                "gemini_token.json")
            _gst._save_token_text(
                _fake_token_json(refresh_token="old-refresh"),
                "google_token.json")
            self._patch_flow(_gsi, self._fake_creds())
            orig_save = _gst._save_credentials

            def _fail_second(creds, name):
                if name == "google_token.json":
                    raise RuntimeError("disk full")
                return orig_save(creds, name)

            _gst._save_credentials = _fail_second
            self.addCleanup(setattr, _gst, "_save_credentials",
                            orig_save)
            message = _gsi.connect_all()
            self.assertIn("couldn't save the sign-in", message)
            self.assertIn("no sign-in was kept", message)
            # Both files still hold the OLD credential.
            for name in ("gemini_token.json", "google_token.json"):
                text = _gst._read_token_text(name)
                self.assertIn("old-refresh", text)

    def test_partial_grant_names_the_missing_capability(self):
        import core.google_services_token as _gst
        import core.google_signin as _gsi

        granted = [s for s in _gsi.VYUK_SCOPES
                   if "gmail.send" not in s]
        with _TempDataDir():
            self._patch_flow(_gsi, self._fake_creds(granted))
            message = _gsi.connect_all()
            self.assertIn("Connected to Google", message)
            self.assertIn("sending mail", message)
            self.assertIn("Reconnect Google", message)

    def test_full_grant_has_no_missing_note(self):
        import core.google_signin as _gsi

        with _TempDataDir():
            self._patch_flow(
                _gsi, self._fake_creds(list(_gsi.VYUK_SCOPES)))
            message = _gsi.connect_all()
            self.assertIn("Connected to Google", message)
            self.assertNotIn("granted only part", message)

    def test_replacement_warning_names_the_account(self):
        import core.google_signin as _gsi

        text = _gsi.replacement_warning_text("a@example.com")
        self.assertIn("a@example.com", text)
        self.assertIn("replace", text.lower())


# ------------------------------------------------- A14/O1/C1–C5/S1/S3
class PackagedOAuthTests(unittest.TestCase):
    def test_malformed_first_candidate_does_not_abort_search(self):
        import core.packaged_oauth as _po

        with tempfile.TemporaryDirectory() as d1, \
                tempfile.TemporaryDirectory() as d2:
            bad = pathlib.Path(d1) / "vyuk_oauth_codes.json"
            bad.write_text("{not json", encoding="utf-8")
            good = pathlib.Path(d2) / "vyuk_oauth_codes.json"
            good.write_text(json.dumps({
                "client_id": "1-abc.apps.googleusercontent.com",
                "client_secret": "GOCSPX-abcdefghij1234567890",
            }), encoding="utf-8")
            orig = _po._candidate_dirs
            _po._candidate_dirs = lambda exe_dir=None: [
                pathlib.Path(d1), pathlib.Path(d2)]
            try:
                found = _po.bundled_oauth_codes(frozen=True)
            finally:
                _po._candidate_dirs = orig
            self.assertEqual(
                found["client_id"], "1-abc.apps.googleusercontent.com")

    def test_non_dict_first_candidate_does_not_abort_search(self):
        import core.packaged_oauth as _po

        with tempfile.TemporaryDirectory() as d1, \
                tempfile.TemporaryDirectory() as d2:
            bad = pathlib.Path(d1) / "vyuk_oauth_codes.json"
            bad.write_text("[1, 2]", encoding="utf-8")
            good = pathlib.Path(d2) / "vyuk_oauth_codes.json"
            good.write_text(json.dumps({
                "client_id": "1-abc.apps.googleusercontent.com",
                "client_secret": "GOCSPX-abcdefghij1234567890",
            }), encoding="utf-8")
            orig = _po._candidate_dirs
            _po._candidate_dirs = lambda exe_dir=None: [
                pathlib.Path(d1), pathlib.Path(d2)]
            try:
                found = _po.bundled_oauth_codes(frozen=True)
            finally:
                _po._candidate_dirs = orig
            self.assertIsNotNone(found)


class OAuthCodesGateTests(unittest.TestCase):
    def _env(self, cid, secret):
        return {"GEMINI_OAUTH_CLIENT_ID": cid,
                "GEMINI_OAUTH_CLIENT_SECRET": secret}

    def test_placeholders_are_rejected(self):
        import installer.check_oauth_codes as _gate

        for cid, secret in (
                ("id", "secret"),
                ("TODO", "GOCSPX-abcdefghij1234567890"),
                ("123456789012-abc.apps.googleusercontent.com",
                 "your-client-secret"),
                ("xxx", "xxx")):
            ok, detail = _gate.check_oauth_codes(self._env(cid, secret))
            self.assertFalse(ok, (cid, secret))
            self.assertIn("placeholder", detail)

    def test_wrong_shapes_are_rejected(self):
        import installer.check_oauth_codes as _gate

        ok, detail = _gate.check_oauth_codes(self._env(
            "not-a-google-client", "GOCSPX-abcdefghij1234567890"))
        self.assertFalse(ok)
        self.assertIn("shaped like", detail)
        ok, detail = _gate.check_oauth_codes(self._env(
            "123456789012-abc.apps.googleusercontent.com", "short"))
        self.assertFalse(ok)
        self.assertIn("shaped like", detail)

    def test_real_shapes_are_accepted(self):
        import installer.check_oauth_codes as _gate

        ok, _detail = _gate.check_oauth_codes(self._env(
            "123456789012-abcdefghijklmnopqrstuvwxyz123456"
            ".apps.googleusercontent.com",
            "GOCSPX-abcdefghij1234567890"))
        self.assertTrue(ok)


class ConfigEnvTests(unittest.TestCase):
    def _patch_root(self, root):
        import core.config as _cfg

        orig = _cfg.PROJECT_ROOT
        _cfg.PROJECT_ROOT = pathlib.Path(root)
        self.addCleanup(setattr, _cfg, "PROJECT_ROOT", orig)
        return pathlib.Path(root)

    def test_secret_env_keys_come_from_the_spec(self):
        import core.config_env as _ce

        self.assertIn("RUSTIC_PASSWORD", _ce.SECRET_ENV_KEYS)
        self.assertIn("GEMINI_OAUTH_CLIENT_SECRET",
                      _ce.SECRET_ENV_KEYS)
        self.assertEqual(len(_ce.SECRET_ENV_KEYS), 5)
        # An identifier is not a secret.
        self.assertNotIn("GOOGLE_CLIENT_ID", _ce.SECRET_ENV_KEYS)

    def test_stale_tmp_is_removed_and_env_is_0600(self):
        import core.config_env as _ce

        with tempfile.TemporaryDirectory() as d:
            root = self._patch_root(d)
            (root / ".env.tmp").write_text("STALE=1\n", encoding="utf-8")
            old_umask = os.umask(0o022)
            try:
                _ce._write_env({"BRAIN_ENGINE": "local"})
            finally:
                os.umask(old_umask)
            self.assertFalse((root / ".env.tmp").exists())
            import stat

            mode = (root / ".env").stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)
            self.assertIn("BRAIN_ENGINE=local",
                          (root / ".env").read_text(encoding="utf-8"))

    def test_whitespace_before_equals_is_matched(self):
        import core.config_env as _ce

        with tempfile.TemporaryDirectory() as d:
            root = self._patch_root(d)
            (root / ".env").write_text(
                "BRAIN_ENGINE = old\nOTHER=1\n", encoding="utf-8")
            _ce._write_env({"BRAIN_ENGINE": "local"})
            lines = (root / ".env").read_text(
                encoding="utf-8").splitlines()
            self.assertEqual(lines.count("BRAIN_ENGINE=local"), 1)
            self.assertNotIn("BRAIN_ENGINE = old", lines)
            self.assertIn("OTHER=1", lines)

    def test_one_quote_pair_only_is_stripped(self):
        import core.config_env as _ce

        self.assertEqual(_ce._strip_one_quote_pair('"abc"'), "abc")
        self.assertEqual(_ce._strip_one_quote_pair("'abc'"), "abc")
        self.assertEqual(_ce._strip_one_quote_pair('""abc""'), '"abc"')
        self.assertEqual(_ce._strip_one_quote_pair('"abc'), '"abc')
        self.assertEqual(_ce._strip_one_quote_pair("plain"), "plain")

    def test_double_quoted_value_round_trips(self):
        import core.config_env as _ce

        with tempfile.TemporaryDirectory() as d:
            root = self._patch_root(d)
            (root / ".env").write_text(
                'BRAIN_ENGINE=""local""\n', encoding="utf-8")
            self.assertEqual(
                _ce._stored_env_file_value("BRAIN_ENGINE"), '"local"')
            self.assertEqual(
                _ce._read_env_file_dict()["BRAIN_ENGINE"], '"local"')


class SecretsStoreTests(unittest.TestCase):
    def test_corrupt_machine_key_fails_hard(self):
        import core.secrets_store as _ss

        with tempfile.TemporaryDirectory() as d:
            _ss.set_key_dir(d)
            self.addCleanup(_ss.set_key_dir, None)
            (pathlib.Path(d) / ".vyuk_secret_key").write_text(
                "not-a-key", encoding="ascii")
            with self.assertRaises(_ss.CorruptMachineKeyError):
                _ss.protect_bytes(b"secret")

    def test_stable_keyring_ref_overwrites(self):
        import core.secrets_store as _ss

        store = {}

        class _FakeKeyring:
            def set_password(self, service, ref, value):
                store[(service, ref)] = value

            def get_password(self, service, ref):
                return store.get((service, ref))

        orig_module = _ss._keyring_module
        _ss._keyring_module = lambda: _FakeKeyring()
        _ss.force_backend(_ss.BACKEND_KEYRING)
        try:
            env1 = _ss.protect_text("value-one", key_id="env:FOO")
            env2 = _ss.protect_text("value-two", key_id="env:FOO")
            env3 = _ss.protect_text("value-three", key_id="env:BAR")
            refs = [e.split(":", 2)[2] for e in (env1, env2, env3)]
            # Same logical secret → same keyring entry, overwritten.
            self.assertEqual(refs[0], refs[1])
            self.assertNotEqual(refs[0], refs[2])
            self.assertEqual(len(store), 2)
            self.assertEqual(_ss.unprotect_text(env2), "value-two")
            self.assertEqual(_ss.unprotect_text(env3), "value-three")
        finally:
            _ss._keyring_module = orig_module
            _ss.force_backend(None)

    def test_envelope_backend_names_the_stored_backend(self):
        import core.secrets_store as _ss

        with tempfile.TemporaryDirectory() as d:
            _ss.set_key_dir(d)
            self.addCleanup(_ss.set_key_dir, None)
            _ss.force_backend(_ss.BACKEND_MACHINE_KEY)
            try:
                envelope = _ss.protect_text("secret")
            finally:
                _ss.force_backend(None)
            self.assertEqual(_ss.envelope_backend(envelope),
                             "machine-key")
            self.assertIsNone(_ss.envelope_backend("plaintext"))
            self.assertIsNone(_ss.envelope_backend(""))


class TokenFilePermsTests(unittest.TestCase):
    def test_token_file_is_created_0600(self):
        import core.google_services_token as _gst

        with _TempDataDir() as d:
            old_umask = os.umask(0o022)
            try:
                _gst._save_token_text(_fake_token_json(),
                                      "google_token.json")
            finally:
                os.umask(old_umask)
            import stat

            mode = (d / "google_token.json").stat().st_mode & 0o777
            self.assertEqual(mode, 0o600)
            self.assertFalse((d / "google_token.json.tmp").exists())


# ------------------------------------------------------- B3/B4/B7/B8
class CalendarFixTests(unittest.TestCase):
    def _calendar_seam(self, fake):
        """Installs the fake on every service seam the calendar
        module uses: _service_or_failure (reads/writes),
        _write_service_or_failure (create/cancel) and
        _calendar_service_or_none (next_events/events_in_range)."""
        import core.google_services_calendar as cal

        orig = cal._service_or_failure
        orig_write = cal._write_service_or_failure
        orig_none = cal._calendar_service_or_none
        cal._service_or_failure = lambda k, t: (fake, "")
        cal._write_service_or_failure = lambda k, t, s, a: (fake, "")
        cal._calendar_service_or_none = lambda: fake
        self.addCleanup(setattr, cal, "_service_or_failure", orig)
        self.addCleanup(setattr, cal, "_write_service_or_failure",
                        orig_write)
        self.addCleanup(setattr, cal, "_calendar_service_or_none",
                        orig_none)
        return fake

    def test_resolve_event_stays_on_the_given_calendar(self):
        import core.google_services_calendar as cal

        calls = []
        events = [_event(0, "2026-11-23T15:00:00+05:30",
                         summary="Dentist")]
        fake = _FakeCalendar(events, calls)
        matches, failure = cal._resolve_event(
            fake, "Dentist", "2026-11-23", "secondary-id")
        self.assertEqual(failure, "")
        self.assertEqual(len(matches), 1)
        self.assertTrue(
            all(c.get("calendarId") == "secondary-id" for c in calls))
        self.assertTrue(calls)

    def test_next_events_reads_all_calendars(self):
        import core.google_services_calendar as cal

        calls = []
        calendars = [{"id": "primary", "primary": True},
                     {"id": "work-cal", "summary": "Work"}]

        class _PerCalendar(_FakeCalendar):
            def list(self, **kwargs):
                if "calendarId" not in kwargs:
                    return _Req({"items": calendars})
                self.calls.append(dict(kwargs))
                cid = kwargs.get("calendarId")
                # One distinct event per calendar.
                ev = _event(0 if cid == "primary" else 1,
                            "2026-11-23T15:00:00+05:30",
                            summary="Dentist" if cid == "primary"
                            else "Standup")
                return _Req({"items": [ev]})

        fake = _PerCalendar([], calls, calendars=calendars)
        self._calendar_seam(fake)
        found = cal.next_events(within_hours=48, limit=20)
        seen = {c.get("calendarId") for c in calls}
        self.assertEqual(seen, {"primary", "work-cal"})
        self.assertEqual(len(found), 2)
        self.assertEqual({e["title"] for e in found},
                         {"Dentist", "Standup"})

    def test_create_event_api_failure_is_a_failed_outcome(self):
        import core.google_services_calendar as cal

        class _Failing(_FakeCalendar):
            def insert(self, **kwargs):
                raise Exception("503 Backend Error")

        fake = _Failing([], [])
        self._calendar_seam(fake)
        out = cal.create_event("Test", "2026-11-23 15:00",
                               "2026-11-23 16:00")
        import core.tool_outcome as _outcome

        self.assertEqual(_outcome.outcome_kind(out), "failed")

    def test_find_free_slots_ignores_self_declined(self):
        import core.google_services_calendar as cal

        import datetime

        day = (datetime.date.today()
               + datetime.timedelta(days=2)).isoformat()
        calls = []
        declined = _event(
            0, f"{day}T15:00:00+05:30",
            end={"dateTime": f"{day}T16:00:00+05:30"},
            attendees=[{"self": True, "responseStatus": "declined"}])
        fake = _FakeCalendar([declined], calls)
        self._calendar_seam(fake)
        out = cal.find_free_slots(day, duration_minutes=60)
        # The declined meeting blocks nothing: the whole working
        # day is free, including the 15:00 hour it would have
        # occupied. (An accepted event there would split the
        # range — the range below is the proof it didn't.)
        self.assertIn("08:00–20:00", out)


class GmailWriteFailureTests(unittest.TestCase):
    def test_send_email_api_failure_is_a_failed_outcome(self):
        import core.google_services_gmail as gmail

        class _Failing(_FakeGmail):
            def send(self, **kwargs):
                return _Req(error=Exception("503 Backend Error"))

        fake = _Failing()
        orig = gmail._write_service_or_failure
        gmail._write_service_or_failure = (
            lambda k, t, s, a: (fake, ""))
        self.addCleanup(setattr, gmail, "_write_service_or_failure",
                        orig)
        out = gmail.send_email("a@example.com", "Hi", "body")
        import core.tool_outcome as _outcome

        self.assertEqual(_outcome.outcome_kind(out), "failed")


# ------------------------------------------------------------ B5/B6
class SyncFixTests(unittest.TestCase):
    def _state(self):
        import core.connector_sync as _cs

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = pathlib.Path(tmp.name) / "state.json"
        orig = _cs.sync_state_path
        _cs.sync_state_path = lambda: path
        self.addCleanup(setattr, _cs, "sync_state_path", orig)
        return _cs.SyncState(path)

    def test_failed_render_is_not_marked_seen(self):
        import core.google_services_sync as syncmod

        class _FlakyMessages(_FakeGmailMessages):
            def get(self, **kwargs):
                if kwargs.get("id") == "msg-1":
                    return _Req(error=Exception("404 not found"))
                return super().get(**kwargs)

        class _FlakyGmail(_FakeGmail):
            def __init__(self):
                self.calls = []
                self._messages = _FlakyMessages(3, self.calls)

        state = self._state()
        out = syncmod._sync_gmail(_FlakyGmail(), state, full=True)
        self.assertIn("couldn't be loaded", out)
        seen = state.get("gmail_unread").get("seen_ids") or []
        self.assertIn("msg-0", seen)
        self.assertIn("msg-2", seen)
        self.assertNotIn("msg-1", seen)

    def test_cancelled_event_is_reported_not_vanished(self):
        import core.google_services_sync as syncmod

        now = "2026-11-12T10:00:00+00:00"
        events = [
            _event(0, "2026-11-13T15:00:00+05:30", summary="Dentist"),
            _event(1, "2026-11-13T16:00:00+05:30", summary="Standup",
                   status="cancelled"),
        ]
        state = self._state()
        out = syncmod._sync_calendar(_FakeCalendar(events, []),
                                     state, full=True)
        self.assertIn("Cancelled", out)
        self.assertIn("Standup", out)


if __name__ == "__main__":
    unittest.main()
