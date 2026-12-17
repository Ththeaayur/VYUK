from __future__ import annotations

import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class PasswordDeleteError(Exception):
    pass


class _FakeKeyringBackend:
    def __init__(self):
        self.store = {}

    def set_password(self, service, username, secret):
        self.store[(service, username)] = secret

    def get_password(self, service, username):
        return self.store.get((service, username))

    def delete_password(self, service, username):
        try:
            del self.store[(service, username)]
        except KeyError:
            raise PasswordDeleteError("no secret") from None


def _token_json(refresh, expiry="2999-01-01T00:00:00Z"):
    return json.dumps({
        "token": "access-" + refresh,
        "refresh_token": refresh,
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "fake-client",
        "client_secret": "fake-secret",
        "scopes": [],
        "expiry": expiry,
    })


class _FakeCreds:
    def __init__(self, refresh):
        self.refresh_token = refresh
        self.token = "access-" + refresh

    def to_json(self):
        return _token_json(self.refresh_token)


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = pathlib.Path(self.tmp.name)
        import core.config as cfg
        from core.desktop import keyring_store as ks

        self.cfg = cfg
        self.orig_data_dir = cfg.DATA_DIR
        cfg.DATA_DIR = self.base
        self.backend = _FakeKeyringBackend()
        ks.set_backend(self.backend)
        self.ks = ks
        from core import audit_chain

        audit_chain.configure(data_dir=self.base)
        self.audit_chain = audit_chain

    def tearDown(self):
        self.audit_chain.reset_configuration()
        self.ks.reset_backend()
        self.cfg.DATA_DIR = self.orig_data_dir
        self.tmp.cleanup()

    def make_profiles(self, google="own"):
        import core.profiles as prof

        pdir = self.base / "profiles"
        (pdir / "owner").mkdir(parents=True, exist_ok=True)
        (pdir / "guest").mkdir(parents=True, exist_ok=True)
        registry = {"profiles": {
            "owner": {"slug": "owner", "name": "Owner",
                      "manifest": {"google": "own"}},
            "guest": {"slug": "guest", "name": "Guest",
                      "manifest": {"google": google}}}}
        (pdir / "profiles.json").write_text(json.dumps(registry))
        return prof

    def save_both(self, refresh):
        import core.google_services_token as tok

        tok._save_token_text(_token_json(refresh),
                             "google_token.json")
        tok._save_token_text(_token_json(refresh),
                             "gemini_token.json")
        return tok


class ProfileTokenIsolationTests(_Base):
    def test_guest_cannot_read_owner_token(self):
        tok = self.save_both("OWNER")
        prof = self.make_profiles()
        prof._set_active(self.base, "guest")
        self.assertFalse(tok.is_connected("google_token.json"))
        self.assertFalse(tok.is_connected("gemini_token.json"))
        self.assertEqual(tok._read_refresh_token(), "")

    def test_guest_disconnect_leaves_owner_connected(self):
        tok = self.save_both("OWNER")
        prof = self.make_profiles()
        prof._set_active(self.base, "guest")
        with mock.patch("urllib.request.urlopen") as urlopen:
            urlopen.return_value.close = lambda: None
            tok.disconnect("google_token.json")
        prof._set_active(self.base, "owner")
        self.assertTrue(tok.is_connected("google_token.json"))
        self.assertEqual(tok._read_refresh_token(), "OWNER")

    def test_guest_own_account_is_separate_slot(self):
        tok = self.save_both("OWNER")
        prof = self.make_profiles()
        prof._set_active(self.base, "guest")
        tok._save_token_text(_token_json("GUEST"),
                             "google_token.json")
        self.assertEqual(tok._read_refresh_token(), "GUEST")
        prof._set_active(self.base, "owner")
        self.assertEqual(tok._read_refresh_token(), "OWNER")
        usernames = {u for _s, u in self.backend.store}
        self.assertIn("google:default", usernames)
        self.assertIn("google:guest", usernames)

    def test_recovered_profile_cannot_read_owner_token(self):
        tok = self.save_both("OWNER")
        prof = self.make_profiles()
        (self.base / "profiles" / "active.json").write_text(
            json.dumps({"active": "nobody"}))
        self.assertEqual(prof.active_profile(self.base),
                         "recovered")
        self.assertFalse(tok.is_connected("google_token.json"))

    def test_profile_removal_deletes_guest_token_slot(self):
        import core.google_services_token as tok

        prof = self.make_profiles()
        prof._set_active(self.base, "guest")
        tok._save_token_text(_token_json("GUEST"),
                             "google_token.json")
        tok.delete_profile_token_stores("guest")
        self.assertFalse(tok.is_connected("google_token.json"))

    def test_guest_google_none_manifest_refuses_connect(self):
        import core.google_services_token as tok
        import core.google_signin as signin

        prof = self.make_profiles(google="none")
        prof._set_active(self.base, "guest")
        calls = []
        with mock.patch.object(
                tok, "_run_flow",
                side_effect=lambda c, s: calls.append(1)):
            result = tok.connect(
                client_config={"installed": {}},
                scopes=list(tok.BYOK_SCOPES))
        self.assertIn("local only", result)
        self.assertEqual(calls, [])
        with mock.patch.object(
                signin, "client_config",
                return_value={"installed": {}}):
            result = signin.connect_all()
        self.assertIn("local only", result)
        import core.profiles as profiles

        def broken_gate(base):
            raise RuntimeError("registry unreadable")

        with mock.patch.object(
                profiles, "google_allowed", broken_gate), \
                mock.patch.object(
                    tok, "_run_flow",
                    side_effect=lambda c, s: calls.append(1)):
            result = tok.connect(
                client_config={"installed": {}},
                scopes=list(tok.BYOK_SCOPES))
            self.assertIn("could not check", result)
            result = signin.connect_all()
            self.assertIn("could not check", result)
        self.assertEqual(calls, [])


class AccountStateTests(_Base):
    def seed_state(self):
        from core.connector_sync import SyncState
        from core.google_services_gmail import _snooze_path

        state = SyncState()
        state.put("gmail_unread", {
            "since_date": "2026/12/01",
            "seen_ids": ["a1"],
            "last_sync": "2026-12-01T00:00:00+00:00"})
        snooze = _snooze_path()
        snooze.parent.mkdir(parents=True, exist_ok=True)
        snooze.write_text(json.dumps([{
            "message_id": "a1", "sender": "A Sender",
            "subject": "A subject",
            "snooze_until": "2999-01-01"}]))
        return state, snooze

    def test_disconnect_clears_sync_and_snooze(self):
        tok = self.save_both("OWNER")
        state, snooze = self.seed_state()
        with mock.patch("urllib.request.urlopen") as urlopen:
            urlopen.return_value.close = lambda: None
            sentence = tok.disconnect("google_token.json")
        self.assertFalse(state.path.exists())
        self.assertFalse(snooze.exists())
        self.assertIn("snoozed-mail notes", sentence)

    def test_gemini_disconnect_keeps_mail_state(self):
        tok = self.save_both("OWNER")
        state, snooze = self.seed_state()
        with mock.patch("urllib.request.urlopen") as urlopen:
            urlopen.return_value.close = lambda: None
            tok.disconnect("gemini_token.json")
        self.assertTrue(state.path.exists())
        self.assertTrue(snooze.exists())

    def test_account_switch_via_connect_clears_state(self):
        import core.google_services_token as tok

        self.save_both("ACCOUNT-A")
        state, snooze = self.seed_state()
        with mock.patch.object(
                tok, "_run_flow",
                return_value=_FakeCreds("ACCOUNT-B")):
            tok.connect(client_config={"installed": {}},
                        scopes=list(tok.BYOK_SCOPES))
        self.assertFalse(state.path.exists())
        self.assertFalse(snooze.exists())
        self.assertEqual(tok._read_refresh_token(), "ACCOUNT-B")

    def test_same_account_reconnect_keeps_state(self):
        import core.google_services_token as tok

        self.save_both("ACCOUNT-A")
        state, snooze = self.seed_state()
        with mock.patch.object(
                tok, "_run_flow",
                return_value=_FakeCreds("ACCOUNT-A")):
            tok.connect(client_config={"installed": {}},
                        scopes=list(tok.BYOK_SCOPES))
        self.assertTrue(state.path.exists())
        self.assertTrue(snooze.exists())

    def test_sync_state_and_snooze_are_profile_private(self):
        from core.connector_sync import sync_state_path
        from core.google_services_gmail import _snooze_path

        prof = self.make_profiles()
        prof._set_active(self.base, "guest")
        self.assertIn("guest", str(sync_state_path()))
        self.assertIn("guest", str(_snooze_path()))


class MismatchAndVoiceTests(_Base):
    def test_mismatched_pair_detected(self):
        import core.google_services_token as tok
        import core.google_signin as signin

        tok._save_token_text(_token_json("MAIL-B"),
                             "google_token.json")
        tok._save_token_text(_token_json("BRAIN-A"),
                             "gemini_token.json")
        self.assertTrue(signin.accounts_mismatched())
        self.assertTrue(signin.any_connected())
        self.assertIsNone(signin.cached_account_email())

    def test_voice_connect_refuses_half_connected(self):
        import core.google_services_token as tok
        from core.phase18_voice_tools import connect_google

        tok._save_token_text(_token_json("MAIL-B"),
                             "google_token.json")
        result = connect_google()
        self.assertIn("already connected", result)
        self.assertIn("disconnect", result)

    def test_voice_status_names_mismatch(self):
        import core.google_services_token as tok
        from core.phase18_voice_tools import (
            google_connection_status)

        tok._save_token_text(_token_json("MAIL-B"),
                             "google_token.json")
        tok._save_token_text(_token_json("BRAIN-A"),
                             "gemini_token.json")
        with mock.patch.object(
                tok, "is_connected_live", return_value=True):
            result = google_connection_status()
        self.assertIn("different Google accounts", result)

    def test_confirm_view_names_sender(self):
        from core.funnel.tools_gate import _confirmation_args

        view = _confirmation_args("send_email", {
            "to": "x@example.com", "subject": "Hi",
            "body": "hello"})
        self.assertEqual(view["from"],
                         "your connected Google account")
        self.assertEqual(view["to"], "x@example.com")


class RefreshRaceTests(_Base):
    def load_with_refresh(self, side_effect):
        import core.google_services_token as tok

        expired = _token_json(
            "ACCOUNT-A", expiry="2000-01-01T00:00:00Z")
        tok._save_token_text(expired, "google_token.json")

        class Creds:
            expired = True
            refresh_token = "ACCOUNT-A"
            token = "old"

            @classmethod
            def from_authorized_user_info(cls, info, scopes):
                return cls()

            def refresh(self, request):
                side_effect(tok)
                raise RuntimeError("invalid_grant")

        fake_module = mock.MagicMock()
        fake_module.Credentials = Creds
        with mock.patch.dict(
                sys.modules,
                {"google.oauth2.credentials": fake_module}):
            return tok._load_credentials_detailed(
                "google_token.json")

    def test_dead_refresh_does_not_delete_new_account(self):
        def switch(tok):
            tok._save_token_text(_token_json("ACCOUNT-B"),
                                 "google_token.json")

        creds, state, detail = self.load_with_refresh(switch)
        import core.google_services_token as tok

        self.assertIsNone(creds)
        self.assertIn("changed while", detail)
        self.assertEqual(tok._read_refresh_token(), "ACCOUNT-B")


class SyncAccountStampTests(_Base):
    def test_stale_stamp_resets_watermarks(self):
        import core.google_services_token as tok
        from core.connector_sync import SyncState
        from core.google_services_sync import sync_updates

        tok._save_token_text(_token_json("ACCOUNT-B"),
                             "google_token.json")
        state = SyncState()
        state.put("_account", {"fingerprint": "stale-stamp"})
        state.put("gmail_unread", {
            "since_date": "2026/12/01", "seen_ids": ["a1"],
            "last_sync": "2026-12-01T00:00:00+00:00"})
        with mock.patch(
                "core.google_services_sync"
                "._mail_read_service_or_failure",
                return_value=(None, "not connected")), \
                mock.patch(
                "core.google_services_sync"
                "._service_or_failure",
                return_value=(None, "not connected")):
            sync_updates()
        after = SyncState()
        self.assertEqual(after.get("gmail_unread"), {})
        self.assertEqual(
            after.get("_account").get("fingerprint"),
            tok.account_fingerprint())

    def test_mid_sync_switch_discards(self):
        import core.google_services_token as tok
        from core.google_services_sync import sync_updates

        tok._save_token_text(_token_json("ACCOUNT-A"),
                             "google_token.json")

        def switch(*args, **kwargs):
            tok._save_token_text(_token_json("ACCOUNT-B"),
                                 "google_token.json")
            return "Mail: one new message from A"

        with mock.patch(
                "core.google_services_sync"
                "._mail_read_service_or_failure",
                return_value=(object(), "")), \
                mock.patch(
                "core.google_services_sync._sync_gmail",
                side_effect=switch):
            result = sync_updates(sources="mail")
        self.assertIn("changed while syncing", result)
        self.assertNotIn("one new message", result)


if __name__ == "__main__":
    unittest.main()
