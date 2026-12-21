"""Wave 3c wiring fix — the Phase 18 voice proofs (W-15..W-21).

Every test drives the real funnel (tools.execute), the way a voice
command does: no handler is called directly, no injectable is
passed at the funnel boundary (the test_phase15_voice.py shape).
The only fakes are the seams the production code already owns
(the cost ledger, the key-test network call, the keyring, the
token store, the audit scan) — the voice path itself is real,
including the confirm gate: a gated tool with no approval runs
nothing.

W-17 has no tool, so its voice path is the session turn itself:
_routed_model_for_turn + _brain_turn with a canned completion,
asserting the routed model is used and the choice line is spoken.
"""

import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import core.confirm_gate as confirm_gate
from core import settings_voice as sv
from core.config import config
from core.funnel.tool_classification import classify_call
from core.funnel.tools_gate import _confirmation_args, _needs_confirmation
from core.funnel.tools_registry import tools
from core.voice import cloud_text_helpers as cth


def _call(name, args, approve=False):
    """One funnel call, the way a voice command makes it."""
    confirm_gate.clear_handler()
    if approve:
        confirm_gate.register_handler(lambda n, s: True)
    try:
        return tools.execute(name, dict(args))
    finally:
        confirm_gate.clear_handler()


def _result(payload):
    assert payload.get("status") == "success", payload
    return payload.get("result")


class _CapGuard:
    """Save/restore the cap fields + env vars a cap test moves,
    and keep _save_env off the real .env."""

    FIELDS = ("groq_monthly_cap_usd", "openai_monthly_cap_usd",
              "claude_monthly_cap_usd", "xai_monthly_cap_usd",
              "mistral_monthly_cap_usd", "deepseek_monthly_cap_usd")
    ENVS = ("GROQ_MONTHLY_CAP_USD", "OPENAI_MONTHLY_CAP_USD",
            "CLAUDE_MONTHLY_CAP_USD", "XAI_MONTHLY_CAP_USD",
            "MISTRAL_MONTHLY_CAP_USD", "DEEPSEEK_MONTHLY_CAP_USD")

    def __enter__(self):
        from core import app_settings as _as

        self._saved_fields = {f: getattr(config, f, None)
                              for f in self.FIELDS}
        self._saved_env = {k: os.environ.get(k) for k in self.ENVS}
        self._saved = _as._save_env
        self.written = []
        _as._save_env = lambda k, v: self.written.append((k, v))
        return self

    def __exit__(self, *exc):
        from core import app_settings as _as

        _as._save_env = self._saved
        for field, value in self._saved_fields.items():
            setattr(config, field, value)
        for key, value in self._saved_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        return False


class TestSetCapByVoice(unittest.TestCase):
    """W-15 — "Set my OpenAI cap to ten dollars" -> "Cap set to $10." """

    def test_direct_set_applies_and_reads_back(self):
        with _CapGuard() as guard:
            speech = str(_result(_call(
                "app_settings",
                {"action": "set", "setting": "openai cap",
                 "value": "ten dollars"}, approve=True)))
            self.assertIn("Cap set to $10", speech)
            self.assertIn("OpenAI", speech)
            self.assertEqual(config.openai_monthly_cap_usd, 10.0)
            self.assertIn(("OPENAI_MONTHLY_CAP_USD", "10.00"),
                          guard.written)
            readback = str(_result(_call(
                "app_settings",
                {"action": "get", "setting": "openai cap"})))
            self.assertIn("$10", readback)

    def test_digits_and_words_both_parse(self):
        from core import app_settings as _as

        self.assertEqual(_as.parse_dollars("$10"), 10.0)
        self.assertEqual(_as.parse_dollars("10 dollars"), 10.0)
        self.assertEqual(_as.parse_dollars("ten dollars"), 10.0)
        self.assertEqual(_as.parse_dollars("twenty-five dollars"),
                         25.0)
        self.assertEqual(_as.parse_dollars("10.50"), 10.50)
        self.assertIsNone(_as.parse_dollars("no cap"))
        self.assertIsNone(_as.parse_dollars("a lot"))

    def test_propose_then_confirm_is_the_voice_path(self):
        # The live-origin protocol: propose (nothing applied) ->
        # confirm (applied + announced + undo offered).
        with _CapGuard():
            sv.reset_for_tests()
            try:
                proposal, message = sv.propose_setting_change(
                    "openai cap", "ten dollars")
                self.assertIsNotNone(proposal)
                self.assertIn("$10", message)
                self.assertIsNone(config.openai_monthly_cap_usd)
                announced = sv.confirm_proposal(proposal["id"])
                self.assertIn("OpenAI monthly cap is now $10",
                              announced)
                self.assertEqual(config.openai_monthly_cap_usd, 10.0)
            finally:
                sv.reset_for_tests()

    def test_bad_amount_refuses_and_changes_nothing(self):
        with _CapGuard():
            speech = str(_result(_call(
                "app_settings",
                {"action": "set", "setting": "openai cap",
                 "value": "a lot"}, approve=True)))
            self.assertIn("isn't a dollar amount", speech)
            self.assertIsNone(config.openai_monthly_cap_usd)

    def test_remove_cap_says_the_provider_stops(self):
        with _CapGuard():
            config.openai_monthly_cap_usd = 10.0
            speech = str(_result(_call(
                "app_settings",
                {"action": "set", "setting": "openai cap",
                 "value": "no cap"}, approve=True)))
            self.assertIn("Cap removed for OpenAI", speech)
            self.assertIn("refuses its next call", speech)
            self.assertIsNone(config.openai_monthly_cap_usd)

    def test_unknown_provider_cap_is_unknown(self):
        speech = str(_result(_call(
            "app_settings",
            {"action": "set", "setting": "acme cap",
             "value": "$10"}, approve=True)))
        self.assertIn("don't have a chat-settable setting", speech)


class _FakeLedger:
    """Cost-ledger stand-in: spend + record, nothing on disk."""

    def __init__(self, spend=0.0):
        self.spend = spend
        self.recorded = []

    def spend_month_for_provider(self, provider):
        return self.spend

    def preflight(self, *args, **kwargs):
        return {"warning": None, "allowed": True,
                "requires_confirm": False}

    def record_from_usage(self, *args, **kwargs):
        self.recorded.append((args, kwargs))


class TestSpendMeterByVoice(unittest.TestCase):
    """W-16 — "How much have I spent?" -> spend + cap remaining."""

    def setUp(self):
        self._ledger = _FakeLedger(spend=4.25)
        self._patch_ledger = mock.patch.object(
            cth, "_cost_ledger", return_value=self._ledger)
        self._patch_ledger.start()
        self._saved_cap = config.openai_monthly_cap_usd
        config.openai_monthly_cap_usd = 10.0

    def tearDown(self):
        self._patch_ledger.stop()
        config.openai_monthly_cap_usd = self._saved_cap

    def test_meter_reads_spend_and_remaining(self):
        self.assertFalse(_needs_confirmation(
            "get_spend_meter", {"provider": "openai"}))
        speech = _result(_call("get_spend_meter",
                               {"provider": "openai"}))
        self.assertIn("OpenAI", speech)
        self.assertIn("$4.25 spent", speech)
        self.assertIn("$10 cap", speech)
        self.assertIn("$5.75 remaining", speech)

    def test_meter_without_a_cap_says_so(self):
        config.openai_monthly_cap_usd = None
        speech = _result(_call("get_spend_meter",
                               {"provider": "openai"}))
        self.assertIn("$4.25 spent", speech)
        self.assertIn("no cap is set", speech)

    def test_meter_with_unreadable_ledger_is_unknown_not_zero(self):
        self._patch_ledger.stop()
        with mock.patch.object(
                cth, "_cost_ledger",
                side_effect=RuntimeError("ledger gone")):
            speech = _result(_call("get_spend_meter",
                                   {"provider": "openai"}))
        self.assertIn("unknown, not zero", speech)
        self.assertNotIn("$0", speech)

    def test_meter_refuses_gemini_and_unknown(self):
        speech = _result(_call("get_spend_meter",
                               {"provider": "gemini"}))
        self.assertIn("no spend meter for it", speech)
        speech = _result(_call("get_spend_meter",
                               {"provider": "acme"}))
        self.assertIn("don't know a provider", speech)


class TestSmartRouting(unittest.TestCase):
    """W-17 — hard routes strong (and says so); easy routes cheap."""

    def test_simple_question_routes_fast(self):
        model, line = cth.routed_model_for_turn(
            "openai", "what's 2+2?")
        self.assertEqual(model, "gpt-6-luna")
        self.assertEqual(line, cth.FAST_MODEL_LINE)

    def test_multi_step_routes_strong(self):
        model, line = cth.routed_model_for_turn(
            "openai", "Plan the launch:\n1. Book the venue\n"
            "2. Invite the team\n3. Send the agenda")
        self.assertEqual(model, "gpt-6.1-terra")
        self.assertEqual(line, cth.STRONG_MODEL_LINE)

    def test_long_context_routes_strong(self):
        model, line = cth.routed_model_for_turn(
            "openai", "x" * 4000)
        self.assertEqual(model, "gpt-6.1-terra")
        self.assertEqual(line, cth.STRONG_MODEL_LINE)

    def test_failed_on_fast_escalates(self):
        model, line = cth.routed_model_for_turn(
            "openai", "what's 2+2?", failed_on_fast=True)
        self.assertEqual(model, "gpt-6.1-terra")
        self.assertEqual(line, cth.ESCALATED_MODEL_LINE)

    def test_chat_completion_honours_the_routed_model(self):
        from core.voice.cloud_text_client import GroqSession

        session = GroqSession(provider="openai")
        seen = {}

        def _fake_post(url, key, payload, **kwargs):
            seen["model"] = payload.get("model")
            return 200, {"choices": [{"message": {
                "content": "four"}}]}

        from core.voice import cloud_text_turn as _turn_mod

        with _CapGuard(), mock.patch.object(
                cth, "_cost_ledger",
                return_value=_FakeLedger(spend=0.0)), mock.patch.object(
                _turn_mod, "_post_json",
                side_effect=_fake_post), \
                mock.patch.object(_turn_mod, "_ledger_egress",
                                  return_value=""):
            config.openai_monthly_cap_usd = 100.0
            session._routed_model = "gpt-6-luna"
            session._chat_completion(
                [{"role": "user", "content": "what's 2+2?"}])
            self.assertEqual(seen["model"], "gpt-6-luna")
            session._routed_model = None
            session._chat_completion(
                [{"role": "user", "content": "what's 2+2?"}])
            self.assertEqual(seen["model"], "gpt-6.1-terra")

    def test_brain_turn_speaks_the_routing_choice(self):
        from core.voice import cloud_text_turn as _turn_mod
        from core.voice.cloud_text_client import GroqSession

        async def _run(text):
            session = GroqSession(provider="openai")
            session._system_prompt = "test"
            spoken = []

            async def _speak(text):
                spoken.append(text)

            session._speak = _speak

            def _fake_completion(messages):
                return 200, {"choices": [{"message": {
                    "content": "four"}}]}

            session._chat_completion = _fake_completion
            with mock.patch.object(
                    _turn_mod.memory_store, "log_message"), \
                    mock.patch.object(
                        _turn_mod, "note_session_turn"), \
                    mock.patch(
                        "core.voice.live_latency.finish_turn_timer"):
                await session._brain_turn(text)
            return spoken

        spoken = asyncio.run(_run("what's 2+2?"))
        self.assertEqual(len(spoken), 1)
        self.assertIn("four", spoken[0])
        self.assertIn("Used the fast model.", spoken[0])
        spoken = asyncio.run(_run(
            "Plan the launch:\n1. Book the venue\n"
            "2. Invite the team\n3. Send the agenda"))
        self.assertEqual(len(spoken), 1)
        self.assertIn("Used the strong model", spoken[0])


class TestKeyTestByVoice(unittest.TestCase):
    """W-18 — "Test my OpenAI key" -> "Key works" / "Key fails: ...". """

    def test_groq_key_that_works(self):
        self.assertFalse(_needs_confirmation(
            "test_provider_key", {"provider": "groq"}))
        with mock.patch.object(
                cth, "_groq_api_key", return_value="fake-groq-key"), \
                mock.patch.object(
                    cth, "validate_groq_key",
                    return_value=(True, "ok",
                                  "Groq key works — test model is "
                                  "available on this key.")):
            speech = _result(_call("test_provider_key",
                                   {"provider": "groq"}))
        self.assertIn("Groq key works", speech)
        self.assertNotIn("fake-groq-key", speech)

    def test_missing_key_fails_plainly(self):
        with mock.patch.object(cth, "_groq_api_key", return_value=""):
            speech = _result(_call("test_provider_key",
                                   {"provider": "groq"}))
        self.assertIn("Groq key fails", speech)
        self.assertIn("No API key to test", speech)

    def test_rejected_key_names_the_reason(self):
        with mock.patch.object(
                cth, "_groq_api_key", return_value="fake-groq-key"), \
                mock.patch.object(
                    cth, "validate_groq_key",
                    return_value=(False, "auth",
                                  "Groq rejected this key (401) — it "
                                  "looks invalid or revoked.")):
            speech = _result(_call("test_provider_key",
                                   {"provider": "groq"}))
        self.assertIn("Groq key fails", speech)
        self.assertIn("invalid or revoked", speech)

    def test_gemini_without_sign_in_fails_plainly(self):
        with mock.patch("core.gemini_oauth.is_signed_in",
                        return_value=False):
            speech = _result(_call("test_provider_key",
                                   {"provider": "gemini"}))
        self.assertIn("Gemini key fails", speech)
        self.assertIn("Not signed in with Google yet", speech)

    def test_unknown_provider_refuses(self):
        speech = _result(_call("test_provider_key",
                               {"provider": "acme"}))
        self.assertIn("don't know a provider", speech)


class _FakeKeyringBackend:
    """In-memory keyring backend (test_phase18_tokens shape)."""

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
            raise PasswordDeleteError(
                f"no secret for {service}/{username}") from None


class PasswordDeleteError(Exception):
    """Name-matched by KeyringStore: exactly this name reads as a
    missing entry."""


class _TempProjectRoot:
    """Points the .env writes at a temp dir for the test."""

    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name)

    def __enter__(self):
        from core import config_env as _ce

        self._orig = _ce._project_root
        _ce._project_root = lambda: self.path
        return self.path

    def __exit__(self, *exc):
        from core import config_env as _ce

        _ce._project_root = self._orig
        self.tmp.cleanup()


class TestKeyDeleteByVoice(unittest.TestCase):
    """W-19 — "Delete my OpenAI key" -> confirm -> "Deleted —
    verified gone." """

    KEY = "fake-openai-key-0123456789"

    def setUp(self):
        from core.desktop import keyring_store as _ks

        self._root = _TempProjectRoot()
        self._root.__enter__()
        self._ks = _ks
        self._fake = _FakeKeyringBackend()
        _ks.set_backend(self._fake)
        self._saved_field = config.openai_api_key
        self._saved_env = os.environ.get("OPENAI_API_KEY")
        self._scan = mock.patch(
            "core.audit.scan_logs_for_secrets",
            return_value={"hits": []})
        self._scan.start()
        self._plant()

    def _plant(self):
        from core.config_env import _write_env

        _write_env({"OPENAI_API_KEY": self.KEY})
        os.environ["OPENAI_API_KEY"] = self.KEY
        # Through the store API, not the raw backend: services are
        # namespaced under "VYUK-" in the OS store.
        self._ks.set_secret("byok", "openai", self.KEY)
        self._ks.set_secret("VYUK", "byok:openai", self.KEY)
        config.openai_api_key = self.KEY

    def _key_present(self):
        return bool(
            self._ks.get_secret("byok", "openai").get("ok", False)
            or self._ks.get_secret(
                "VYUK", "byok:openai").get("ok", False))

    def tearDown(self):
        self._scan.stop()
        self._ks.reset_backend()
        config.openai_api_key = self._saved_field
        if self._saved_env is None:
            os.environ.pop("OPENAI_API_KEY", None)
        else:
            os.environ["OPENAI_API_KEY"] = self._saved_env
        self._root.__exit__(None, None, None)

    def test_delete_is_confirm_gated(self):
        self.assertTrue(_needs_confirmation(
            "delete_api_key", {"provider": "openai"}))
        self.assertTrue(classify_call(
            "delete_api_key", {"provider": "openai"}
            ).needs_confirmation)
        from core.funnel.tool_classification import tool_tier_static
        self.assertEqual(
            tool_tier_static("delete_api_key")[0], "T3")

    def test_delete_without_approval_runs_nothing(self):
        payload = _call("delete_api_key", {"provider": "openai"})
        self.assertNotEqual(payload.get("status"), "success")
        self.assertTrue(self._key_present())
        self.assertEqual(os.environ.get("OPENAI_API_KEY"), self.KEY)

    def test_delete_with_approval_verifies_gone(self):
        speech = _result(_call("delete_api_key",
                               {"provider": "openai"}, approve=True))
        self.assertTrue(
            speech.startswith(
                "Deleted — no trace of the OpenAI key found in the "
                "keyring, settings, or logs."),
            speech)
        self.assertFalse(self._key_present())
        env_text = (self._root.path / ".env").read_text(
            encoding="utf-8")
        self.assertNotIn("OPENAI_API_KEY", env_text)
        self.assertNotIn(self.KEY, env_text)
        self.assertNotIn("OPENAI_API_KEY", os.environ)
        self.assertEqual(config.openai_api_key, "")

    def test_delete_unknown_provider_refuses_plainly(self):
        speech = _result(_call("delete_api_key",
                               {"provider": "acme"}, approve=True))
        self.assertIn("don't know a provider", speech)
        self.assertTrue(self._key_present())


class _DummyResp:
    def close(self):
        pass


def _fake_token_json():
    return json.dumps({
        "token": "fake-access-token",
        "refresh_token": "fake-refresh-token",
        "token_uri": "https://oauth2.googleapis.com/token",
        "client_id": "fake-client-id",
        "client_secret": "fake-secret",
        "scopes": [],
        "expiry": "2999-01-01T00:00:00Z",
    })


class TestDisconnectGoogleByVoice(unittest.TestCase):
    """W-20 — "Disconnect Google" -> confirm -> "Disconnected." """

    def setUp(self):
        import core.config as _cfg_mod
        import core.google_services_token as _gst
        from core import audit_chain as _ac
        from core.desktop import keyring_store as _ks

        self._cfg_mod = _cfg_mod
        self._tmp = tempfile.TemporaryDirectory()
        self._tmp_path = Path(self._tmp.name)
        self._orig_data_dir = _cfg_mod.DATA_DIR
        _cfg_mod.DATA_DIR = self._tmp_path
        # The real keyring backend (unusable in this cell), as in
        # test_phase18_tokens: _save_token_text then takes the
        # file fallback, so the tokens exist as files to disconnect.
        self._ks = _ks
        _ks.reset_backend()
        self._scan_dir = _ac.configure(data_dir=self._tmp_path)
        self._urlopen = mock.patch(
            "urllib.request.urlopen", return_value=_DummyResp())
        self._urlopen.start()
        for name in ("google_token.json", "gemini_token.json"):
            _gst._save_token_text(_fake_token_json(), name)

    def tearDown(self):
        from core import audit_chain as _ac

        self._urlopen.stop()
        _ac.reset_configuration()
        self._ks.reset_backend()
        self._cfg_mod.DATA_DIR = self._orig_data_dir
        self._tmp.cleanup()

    def test_disconnect_is_confirm_gated(self):
        self.assertTrue(_needs_confirmation("disconnect_google", {}))
        self.assertTrue(classify_call(
            "disconnect_google", {}).needs_confirmation)
        from core.funnel.tool_classification import tool_tier_static
        self.assertEqual(
            tool_tier_static("disconnect_google")[0], "T3")

    def test_disconnect_without_approval_runs_nothing(self):
        payload = _call("disconnect_google", {})
        self.assertNotEqual(payload.get("status"), "success")
        self.assertTrue((self._tmp_path / "google_token.json").exists())
        self.assertTrue((self._tmp_path / "gemini_token.json").exists())

    def test_disconnect_with_approval_wipes_both_tokens(self):
        speech = _result(_call("disconnect_google", {},
                               approve=True))
        self.assertIn("Disconnected.", speech)
        self.assertIn("no trace of the Gemini sign-in", speech)
        self.assertIn("no trace of the Google sign-in", speech)
        self.assertFalse(
            (self._tmp_path / "google_token.json").exists())
        self.assertFalse(
            (self._tmp_path / "gemini_token.json").exists())


class TestCompareProvidersByVoice(unittest.TestCase):
    """W-21 — "Compare the providers" -> the comparison, spoken
    (privacy rows, not marketing copy). Tool-only shape: no
    Settings screen renders the rows; the voice read is the gap's
    proof and the tool result carries every row in full."""

    def test_comparison_reads_the_privacy_rows(self):
        self.assertFalse(_needs_confirmation("compare_providers", {}))
        speech = _result(_call("compare_providers", {}))
        self.assertIn("On this PC (local brain)", speech)
        self.assertIn("nothing to a cloud brain — your voice "
                      "and words stay on this PC", speech)
        self.assertIn("Gemini (free, via VYUK's sign-in)", speech)
        self.assertIn("55 days for abuse monitoring", speech)
        self.assertIn("OpenAI", speech)
        self.assertIn("You pay OpenAI directly", speech)
        self.assertIn("Anthropic Claude", speech)
        self.assertIn("Mistral", speech)
        self.assertIn("DeepSeek", speech)
        self.assertIn("China — jurisdiction named plainly", speech)


if __name__ == "__main__":
    unittest.main()
