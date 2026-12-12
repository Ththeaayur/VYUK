from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _token_json(refresh, scopes=None):
    return json.dumps({
        "token": "fake-access-token",
        "refresh_token": refresh,
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "fake-client-id",
        "client_secret": "fake-secret",
        "scopes": scopes or [],
        "expiry": "2999-01-01T00:00:00Z",
    })


class _FakeCreds:
    def __init__(self, refresh="new-refresh-token", granted=None):
        self.refresh_token = refresh
        self.granted_scopes = granted

    def to_json(self):
        from core.google_signin import VYUK_SCOPES

        return _token_json(self.refresh_token, list(VYUK_SCOPES))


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


class _TempDataDir:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        import core.config as cfg

        self.cfg = cfg
        self.orig = cfg.DATA_DIR

    def __enter__(self):
        self.cfg.DATA_DIR = pathlib.Path(self.tmp.name)
        return pathlib.Path(self.tmp.name)

    def __exit__(self, *exc):
        self.cfg.DATA_DIR = self.orig
        self.tmp.cleanup()


class _GoogleCase(unittest.TestCase):
    def setUp(self):
        from core.desktop import keyring_store as ks

        self.ks = ks
        self.fake = _FakeKeyringBackend()
        ks.set_backend(self.fake)

    def tearDown(self):
        self.ks.reset_backend()

    def seed_old(self, gst):
        for name in ("gemini_token.json", "google_token.json"):
            gst._save_token_text(
                _token_json("old-refresh-token"), name)

    def refresh_of(self, gst, name):
        text = gst._read_token_text(name)
        return json.loads(text)["refresh_token"] if text else None


class RollbackTests(_GoogleCase):
    def test_failed_second_save_restores_keyring_and_file(self):
        import core.google_services_token as gst
        import core.google_signin as gsi
        from core import secrets_store

        with _TempDataDir() as tmp:
            self.seed_old(gst)
            stale = secrets_store.protect_text(
                _token_json("old-refresh-token"))
            (tmp / "google_token.json").write_text(
                stale, encoding="utf-8")
            real_save = gst._save_credentials
            calls = {"n": 0}

            def flaky(creds, name):
                calls["n"] += 1
                if calls["n"] == 2:
                    raise OSError("disk full")
                return real_save(creds, name)

            with mock.patch.object(
                    gst, "_run_flow",
                    lambda cfg, scopes: _FakeCreds()), \
                    mock.patch.object(gsi, "client_config",
                                      lambda: {"installed": {}}), \
                    mock.patch.object(
                        gsi, "current_account_email",
                        lambda: None), \
                    mock.patch.object(gst, "_save_credentials",
                                      flaky):
                message = gsi.connect_all()
            self.assertIn("no sign-in was kept", message)
            self.assertEqual(
                (tmp / "google_token.json").read_text(
                    encoding="utf-8"), stale)
            self.assertFalse((tmp / "gemini_token.json").exists())
            for name in ("gemini_token.json", "google_token.json"):
                self.assertEqual(
                    self.refresh_of(gst, name), "old-refresh-token",
                    name)
                self.assertEqual(
                    gst.token_store_location(name), "keyring", name)

    def test_failed_verify_restores_keyring_and_removes_new(self):
        import core.google_services_token as gst
        import core.google_signin as gsi

        with _TempDataDir():
            self.seed_old(gst)
            with mock.patch.object(
                    gst, "_run_flow",
                    lambda cfg, scopes: _FakeCreds()), \
                    mock.patch.object(gsi, "client_config",
                                      lambda: {"installed": {}}), \
                    mock.patch.object(
                        gsi, "current_account_email",
                        lambda: None), \
                    mock.patch.object(gst, "is_connected",
                                      lambda name: False):
                message = gsi.connect_all()
            self.assertIn("didn't verify", message)
            self.assertIn("no sign-in was kept", message)
            for name in ("gemini_token.json", "google_token.json"):
                self.assertEqual(
                    self.refresh_of(gst, name), "old-refresh-token",
                    name)

    def test_rollback_to_absent_deletes_new_keyring_entry(self):
        import core.google_services_token as gst

        with _TempDataDir():
            snapshot = gst._snapshot_token_store("google_token.json")
            gst._save_token_text(
                _token_json("new-refresh-token"),
                "google_token.json")
            self.assertEqual(
                gst.token_store_location("google_token.json"),
                "keyring")
            self.assertTrue(gst._restore_token_store(
                "google_token.json", snapshot))
            self.assertEqual(
                gst.token_store_location("google_token.json"),
                "none")
            self.assertIsNone(
                gst._read_token_text("google_token.json"))


class ScopeGateTests(_GoogleCase):
    def test_frozen_set_is_the_verified_set_without_youtube(self):
        import core.google_services_token as gst
        import core.google_signin as gsi

        self.assertEqual(
            list(gst.FROZEN_GOOGLE_SCOPES), list(gsi.VYUK_SCOPES))
        self.assertEqual(len(gst.FROZEN_GOOGLE_SCOPES), 11)
        for scope in (
                "https://www.googleapis.com/auth/youtube.upload",
                "https://www.googleapis.com/auth/youtube.force-ssl"):
            self.assertNotIn(scope, gst._KNOWN_SCOPES)
            self.assertNotIn(scope, gsi.VYUK_SCOPES)

    def test_direct_flow_caller_cannot_bypass_the_gate(self):
        import core.google_services_token as gst

        with self.assertRaises(ValueError) as caught:
            gst._run_flow(
                {"installed": {}},
                ["https://www.googleapis.com/auth/youtube.upload"])
        self.assertIn("doesn't use", str(caught.exception))
        with self.assertRaises(ValueError):
            gst._run_flow(
                {"installed": {}},
                ["https://www.googleapis.com/auth/drive"])

    def test_youtube_consent_is_gated_and_changes_nothing(self):
        import core.google_services_token as gst
        import core.google_signin as gsi
        import core.youtube_upload as yu

        with _TempDataDir():
            self.seed_old(gst)
            flow = mock.Mock(side_effect=AssertionError("flow ran"))
            with mock.patch.object(gst, "_run_flow", flow), \
                    mock.patch.object(
                        gsi, "client_config",
                        lambda: {"installed": {}}):
                upload_msg = gsi.connect_youtube_upload()
                studio_msg = yu.connect_youtube_studio()
            flow.assert_not_called()
            self.assertIn("not enabled yet", upload_msg)
            self.assertIn("uploading videos to YouTube", upload_msg)
            self.assertIn("not enabled yet", studio_msg)
            self.assertIn("managing your YouTube videos", studio_msg)
            for message in (upload_msg, studio_msg):
                self.assertIn("verified Google scope set", message)
                self.assertNotIn("https://", message)
                message.encode("ascii")
            for name in ("gemini_token.json", "google_token.json"):
                self.assertEqual(
                    self.refresh_of(gst, name), "old-refresh-token",
                    name)

    def test_youtube_uses_shared_path_once_scope_is_verified(self):
        import core.google_services_token as gst
        import core.google_signin as gsi

        yt = "https://www.googleapis.com/auth/youtube.upload"
        granted = [s for s in gsi.VYUK_SCOPES if "gmail" not in s]
        seen = {}

        def flow(cfg, scopes):
            seen["scopes"] = list(scopes)
            return _FakeCreds(granted=granted)

        with _TempDataDir():
            self.seed_old(gst)
            widened = gst._KNOWN_SCOPES | {yt}
            with mock.patch.object(gst, "_KNOWN_SCOPES", widened), \
                    mock.patch.object(gst, "_run_flow", flow), \
                    mock.patch.object(
                        gsi, "client_config",
                        lambda: {"installed": {}}):
                message = gsi.connect_youtube_upload()
            self.assertEqual(seen["scopes"], gsi.VYUK_SCOPES + [yt])
            self.assertIn("not enabled yet", message)
            self.assertIn("reading your mail", message)
            self.assertIn("saving mail drafts", message)
            self.assertIn("sending mail", message)
            self.assertIn("uploading videos to YouTube", message)
            self.assertNotIn("https://", message)
            for name in ("gemini_token.json", "google_token.json"):
                self.assertEqual(
                    self.refresh_of(gst, name), "new-refresh-token",
                    name)

    def test_youtube_shared_path_rolls_back_on_save_failure(self):
        import core.google_services_token as gst
        import core.google_signin as gsi

        yt = "https://www.googleapis.com/auth/youtube.force-ssl"
        real_save = gst._save_credentials
        calls = {"n": 0}

        def flaky(creds, name):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("disk full")
            return real_save(creds, name)

        with _TempDataDir():
            self.seed_old(gst)
            widened = gst._KNOWN_SCOPES | {yt}
            with mock.patch.object(gst, "_KNOWN_SCOPES", widened), \
                    mock.patch.object(
                        gst, "_run_flow",
                        lambda cfg, scopes: _FakeCreds(
                            granted=list(scopes))), \
                    mock.patch.object(
                        gsi, "client_config",
                        lambda: {"installed": {}}), \
                    mock.patch.object(gst, "_save_credentials",
                                      flaky):
                message = gsi.connect_youtube_studio()
            self.assertIn("no sign-in was kept", message)
            for name in ("gemini_token.json", "google_token.json"):
                self.assertEqual(
                    self.refresh_of(gst, name), "old-refresh-token",
                    name)


class PartialGrantTests(unittest.TestCase):
    def test_every_scope_has_a_plain_words_name(self):
        import core.google_services_token as gst
        import core.google_signin as gsi

        every = (list(gsi.VYUK_SCOPES) + list(gst.BYOK_SCOPES) + [
            "https://www.googleapis.com/auth/youtube.upload",
            "https://www.googleapis.com/auth/youtube.force-ssl",
        ])
        for scope in every:
            self.assertIn(scope, gsi._SCOPE_CAPABILITIES, scope)
            name = gsi._SCOPE_CAPABILITIES[scope]
            self.assertNotIn("http", name)
            name.encode("ascii")

    def test_partial_grant_names_mail_capabilities_not_urls(self):
        import core.google_signin as gsi

        missing = gsi._missing_capabilities(set())
        self.assertIn("reading your mail", missing)
        self.assertIn("saving mail drafts", missing)
        self.assertIn("sending mail", missing)
        for name in missing:
            self.assertNotIn("https://", name)
            name.encode("ascii")

    def test_unknown_scope_partial_name_is_plain(self):
        import core.google_signin as gsi

        missing = gsi._missing_capabilities(
            set(), ["https://www.googleapis.com/auth/drive"])
        self.assertEqual(
            missing, ["a Google permission VYUK asked for"])


if __name__ == "__main__":
    unittest.main()
