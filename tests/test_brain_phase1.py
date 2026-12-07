"""Brain track Phase 1 — centralization unit tests.

Every Gemini call goes through one function
(core/gemini_oauth.build_oauth_client / build_client_for_auth).
Fake clients only: the injected client factory returns a fake
genai client, and resolve_auth is patched to a fake sign-in —
no real Google endpoint, no network, no real credential, no
real key anywhere in this file.
"""

import unittest
from types import SimpleNamespace
from unittest import mock

from core import gemini_oauth as go
from core import prompt_tune as pt
from core import voice_agent as va
from core.voice import cloud_diag as cd
from core.voice import live_client_helpers as lch


class _FakeResponse:
    def __init__(self, text):
        self.text = text


class _FakeModels:
    def __init__(self, owner):
        self._owner = owner

    def generate_content(self, model=None, contents=None, **kwargs):
        return self._owner._answer(model=model, contents=contents,
                                   **kwargs)

    def get(self, model=None):
        if self._owner.get_error is not None:
            raise self._owner.get_error
        return self._owner.model_info


class _FakeClient:
    """A fake genai client recording every call."""

    def __init__(self, text="hello", model_info=None, get_error=None,
                 error=None):
        self.text = text
        self.model_info = model_info
        self.get_error = get_error
        self.error = error
        self.generate_calls = []
        self.models = _FakeModels(self)

    def _answer(self, model=None, contents=None, **kwargs):
        self.generate_calls.append(
            {"model": model, "contents": contents, "kwargs": kwargs})
        if self.error is not None:
            raise self.error
        return _FakeResponse(self.text)


def _factory_for(client):
    """An injectable client factory (auth_kind, auth_value) -> client,
    recording what auth it was built for."""
    calls = []

    def factory(kind, value):
        calls.append((kind, value))
        return client

    factory.calls = calls
    return factory


def _signed_in():
    """Patch resolve_auth to a fake signed-in session (context manager)."""
    return mock.patch("core.gemini_oauth.resolve_auth",
                      return_value=("oauth", object()))


class BuildOauthClientTests(unittest.TestCase):
    def test_not_signed_in_refuses_without_a_call(self):
        factory = _factory_for(_FakeClient())
        with mock.patch("core.gemini_oauth.resolve_auth",
                        return_value=(None, None)):
            client, refusal = go.build_oauth_client(factory)
        self.assertIsNone(client)
        self.assertIn("not signed in with Google", refusal)
        self.assertEqual(factory.calls, [])

    def test_expired_signin_refuses_as_expired_not_as_no_key(self):
        factory = _factory_for(_FakeClient())
        with mock.patch("core.gemini_oauth.resolve_auth",
                        return_value=("oauth_expired", None)):
            client, refusal = go.build_oauth_client(factory)
        self.assertIsNone(client)
        self.assertIn("expired or was revoked", refusal)
        self.assertNotIn("no Gemini key", refusal)
        self.assertEqual(factory.calls, [])

    def test_oauth_builds_through_the_factory_with_oauth_auth(self):
        fake = _FakeClient()
        factory = _factory_for(fake)
        creds = object()
        with mock.patch("core.gemini_oauth.resolve_auth",
                        return_value=("oauth", creds)):
            client, refusal = go.build_oauth_client(factory)
        self.assertIs(client, fake)
        self.assertIsNone(refusal)
        self.assertEqual(factory.calls, [("oauth", creds)])

    def test_factory_failure_is_a_refusal_not_a_crash(self):
        def broken(kind, value):
            raise RuntimeError("no token")

        with _signed_in():
            client, refusal = go.build_oauth_client(broken)
        self.assertIsNone(client)
        self.assertTrue(refusal.startswith("refused:"), refusal)

    def test_key_dispatch_still_exists_for_future_byok(self):
        # Phase 1 must NOT foreclose Stage-3 BYOK: ("key", …)
        # still plugs into the same dispatcher.
        fake = _FakeClient()
        with mock.patch("core.gemini_oauth.build_key_client",
                        return_value=fake) as key_client:
            client = go.build_client_for_auth("key", "fake-key")
        self.assertIs(client, fake)
        key_client.assert_called_once_with("fake-key")
        with self.assertRaises(ValueError):
            go.build_client_for_auth("bogus", None)


class TranscribeAudioTests(unittest.TestCase):
    def test_success_uses_the_central_client_and_model(self):
        fake = _FakeClient(text="hello caller")
        with _signed_in():
            text, err = va.transcribe_audio(
                [0] * 800, _client_factory=_factory_for(fake))
        self.assertEqual(text, "hello caller")
        self.assertEqual(err, "")
        self.assertEqual(len(fake.generate_calls), 1)
        call = fake.generate_calls[0]
        self.assertEqual(call["model"], "gemini-2.0-flash")
        # The audio rides as inline WAV data in the contents
        # (prompt + audio/wav part) — never as a key in a URL.
        # (In this cell google-genai is not installed, so the
        # dict fallback shape is exercised; on a real install
        # the typed Part shape carries the same audio/wav part.)
        self.assertIn("audio/wav", str(call["contents"]))

    def test_not_signed_in_refuses_before_any_call(self):
        fake = _FakeClient()
        factory = _factory_for(fake)
        with mock.patch("core.gemini_oauth.resolve_auth",
                        return_value=(None, None)):
            text, reason = va.transcribe_audio(
                [0] * 800, _client_factory=factory)
        self.assertIsNone(text)
        self.assertIn("not signed in with Google", reason)
        self.assertIn("DTMF does not", reason)
        self.assertEqual(len(fake.generate_calls), 0)
        self.assertEqual(factory.calls, [])

    def test_expired_signin_refuses_as_expired(self):
        fake = _FakeClient()
        with mock.patch("core.gemini_oauth.resolve_auth",
                        return_value=("oauth_expired", None)):
            text, reason = va.transcribe_audio(
                [0] * 800, _client_factory=_factory_for(fake))
        self.assertIsNone(text)
        self.assertIn("expired or was revoked", reason)
        self.assertEqual(len(fake.generate_calls), 0)

    def test_no_audio_refuses_without_spending_a_call(self):
        fake = _FakeClient()
        with _signed_in():
            text, reason = va.transcribe_audio(
                [], _client_factory=_factory_for(fake))
        self.assertIsNone(text)
        self.assertIn("no audio captured", reason)
        self.assertEqual(len(fake.generate_calls), 0)

    def test_client_error_with_code_is_an_http_refusal(self):
        err = ValueError("quota hit")
        err.code = 429
        fake = _FakeClient(error=err)
        with _signed_in():
            text, reason = va.transcribe_audio(
                [0] * 800, _client_factory=_factory_for(fake))
        self.assertIsNone(text)
        self.assertIn("HTTP 429", reason)

    def test_signed_in_helper_tracks_resolve_auth(self):
        with _signed_in():
            self.assertTrue(va._signed_in())
        with mock.patch("core.gemini_oauth.resolve_auth",
                        return_value=(None, None)):
            self.assertFalse(va._signed_in())


class LmCallTests(unittest.TestCase):
    def test_success_returns_text(self):
        fake = _FakeClient(text="Paris")
        with _signed_in():
            text, err = pt._lm_call("capital of France?", "gemini-test",
                                    _client_factory=_factory_for(fake))
        self.assertEqual(text, "Paris")
        self.assertIsNone(err)
        self.assertEqual(len(fake.generate_calls), 1)
        self.assertEqual(fake.generate_calls[0]["model"], "gemini-test")
        self.assertEqual(fake.generate_calls[0]["contents"],
                         "capital of France?")

    def test_not_signed_in_refuses_before_any_call(self):
        fake = _FakeClient()
        factory = _factory_for(fake)
        with mock.patch("core.gemini_oauth.resolve_auth",
                        return_value=(None, None)):
            text, err = pt._lm_call("hi", "gemini-test",
                                    _client_factory=factory)
        self.assertIsNone(text)
        self.assertIn("not signed in with Google", err)
        self.assertEqual(len(fake.generate_calls), 0)

    def test_expired_signin_refuses_as_expired(self):
        fake = _FakeClient()
        with mock.patch("core.gemini_oauth.resolve_auth",
                        return_value=("oauth_expired", None)):
            text, err = pt._lm_call("hi", "gemini-test",
                                    _client_factory=_factory_for(fake))
        self.assertIsNone(text)
        self.assertIn("expired or was revoked", err)
        self.assertEqual(len(fake.generate_calls), 0)

    def test_client_error_is_scored_as_a_failure_not_a_crash(self):
        fake = _FakeClient(error=ValueError("boom"))
        with _signed_in():
            text, err = pt._lm_call("hi", "gemini-test",
                                    _client_factory=_factory_for(fake))
        self.assertIsNone(text)
        self.assertIn("the LM call failed", err)
        self.assertIn("Nothing was scored", err)

    def test_oversized_answer_refused(self):
        fake = _FakeClient(text="x" * (1024 * 1024 + 1))
        with _signed_in():
            text, err = pt._lm_call("hi", "gemini-test",
                                    _client_factory=_factory_for(fake))
        self.assertIsNone(text)
        self.assertIn("1 MB cap", err)

    def test_sign_in_refusal_names_the_state(self):
        with mock.patch("core.gemini_oauth.resolve_auth",
                        return_value=("oauth_expired", None)):
            self.assertIn("expired", pt._sign_in_refusal())
        with mock.patch("core.gemini_oauth.resolve_auth",
                        return_value=(None, None)):
            self.assertIn("not signed in", pt._sign_in_refusal())
        with _signed_in():
            self.assertTrue(pt._signed_in())


class KeyDoorRoutingTests(unittest.TestCase):
    """The Settings "test key" door keeps working — but its client
    now comes from the central dispatcher, not a direct
    genai.Client( in the caller."""

    def test_validate_api_key_routes_through_build_key_client(self):
        fake = _FakeClient(model_info=SimpleNamespace(
            supported_actions=["generateContent"]))
        # google-genai is not installed in this cell, so the
        # module's presence flag must be faked too — the routing
        # under test is the build_key_client call, not the import.
        with mock.patch.object(lch, "genai", object()), \
                mock.patch("core.gemini_oauth.build_key_client",
                           return_value=fake) as build_key:
            ok, kind, msg = lch.validate_api_key("fake-key", "gemini-test")
        self.assertTrue(ok)
        self.assertEqual(kind, "ok")
        build_key.assert_called_once_with("fake-key")

    def test_validate_api_key_failure_still_classified(self):
        err = ValueError("API key not valid. Please pass a valid API key.")
        err.code = 401  # the classifier keys on the status code
        fake = _FakeClient(get_error=err)
        with mock.patch.object(lch, "genai", object()), \
                mock.patch("core.gemini_oauth.build_key_client",
                           return_value=fake):
            ok, kind, msg = lch.validate_api_key("fake-key", "gemini-test")
        self.assertFalse(ok)
        self.assertEqual(kind, "auth")

    def test_diagnose_cloud_routes_through_build_key_client(self):
        model = SimpleNamespace(
            supported_actions=["generateContent", "bidiGenerateContent"],
            name="models/gemini-3.8-live")
        fake = _FakeClient(model_info=model)
        with mock.patch("core.gemini_oauth.build_key_client",
                        return_value=fake) as build_key:
            report = cd.diagnose_cloud("fake-key", "gemini-3.8-live")
        build_key.assert_called_once_with("fake-key")
        self.assertEqual(report["rest"]["status"], "pass")
        self.assertEqual(report["live"]["status"], "pass")


if __name__ == "__main__":
    unittest.main()
