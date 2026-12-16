"""Wave 2 Track A — Phase 11 BYOK tests.

Headless tests for the provider abstraction. The live-provider
proofs (real keys, real turns, voice switching) are field-check
items on the owner's Windows PC — see the build record
(~/workspace/VYUK-code-gaps/wave2-track-a-build-record.md).
"""

import json
import os
import sys
import types
import unittest
import unittest.mock
from pathlib import Path

from core.provider_identity import (
    Engine,
    TEXT_PROVIDER_TABLE,
    TEXT_PROVIDERS,
    is_text_provider,
    resolve_provider,
    text_provider_row,
)

TREE = Path(__file__).resolve().parent.parent


def _ensure_voice_assistant_shim():
    """Minimal voice_assistant package shim (the first lines of
    test_chat_ui.WindowBase._install_shim). The GUI resolves core
    through the voice_assistant.* path, so the hermetic patch
    target in the tests below only exists once the shim is
    installed. The WindowBase suites install the full shim
    earlier in a full-file run; this makes the plain-TestCase
    classes below independent of run order instead of silently
    depending on an earlier suite — or hitting the real network
    when run alone."""
    if "voice_assistant" in sys.modules:
        return
    pkg = types.ModuleType("voice_assistant")
    pkg.__path__ = [str(TREE)]
    sys.modules["voice_assistant"] = pkg
    core_pkg = types.ModuleType("voice_assistant.core")
    core_pkg.__path__ = [str(TREE / "core")]
    sys.modules["voice_assistant.core"] = core_pkg


class TestProviderTable(unittest.TestCase):
    def test_text_provider_set_is_exactly_the_plan_set(self):
        self.assertEqual(set(TEXT_PROVIDER_TABLE),
                         {"groq", "openai", "claude", "xai",
                          "mistral", "deepseek"})
        self.assertEqual(tuple(sorted(p.value for p in TEXT_PROVIDERS)),
                         tuple(sorted(TEXT_PROVIDER_TABLE)))

    def test_every_row_has_the_fields_the_session_and_ui_need(self):
        required = {
            "display", "shape", "chat_url", "models_url",
            "key_env", "key_field", "model_env", "model_field",
            "default_model", "fast_model", "vision_model",
            "rate_in_per_m", "rate_out_per_m", "console_url",
            "key_url", "needs_cap", "cost_line", "data_note",
            "retention", "extra_payload",
        }
        for pid, row in TEXT_PROVIDER_TABLE.items():
            self.assertTrue(required <= set(row), pid)
            self.assertTrue(row["chat_url"].startswith("https://"), pid)
            self.assertTrue(row["models_url"].startswith("https://"), pid)
            self.assertTrue(row["default_model"], pid)
            self.assertTrue(row["fast_model"], pid)
            self.assertGreater(row["rate_in_per_m"], 0, pid)
            self.assertGreater(row["rate_out_per_m"], 0, pid)

    def test_openai_shaped_rows_differ_only_in_url_key_model_rates(self):
        shapes = {pid: row["shape"] for pid, row in
                  TEXT_PROVIDER_TABLE.items()}
        self.assertEqual(
            shapes,
            {"groq": "openai", "openai": "openai", "claude": "messages",
             "xai": "openai", "mistral": "openai", "deepseek": "openai"})
        # Claude is the ONLY non-OpenAI shape in v1.
        self.assertEqual([p for p, s in shapes.items() if s != "openai"],
                         ["claude"])

    def test_gemini_is_not_a_text_provider_row(self):
        self.assertIsNone(text_provider_row("gemini"))
        self.assertIsNone(text_provider_row("local"))
        self.assertIsNone(text_provider_row("bogus"))
        self.assertFalse(is_text_provider("gemini"))
        self.assertTrue(is_text_provider("openai"))

    def test_openai_row_carries_the_q03_reasoning_effort_none(self):
        # Q-03 (verified 2026-12-05): GPT-6.1-family tool calling
        # needs the Responses API, or Chat Completions with
        # reasoning_effort none. The row carries it so the session
        # sends it on every OpenAI Chat Completions call.
        self.assertEqual(
            TEXT_PROVIDER_TABLE["openai"]["extra_payload"],
            {"reasoning_effort": "none"})

    def test_cap_required_only_for_providers_that_can_bill(self):
        # R-18-4 builder decision D-A3: Groq's free tier is a rate
        # limit, not a budget — no bill is possible, so no cap is
        # required before first use. Every billing provider needs one.
        self.assertFalse(TEXT_PROVIDER_TABLE["groq"]["needs_cap"])
        for pid in ("openai", "claude", "xai", "mistral", "deepseek"):
            self.assertTrue(TEXT_PROVIDER_TABLE[pid]["needs_cap"], pid)

    def test_price_table_json_agrees_with_the_registry_rates(self):
        data = json.loads(
            (TREE / "core" / "byok_price_table.json").read_text(
                encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        self.assertTrue(data["checked_date"])
        for pid, row in TEXT_PROVIDER_TABLE.items():
            entry = data["providers"][pid]
            self.assertEqual(entry["default_model"],
                             row["default_model"], pid)
            # The JSON's base rates are the same numbers the
            # session records with — except DeepSeek, whose JSON
            # base is the PEAK rate (overstate, never understate)
            # and whose table row carries the same peak rate.
            self.assertAlmostEqual(entry["rate_in_per_m"],
                                   row["rate_in_per_m"], places=6, msg=pid)
            self.assertAlmostEqual(entry["rate_out_per_m"],
                                   row["rate_out_per_m"], places=6, msg=pid)


class TestResolveProvider(unittest.TestCase):
    def test_each_byok_provider_resolves_directly(self):
        for pid in ("openai", "claude", "xai", "mistral", "deepseek"):
            out = resolve_provider("cloud", pid)
            self.assertIs(out["provider"], Engine(pid), pid)
            self.assertFalse(out["normalized"], pid)
            self.assertTrue(out["requested_cloud"], pid)

    def test_existing_providers_unchanged(self):
        self.assertIs(resolve_provider("cloud", "groq")["provider"],
                      Engine.GROQ)
        self.assertIs(resolve_provider("cloud", "gemini")["provider"],
                      Engine.GEMINI)
        self.assertIs(resolve_provider("local", "openai")["provider"],
                      Engine.LOCAL)

    def test_unknown_value_still_normalizes_to_gemini_visibly(self):
        out = resolve_provider("cloud", "typo-provider")
        self.assertIs(out["provider"], Engine.GEMINI)
        self.assertTrue(out["normalized"])
        self.assertEqual(out["raw_cloud_provider"], "typo-provider")


class TestPreflightA03(unittest.TestCase):
    """Phase 11 §1e finding A-03: the GEMINI pre-flight checked only
    config.api_key, never the OAuth sign-in. An OAuth-only sign-in
    must pass pre-flight."""

    def test_gemini_serves_on_oauth_alone(self):
        from core.brain import engine_health as eh

        self.assertTrue(eh.can_serve(
            "gemini", gemini_key_present=False,
            gemini_oauth_signed_in=True)["ok"])

    def test_gemini_key_alone_does_not_serve(self):
        from core.brain import engine_health as eh

        out = eh.can_serve(
            "gemini", gemini_key_present=True,
            gemini_oauth_signed_in=False)
        self.assertFalse(out["ok"])
        self.assertIn("Google sign-in", out["reason"])

    def test_gemini_refuses_with_neither(self):
        from core.brain import engine_health as eh

        out = eh.can_serve("gemini", gemini_key_present=False,
                           gemini_oauth_signed_in=False)
        self.assertFalse(out["ok"])
        self.assertIn("not signed in", out["reason"])

    def test_each_text_provider_checks_its_own_key(self):
        from core.brain import engine_health as eh

        for pid in ("groq", "openai", "claude", "xai", "mistral",
                    "deepseek"):
            present = {p: False for p in
                       ("groq", "openai", "claude", "xai", "mistral",
                        "deepseek")}
            present[pid] = True
            self.assertTrue(
                eh.can_serve(pid, provider_keys=present)["ok"], pid)
            absent = {p: False for p in present}
            out = eh.can_serve(pid, provider_keys=absent)
            self.assertFalse(out["ok"], pid)
            self.assertIn("no API key", out["reason"], pid)

    def test_openai_does_not_serve_on_a_groq_key(self):
        # The old fallthrough checked every non-Gemini engine against
        # the Groq key. A Groq key must never make OpenAI servable.
        from core.brain import engine_health as eh

        out = eh.can_serve("openai", groq_key_present=True,
                           provider_keys={"openai": False})
        self.assertFalse(out["ok"])


class _FakeKeyringBackend:
    """In-memory stand-in for the OS vault (test seam)."""

    def __init__(self):
        self.store = {}

    def set_password(self, service, username, secret):
        self.store[(service, username)] = secret

    def get_password(self, service, username):
        return self.store.get((service, username))

    def delete_password(self, service, username):
        if (service, username) not in self.store:
            # The real keyring backend raises PasswordDeleteError
            # for a missing entry (keyring_store maps it to "no
            # secret is stored"); the fake mirrors that exactly.
            raise PasswordDeleteError(
                f"no secret is stored for {service!r} / {username!r}")
        del self.store[(service, username)]

    def list_usernames(self, service):
        return [u for (s, u) in self.store if s == service]


class PasswordDeleteError(Exception):
    """Stand-in for keyring.errors.PasswordDeleteError (the real
    backend's missing-entry signal)."""


class TestResolveProviderKey(unittest.TestCase):
    """The single key-resolution source (config.resolve_provider_key):
    keyring first, envelope fallback, never anything else."""

    def setUp(self):
        from core.desktop import keyring_store as ks

        self._ks = ks
        self._fake = _FakeKeyringBackend()
        ks.set_backend(self._fake)

    def tearDown(self):
        self._ks.reset_backend()

    def test_keyring_first(self):
        from core.config import resolve_provider_key

        self._fake.set_password("VYUK-byok", "openai", "sk-test-openai")
        key, source = resolve_provider_key("openai", _environ={})
        self.assertEqual(key, "sk-test-openai")
        self.assertEqual(source, "keyring")

    def test_envelope_fallback_when_vault_empty(self):
        from core.config import resolve_provider_key

        key, source = resolve_provider_key(
            "openai", _environ={"OPENAI_API_KEY": "sk-test-env"})
        self.assertEqual(key, "sk-test-env")
        self.assertEqual(source, "envelope")

    def test_missing_when_neither_backend_has_it(self):
        from core.config import resolve_provider_key

        key, source = resolve_provider_key("openai", _environ={})
        self.assertEqual(key, "")
        self.assertEqual(source, "missing")

    def test_whitespace_only_counts_as_missing(self):
        from core.config import resolve_provider_key

        key, source = resolve_provider_key(
            "openai", _environ={"OPENAI_API_KEY": "   "})
        self.assertEqual(source, "missing")

    def test_gemini_has_no_byok_key(self):
        from core.config import resolve_provider_key

        self.assertEqual(
            resolve_provider_key("gemini", _environ={}),
            ("", "missing"))


class TestSessionTransport(unittest.TestCase):
    """11-3: one session, parameterized — the same turn over a
    fake transport, per provider, asserting host + key + shape.
    The key resolver is faked at core.config (the helpers import
    it lazily per call, so the patch is honoured); the transport
    is faked at the turn mixin's _post_json seam."""

    _PROVIDERS = ("groq", "openai", "claude", "xai", "mistral",
                  "deepseek")

    def setUp(self):
        import core.config as _config
        import core.voice.cloud_text_turn as _turn

        self._turn = _turn
        self.calls = []

        def _fake_resolve(provider, _environ=None):
            return (f"sk-test-{provider}", "envelope")

        self._resolve_patcher = unittest.mock.patch.object(
            _config, "resolve_provider_key", _fake_resolve)
        self._resolve_patcher.start()

        def _fake_post(url, key, payload, timeout=None, headers=None):
            self.calls.append({"url": url, "key": key,
                               "payload": payload, "headers": headers})
            return 200, {"choices": [
                {"message": {"content": "ok"}}]}

        self._orig_post = _turn._post_json
        _turn._post_json = _fake_post
        self._orig_decls = _turn.groq_offered_declarations
        _turn.groq_offered_declarations = lambda: []
        self._orig_preflight = _turn._cost_preflight_or_raise
        _turn._cost_preflight_or_raise = lambda *a, **k: None
        self._orig_record = _turn._cost_record
        _turn._cost_record = lambda *a, **k: None

    def tearDown(self):
        self._resolve_patcher.stop()
        self._turn._post_json = self._orig_post
        self._turn.groq_offered_declarations = self._orig_decls
        self._turn._cost_preflight_or_raise = self._orig_preflight
        self._turn._cost_record = self._orig_record

    def test_each_provider_hits_its_own_host_with_its_own_key(self):
        from core.voice.cloud_text_client import GroqSession

        for pid in self._PROVIDERS:
            self.calls.clear()
            session = GroqSession(provider=pid)
            status, parsed = session._chat_completion(
                [{"role": "user", "content": "hi"}])
            self.assertEqual(status, 200, pid)
            self.assertEqual(len(self.calls), 1, pid)
            call = self.calls[0]
            row = TEXT_PROVIDER_TABLE[pid]
            self.assertEqual(call["url"], row["chat_url"], pid)
            self.assertEqual(call["key"], f"sk-test-{pid}", pid)
            self.assertEqual(call["payload"]["model"],
                             row["default_model"], pid)
            if pid == "claude":
                headers = call["headers"] or {}
                self.assertEqual(headers.get("x-api-key"),
                                 "sk-test-claude")
                self.assertEqual(headers.get("anthropic-version"),
                                 "2023-06-01")
                self.assertNotIn("Authorization", headers)
                # Messages shape: no OpenAI "messages" text list.
                self.assertIn("max_tokens", call["payload"])
            else:
                self.assertIsNone(call["headers"], pid)
                self.assertEqual(
                    call["payload"]["messages"][0]["content"], "hi", pid)
            if pid == "openai":
                # Q-03: every OpenAI call carries reasoning none.
                self.assertEqual(
                    call["payload"].get("reasoning_effort"), "none")

    def test_session_engine_matches_the_provider(self):
        from core.voice.cloud_text_client import GroqSession

        self.assertIs(GroqSession().engine, Engine.GROQ)
        for pid in ("openai", "claude", "xai", "mistral", "deepseek"):
            self.assertIs(GroqSession(provider=pid).engine,
                          Engine(pid), pid)
            self.assertEqual(GroqSession(provider=pid)._provider_id(),
                             pid, pid)

    def test_unknown_provider_name_normalizes_to_groq(self):
        from core.voice.cloud_text_client import GroqSession

        session = GroqSession(provider="typo-provider")
        self.assertEqual(session._provider_id(), "groq")


class TestClaudeTranslator(unittest.TestCase):
    """11-3: the Claude translator is pure — round-trip it
    without any transport."""

    def test_tool_call_round_trip(self):
        from core.voice.cloud_text_helpers import (
            anthropic_to_openai,
            openai_to_anthropic,
        )

        tools = [{
            "type": "function",
            "function": {
                "name": "get_weather",
                "description": "weather",
                "parameters": {
                    "type": "object",
                    "properties": {"city": {"type": "string"}},
                    "required": ["city"]}}}]
        system, msgs, ctools = openai_to_anthropic(
            [{"role": "system", "content": "You are VYUK."},
             {"role": "user", "content": "weather?"}], tools)
        self.assertEqual(system, "You are VYUK.")
        self.assertEqual(msgs[0]["content"][0]["text"], "weather?")
        self.assertEqual(ctools[0]["name"], "get_weather")
        self.assertEqual(ctools[0]["input_schema"]["properties"],
                         {"city": {"type": "string"}})

        resp = {"content": [
            {"type": "text", "text": "Checking."},
            {"type": "tool_use", "id": "toolu_1",
             "name": "get_weather", "input": {"city": "Pune"}}],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 10, "output_tokens": 5}}
        out = anthropic_to_openai(resp)
        msg = out["choices"][0]["message"]
        self.assertEqual(msg["content"], "Checking.")
        call = msg["tool_calls"][0]
        self.assertEqual(call["function"]["name"], "get_weather")
        self.assertEqual(json.loads(call["function"]["arguments"]),
                         {"city": "Pune"})
        self.assertEqual(out["usage"]["prompt_tokens"], 10)
        self.assertIsNone(anthropic_to_openai({"nonsense": True}))
        self.assertIsNone(anthropic_to_openai("not a dict"))

    def test_untranslatable_tool_raises_loudly(self):
        from core.voice.cloud_text_helpers import anthropic_tools

        bad = [{
            "type": "function",
            "function": {
                "name": "weird",
                "description": "d",
                "parameters": {
                    "type": "object",
                    "properties": {"x": {"type": "function"}}}}}]
        with self.assertRaises(ValueError):
            anthropic_tools(bad)


class TestKeyResolutionAgreement(unittest.TestCase):
    """11-3: pre-flight and session read the key through the SAME
    resolver (config.resolve_provider_key) — they can never
    disagree about whether a provider is keyed."""

    def setUp(self):
        import core.config as _config

        from core.desktop import keyring_store as ks

        self._ks = ks
        self._fake = _FakeKeyringBackend()
        ks.set_backend(self._fake)
        self._fake.set_password("VYUK-byok", "openai", "sk-test-openai")
        self._env = unittest.mock.patch.dict(
            os.environ,
            {"XAI_API_KEY": "sk-test-xai-env"}, clear=False)
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._ks.reset_backend()

    def test_session_and_preflight_agree(self):
        from core.brain import engine_health as eh
        from core.voice.cloud_text_client import GroqSession

        self.assertEqual(
            GroqSession(provider="openai")._provider_key(),
            "sk-test-openai")
        self.assertEqual(
            GroqSession(provider="xai")._provider_key(),
            "sk-test-xai-env")
        self.assertTrue(eh.can_serve_configured("openai")["ok"])
        self.assertTrue(eh.can_serve_configured("xai")["ok"])
        self.assertFalse(eh.can_serve_configured("mistral")["ok"])
        # Remove the key: both sides flip together.
        self._fake.delete_password("VYUK-byok", "openai")
        self.assertEqual(
            GroqSession(provider="openai")._provider_key(), "")
        self.assertFalse(eh.can_serve_configured("openai")["ok"])


class TestCapRequired(unittest.TestCase):
    """11-3 (R-18-4): a billing provider with no monthly cap set
    refuses BEFORE any provider request is made."""

    _CAP_VARS = ("OPENAI_MONTHLY_CAP_USD", "CLAUDE_MONTHLY_CAP_USD",
                 "XAI_MONTHLY_CAP_USD", "MISTRAL_MONTHLY_CAP_USD",
                 "DEEPSEEK_MONTHLY_CAP_USD")

    def setUp(self):
        import core.config as _config
        import core.voice.cloud_text_turn as _turn

        self._turn = _turn
        self.calls = []
        self._saved_caps = {}
        for var in self._CAP_VARS:
            self._saved_caps[var] = os.environ.pop(var, None)

        def _fake_resolve(provider, _environ=None):
            return (f"sk-test-{provider}", "envelope")

        self._resolve_patcher = unittest.mock.patch.object(
            _config, "resolve_provider_key", _fake_resolve)
        self._resolve_patcher.start()

        def _fake_post(url, key, payload, timeout=None, headers=None):
            self.calls.append({"url": url, "key": key,
                               "payload": payload, "headers": headers})
            return 200, {"choices": [
                {"message": {"content": "ok"}}]}

        self._orig_post = _turn._post_json
        _turn._post_json = _fake_post
        self._orig_decls = _turn.groq_offered_declarations
        _turn.groq_offered_declarations = lambda: []
        self._orig_record = _turn._cost_record
        _turn._cost_record = lambda *a, **k: None

    def tearDown(self):
        self._resolve_patcher.stop()
        self._turn._post_json = self._orig_post
        self._turn.groq_offered_declarations = self._orig_decls
        self._turn._cost_record = self._orig_record
        for var, value in self._saved_caps.items():
            if value is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = value

    def test_billing_provider_without_cap_refuses_with_zero_requests(self):
        from core.voice.cloud_text_client import GroqSession
        from core.voice.cloud_text_helpers import _GroqTurnError

        for pid in ("openai", "claude", "xai", "mistral", "deepseek"):
            self.calls.clear()
            with self.assertRaises(_GroqTurnError, msg=pid) as ctx:
                GroqSession(provider=pid)._chat_completion(
                    [{"role": "user", "content": "hi"}])
            self.assertIn("monthly spending cap", str(ctx.exception), pid)
            self.assertIn("Settings", str(ctx.exception), pid)
            self.assertEqual(self.calls, [], pid)

    def test_cap_set_lets_the_call_proceed(self):
        from core.voice.cloud_text_client import GroqSession

        os.environ["OPENAI_MONTHLY_CAP_USD"] = "5"
        status, _parsed = GroqSession(provider="openai")._chat_completion(
            [{"role": "user", "content": "hi"}])
        self.assertEqual(status, 200)
        self.assertEqual(len(self.calls), 1)

    def test_groq_needs_no_cap(self):
        from core.voice.cloud_text_client import GroqSession

        status, _parsed = GroqSession(provider="groq")._chat_completion(
            [{"role": "user", "content": "hi"}])
        self.assertEqual(status, 200)
        self.assertEqual(len(self.calls), 1)


class TestVisionCompletion(unittest.TestCase):
    """11-3: the vision turn is provider-parameterized too —
    Groq keeps its OpenAI-shaped frame, Claude's goes through
    the Messages translator and comes back translated."""

    def setUp(self):
        import core.config as _config
        import core.voice.cloud_text_goal as _goal

        self._goal = _goal
        self.calls = []

        def _fake_resolve(provider, _environ=None):
            return (f"sk-test-{provider}", "envelope")

        self._resolve_patcher = unittest.mock.patch.object(
            _config, "resolve_provider_key", _fake_resolve)
        self._resolve_patcher.start()
        self._orig_post = _goal._post_json
        self._orig_preflight = _goal._cost_preflight_or_raise
        _goal._cost_preflight_or_raise = lambda *a, **k: None
        self._orig_record = _goal._cost_record
        _goal._cost_record = lambda *a, **k: None

    def tearDown(self):
        self._resolve_patcher.stop()
        self._goal._post_json = self._orig_post
        self._goal._cost_preflight_or_raise = self._orig_preflight
        self._goal._cost_record = self._orig_record

    def _fake_post(self, body):
        def _post(url, key, payload, timeout=None, headers=None):
            self.calls.append({"url": url, "key": key,
                               "payload": payload, "headers": headers})
            return 200, body

        self._goal._post_json = _post

    def test_groq_vision_uses_the_groq_vision_model(self):
        from core.voice.cloud_text_client import GroqSession
        from core.voice.cloud_text_helpers import _provider_vision_model

        self._fake_post({"choices": [
            {"message": {"content": "a cat"}}]})
        status, parsed = GroqSession(provider="groq")._vision_completion(
            b"\xff\xd8fake", "image/jpeg", "what is this?")
        self.assertEqual(status, 200)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0]["url"],
                         TEXT_PROVIDER_TABLE["groq"]["chat_url"])
        self.assertEqual(self.calls[0]["payload"]["model"],
                         _provider_vision_model("groq"))
        self.assertEqual(
            parsed["choices"][0]["message"]["content"], "a cat")

    def test_claude_vision_translates_both_ways(self):
        from core.voice.cloud_text_client import GroqSession

        self._fake_post({"content": [
            {"type": "text", "text": "a cat"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 5, "output_tokens": 3}})
        status, parsed = GroqSession(provider="claude")._vision_completion(
            b"\xff\xd8fake", "image/jpeg", "what is this?")
        self.assertEqual(status, 200)
        self.assertEqual(len(self.calls), 1)
        call = self.calls[0]
        self.assertEqual(call["url"],
                         TEXT_PROVIDER_TABLE["claude"]["chat_url"])
        self.assertEqual(call["headers"]["x-api-key"],
                         "sk-test-claude")
        # The frame rides as an Anthropic image block.
        user_blocks = call["payload"]["messages"][-1]["content"]
        self.assertTrue(any(b.get("type") == "image"
                            for b in user_blocks))
        self.assertEqual(
            parsed["choices"][0]["message"]["content"], "a cat")


class TestConfigSpecProviders(unittest.TestCase):
    """11-4: one key + model + fast model + monthly cap per BYOK
    provider, following the Groq pattern exactly."""

    def test_new_fields_exist_with_table_defaults(self):
        from core.config_spec import build_spec

        spec = build_spec({})
        for pid, row in TEXT_PROVIDER_TABLE.items():
            self.assertEqual(getattr(spec, row["key_field"]), "", pid)
            self.assertEqual(getattr(spec, row["model_field"]),
                             row["default_model"], pid)
            self.assertEqual(getattr(spec, f"{pid}_fast_model"),
                             row["fast_model"], pid)
            self.assertIsNone(getattr(spec, f"{pid}_monthly_cap_usd"),
                              pid)
        self.assertEqual(spec.groq_fast_model,
                         TEXT_PROVIDER_TABLE["groq"]["fast_model"])
        self.assertIsNone(spec.groq_monthly_cap_usd)

    def test_key_fields_are_secret_and_unreprd(self):
        from core.config_spec import _field_table

        table = _field_table()
        for pid in TEXT_PROVIDER_TABLE:
            field = table[f"{pid}_api_key"]
            self.assertTrue(field.metadata.get("secret"), pid)
            self.assertFalse(field.repr, pid)

    def test_env_names_resolve_without_key_error(self):
        from core.config_spec import FIELD_FOR_ENV_KEY, env

        for pid, row in TEXT_PROVIDER_TABLE.items():
            self.assertEqual(FIELD_FOR_ENV_KEY[row["key_env"]],
                             row["key_field"], pid)
            self.assertEqual(FIELD_FOR_ENV_KEY[row["model_env"]],
                             row["model_field"], pid)
            self.assertEqual(env(row["key_env"]), "")
        for pid in TEXT_PROVIDER_TABLE:
            self.assertEqual(
                FIELD_FOR_ENV_KEY[f"{pid.upper()}_MONTHLY_CAP_USD"],
                f"{pid}_monthly_cap_usd", pid)

    def test_cap_field_reads_env_float(self):
        from core.config_spec import build_spec

        spec = build_spec({"OPENAI_MONTHLY_CAP_USD": "5"})
        self.assertEqual(spec.openai_monthly_cap_usd, 5.0)
        spec = build_spec({"OPENAI_MONTHLY_CAP_USD": "not-a-number"})
        self.assertIsNone(spec.openai_monthly_cap_usd)


class TestMarkerCarveOut(unittest.TestCase):
    """11-4: the moved-to-vault marker is not a key — it is never
    envelope-protected, never queued for migration, and exports as
    empty."""

    def test_protect_leaves_marker_verbatim(self):
        from core.config_env import (
            KEYRING_MIGRATED_MARKER,
            _protect_env_value,
        )

        self.assertEqual(
            _protect_env_value("GROQ_API_KEY", KEYRING_MIGRATED_MARKER),
            KEYRING_MIGRATED_MARKER)

    def test_load_env_file_marker_exports_empty_and_never_queues(self):
        import tempfile

        from core import config_env as ce

        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                f"GROQ_API_KEY={ce.KEYRING_MIGRATED_MARKER}\n",
                encoding="utf-8")
            os.environ.pop("GROQ_API_KEY", None)
            ce._PENDING_SECRET_MIGRATION.clear()
            with unittest.mock.patch.object(
                    ce, "_project_root", lambda: Path(tmp)):
                ce.load_env_file()
            self.assertEqual(os.environ.get("GROQ_API_KEY"), "")
            self.assertNotIn("GROQ_API_KEY",
                             ce._PENDING_SECRET_MIGRATION)
            os.environ.pop("GROQ_API_KEY", None)


class TestSaveDeleteProviderKey(unittest.TestCase):
    """11-4: save is vault-first (envelope only when no vault is
    usable); delete removes both backends and verifies the scan."""

    def setUp(self):
        import tempfile

        from core.desktop import keyring_store as ks

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        (self.tmp / ".env").write_text("", encoding="utf-8")
        self._ks = ks
        self._fake = _FakeKeyringBackend()
        ks.set_backend(self._fake)
        self._root_patch = unittest.mock.patch(
            "core.config_env._project_root", lambda: self.tmp)
        self._root_patch.start()
        self.addCleanup(self._root_patch.stop)
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("GROQ_API_KEY", None)

    def tearDown(self):
        from core.config import config

        self._ks.reset_backend()
        config.openai_api_key = ""
        config.groq_api_key = ""
        os.environ.pop("OPENAI_API_KEY", None)
        os.environ.pop("GROQ_API_KEY", None)

    def test_vault_save_then_resolver_reads_the_vault(self):
        from core.config import resolve_provider_key, save_provider_key
        from core.config_env import (
            KEYRING_MIGRATED_MARKER,
            _stored_env_file_value,
        )

        out = save_provider_key("openai", "sk-test-openai")
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["source"], "keyring")
        self.assertNotIn("sk-test-openai", str(out))
        self.assertEqual(
            self._fake.get_password("VYUK-byok", "openai"),
            "sk-test-openai")
        self.assertEqual(
            _stored_env_file_value("OPENAI_API_KEY"),
            KEYRING_MIGRATED_MARKER)
        self.assertEqual(resolve_provider_key("openai"),
                         ("sk-test-openai", "keyring"))

    def test_envelope_fallback_when_no_vault_is_usable(self):
        from core import secrets_store
        from core.config import resolve_provider_key, save_provider_key
        from core.config_env import _stored_env_file_value
        from core.desktop import keyring_store as ks

        with unittest.mock.patch.object(
                ks, "set_secret",
                lambda *a: {"ok": False,
                            "reason": "engine_unavailable"}):
            out = save_provider_key("openai", "sk-test-openai")
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["source"], "envelope")
        stored = _stored_env_file_value("OPENAI_API_KEY")
        self.assertNotEqual(stored, "sk-test-openai")
        self.assertTrue(secrets_store.looks_protected(stored))
        self.assertEqual(resolve_provider_key("openai"),
                         ("sk-test-openai", "envelope"))

    def test_save_refusals(self):
        from core.config import save_provider_key

        self.assertFalse(save_provider_key("bogus", "sk-x")["ok"])
        self.assertFalse(save_provider_key("openai", "   ")["ok"])
        self.assertFalse(
            save_provider_key("openai", "sk-x\nINJECTED=1")["ok"])
        self.assertEqual(
            self._fake.get_password("VYUK-byok", "openai"), None)

    def test_delete_removes_both_backends_and_verifies(self):
        from core.config import (
            delete_provider_key,
            resolve_provider_key,
            save_provider_key,
        )
        from core.config_env import _stored_env_file_value

        save_provider_key("openai", "sk-test-openai")
        out = delete_provider_key("openai")
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["scan"], {"vault": True, "env_file": True})
        self.assertEqual(resolve_provider_key("openai"), ("", "missing"))
        self.assertEqual(_stored_env_file_value("OPENAI_API_KEY"), "")
        # Deleting again is already-gone, not a failure.
        out = delete_provider_key("openai")
        self.assertTrue(out["ok"], out)

    def test_delete_with_unreachable_vault_fails_honestly(self):
        from core.config import delete_provider_key
        from core.desktop import keyring_store as ks

        with unittest.mock.patch.object(
                ks, "delete_secret",
                lambda *a: {"ok": False,
                            "reason": "engine_unavailable"}), \
            unittest.mock.patch.object(
                ks, "get_secret",
                lambda *a: {"ok": False,
                            "reason": "engine_unavailable"}):
            out = delete_provider_key("openai")
        self.assertFalse(out["ok"])
        self.assertIn("engine_unavailable", out["reason"])


class TestMigrateProviderKeys(unittest.TestCase):
    """11-4 (D-BYOK-4): envelope → vault → marker → second run no-op."""

    def setUp(self):
        import tempfile

        from core.desktop import keyring_store as ks

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self._ks = ks
        self._fake = _FakeKeyringBackend()
        ks.set_backend(self._fake)
        self._root_patch = unittest.mock.patch(
            "core.config_env._project_root", lambda: self.tmp)
        self._root_patch.start()
        self.addCleanup(self._root_patch.stop)
        os.environ.pop("GROQ_API_KEY", None)
        os.environ.pop("GEMINI_API_KEY", None)

    def tearDown(self):
        from core.config import config

        self._ks.reset_backend()
        config.groq_api_key = ""
        config.api_key = ""
        os.environ.pop("GROQ_API_KEY", None)
        os.environ.pop("GEMINI_API_KEY", None)

    def _write_env_with(self, pairs):
        from core.config_env import _protect_env_value

        lines = "".join(
            f"{k}={_protect_env_value(k, v)}\n" for k, v in pairs)
        (self.tmp / ".env").write_text(lines, encoding="utf-8")

    def test_groq_and_gemini_migrate_then_second_run_is_noop(self):
        from core.config import (
            config,
            migrate_provider_keys_to_keyring,
            resolve_provider_key,
        )
        from core.config_env import (
            KEYRING_MIGRATED_MARKER,
            _stored_env_file_value,
        )

        self._write_env_with([("GROQ_API_KEY", "sk-test-groq"),
                              ("GEMINI_API_KEY", "sk-test-gemini")])
        out = migrate_provider_keys_to_keyring()
        self.assertEqual(out["moved"], ["groq", "gemini"], out)
        self.assertEqual(
            self._fake.get_password("VYUK-byok", "groq"), "sk-test-groq")
        self.assertEqual(
            self._fake.get_password("VYUK-byok", "gemini"),
            "sk-test-gemini")
        self.assertEqual(
            _stored_env_file_value("GROQ_API_KEY"),
            KEYRING_MIGRATED_MARKER)
        self.assertEqual(
            _stored_env_file_value("GEMINI_API_KEY"),
            KEYRING_MIGRATED_MARKER)
        # The Groq key still resolves — from the vault now.
        self.assertEqual(resolve_provider_key("groq"),
                         ("sk-test-groq", "keyring"))
        # The migrated Gemini key reads back into the singleton.
        from core.config import _resolve_migrated_gemini_key

        _resolve_migrated_gemini_key()
        self.assertEqual(config.api_key, "sk-test-gemini")
        # Second run: nothing left to move.
        out = migrate_provider_keys_to_keyring()
        self.assertEqual(out["moved"], [])
        self.assertEqual(out["failed"], [])
        self.assertEqual(
            [p for p, _r in out["skipped"]], ["groq", "gemini"])

    def test_vault_unavailable_leaves_the_envelope_working(self):
        from core.config import migrate_provider_keys_to_keyring
        from core.config_env import _stored_env_file_value
        from core.desktop import keyring_store as ks

        self._write_env_with([("GROQ_API_KEY", "sk-test-groq")])
        with unittest.mock.patch.object(
                ks, "set_secret",
                lambda *a: {"ok": False,
                            "reason": "engine_unavailable"}), \
            unittest.mock.patch.object(
                ks, "get_secret",
                lambda *a: {"ok": False,
                            "reason": "engine_unavailable"}):
            out = migrate_provider_keys_to_keyring()
        self.assertEqual(out["moved"], [])
        self.assertEqual([p for p, _r in out["failed"]], ["groq"])
        stored = _stored_env_file_value("GROQ_API_KEY")
        self.assertNotEqual(stored, "")
        self.assertNotIn("MOVED-TO-OS-VAULT", stored)

    def test_marker_never_resolves_as_a_key(self):
        from core.config import resolve_provider_key

        (self.tmp / ".env").write_text(
            "OPENAI_API_KEY=MOVED-TO-OS-VAULT\n", encoding="utf-8")
        os.environ["OPENAI_API_KEY"] = "MOVED-TO-OS-VAULT"
        try:
            self.assertEqual(resolve_provider_key("openai"),
                             ("", "missing"))
        finally:
            os.environ.pop("OPENAI_API_KEY", None)


class TestSelectedProvider(unittest.TestCase):
    """11-4: the connect-gate seam knows every provider now."""

    def test_provider_matrix(self):
        from core.config import AppConfig

        cases = [
            ("local", "gemini", "local", None, True, ""),
            ("cloud", "groq", "groq", "groq_api_key", None, None),
            ("cloud", "openai", "openai", "openai_api_key", None, None),
            ("cloud", "claude", "claude", "claude_api_key", None, None),
            ("cloud", "xai", "xai", "xai_api_key", None, None),
            ("cloud", "mistral", "mistral", "mistral_api_key",
             None, None),
            ("cloud", "deepseek", "deepseek", "deepseek_api_key",
             None, None),
            ("cloud", "gemini", "gemini", "api_key", None, None),
            ("cloud", "typo-provider", "gemini", "api_key", None, None),
        ]
        for engine, provider, want, want_field, _p, _m in cases:
            cfg = AppConfig(brain_engine=engine, cloud_provider=provider)
            self.assertEqual(cfg.selected_provider(), want,
                             (engine, provider))
            self.assertEqual(cfg.selected_provider_key_field(),
                             want_field, (engine, provider))

    def test_missing_message_names_advanced(self):
        from core.config import AppConfig

        cfg = AppConfig(brain_engine="cloud", cloud_provider="openai")
        msg = cfg.missing_provider_key_message()
        self.assertIn("OpenAI key missing", msg)
        self.assertIn("Settings → Advanced", msg)
        self.assertIn("Your choice is unchanged", msg)
        cfg = AppConfig(brain_engine="cloud", cloud_provider="gemini")
        self.assertIn("isn't signed in",
                      cfg.missing_provider_key_message())

    def test_gemini_presence_accepts_oauth_sign_in(self):
        from core.config import AppConfig

        cfg = AppConfig(brain_engine="cloud", cloud_provider="gemini",
                        api_key="")
        with unittest.mock.patch(
                "core.gemini_oauth.is_signed_in",
                return_value=True):
            self.assertTrue(cfg.selected_provider_key_present())
        with unittest.mock.patch(
                "core.gemini_oauth.is_signed_in",
                return_value=False):
            self.assertFalse(cfg.selected_provider_key_present())


class TestLedgerPricingRules(unittest.TestCase):
    """11-5: the §3d pricing traps are encoded as rate rules, not
    prose — and the ledger rates agree with the registry table
    and the versioned price table."""

    def setUp(self):
        import tempfile

        from core.cost_ledger import CostLedger

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ledger = CostLedger(
            db_path=str(Path(self._tmp.name) / "ledger.sqlite3"))

    def test_default_rates_agree_with_registry_and_json(self):
        import json
        from datetime import datetime, timezone

        table = json.loads(
            (TREE / "core" / "byok_price_table.json").read_text(
                encoding="utf-8"))
        # A Monday 02:00 UTC is a DeepSeek PEAK moment, so
        # rate_for returns the base (peak) rate for every model —
        # the agreement check is about the base rate, not the
        # time rule (which has its own test below).
        peak = datetime(2026, 12, 7, 2, tzinfo=timezone.utc)
        for pid, row in TEXT_PROVIDER_TABLE.items():
            entry = table["providers"][pid]
            self.assertEqual(
                self.ledger.rate_for(row["default_model"], at=peak)[:2],
                (row["rate_in_per_m"], row["rate_out_per_m"]), pid)
            self.assertEqual(
                (entry["rate_in_per_m"], entry["rate_out_per_m"]),
                (row["rate_in_per_m"], row["rate_out_per_m"]), pid)
            # Fast model rates agree where the JSON names them.
            fast_in = entry.get("fast_rate_in_per_m")
            fast_out = entry.get("fast_rate_out_per_m")
            if fast_in is not None and fast_out is not None:
                self.assertEqual(
                    self.ledger.rate_for(row["fast_model"], at=peak)[:2],
                    (fast_in, fast_out), pid)

    def test_extract_usage_anthropic(self):
        from core.cost_ledger import extract_usage

        self.assertEqual(
            extract_usage({"input_tokens": 10, "output_tokens": 5}),
            (10, 5, "exact"))
        self.assertEqual(
            extract_usage({"prompt_tokens": 7, "completion_tokens": 3}),
            (7, 3, "exact"))

    def test_xai_200k_doubles_the_whole_request(self):
        self.assertEqual(
            self.ledger.rate_for("grok-4.7", prompt_tokens=199_999)[:2],
            (2.0, 6.0))
        self.assertEqual(
            self.ledger.rate_for("grok-4.7", prompt_tokens=200_000)[:2],
            (4.0, 12.0))
        self.ledger.record_from_usage(
            "cloud_text", "grok-4.7",
            {"prompt_tokens": 250_000, "completion_tokens": 1_000})
        # (250000 × $4 + 1000 × $12) / 1M = $1.012.
        self.assertAlmostEqual(
            self.ledger.spend_month_for_provider("xai"), 1.012)

    def test_haiku_long_prompt_steps_five_x(self):
        self.assertEqual(
            self.ledger.rate_for("claude-haiku-5-5",
                                 prompt_tokens=100_000)[:2],
            (0.10, 0.50))
        self.assertEqual(
            self.ledger.rate_for("claude-haiku-5-5",
                                 prompt_tokens=100_001)[:2],
            (0.50, 2.50))
        self.ledger.record_from_usage(
            "cloud_text", "claude-haiku-5-5",
            {"input_tokens": 150_000, "output_tokens": 1_000})
        # (150000 × $0.50 + 1000 × $2.50) / 1M = $0.0775.
        self.assertAlmostEqual(
            self.ledger.spend_month_for_provider("claude"), 0.0775)

    def test_deepseek_peak_offpeak_windows(self):
        from datetime import datetime, timezone

        from core.cost_ledger import is_deepseek_peak

        mon = datetime(2026, 12, 7, tzinfo=timezone.utc)  # a Monday
        self.assertTrue(is_deepseek_peak(mon.replace(hour=2)))
        self.assertTrue(is_deepseek_peak(mon.replace(hour=6)))
        self.assertFalse(is_deepseek_peak(mon.replace(hour=5)))
        self.assertFalse(is_deepseek_peak(mon.replace(hour=4)))
        self.assertFalse(is_deepseek_peak(mon.replace(hour=12)))
        sat = datetime(2026, 12, 5, 2, tzinfo=timezone.utc)  # Saturday
        self.assertFalse(is_deepseek_peak(sat))
        self.assertEqual(
            self.ledger.rate_for(
                "deepseek-flash",
                at=mon.replace(hour=2))[:2], (0.30, 1.20))
        self.assertEqual(
            self.ledger.rate_for(
                "deepseek-flash",
                at=mon.replace(hour=12))[:2], (0.15, 0.60))
        self.ledger.record_from_usage(
            "cloud_text", "deepseek-flash",
            {"prompt_tokens": 10_000, "completion_tokens": 5_000},
            at=mon.replace(hour=12))
        # Off-peak: (10000 × $0.15 + 5000 × $0.60) / 1M = $0.0045.
        self.assertAlmostEqual(
            self.ledger.spend_month_for_provider("deepseek"), 0.0045)

    def test_unknown_model_costs_null_never_fabricated(self):
        self.ledger.record_from_usage(
            "cloud_text", "some-model-that-does-not-exist",
            {"prompt_tokens": 100, "completion_tokens": 50})
        row = self.ledger.recent_turns(limit=1)[0]
        self.assertIsNone(row["cost_usd"])
        self.assertEqual(row["rate_source"], "unknown")

    def test_spend_month_for_provider(self):
        self.ledger.record_from_usage(
            "cloud_text", "gpt-6.1-terra",
            {"prompt_tokens": 1_000_000, "completion_tokens": 0})
        self.ledger.record_from_usage(
            "cloud_text", "claude-sonnet-5-5",
            {"prompt_tokens": 1_000_000, "completion_tokens": 0})
        self.ledger.record_from_usage(
            "cloud_text", "llama-3.3-70b-versatile",
            {"prompt_tokens": 1_000_000, "completion_tokens": 0})
        self.assertAlmostEqual(
            self.ledger.spend_month_for_provider("openai"), 1.0)
        self.assertAlmostEqual(
            self.ledger.spend_month_for_provider("claude"), 2.0)
        self.assertAlmostEqual(
            self.ledger.spend_month_for_provider("groq"), 0.59)
        self.assertAlmostEqual(
            self.ledger.spend_month_for_provider("bogus"), 0.0)
        self.assertAlmostEqual(self.ledger.spend_month(), 3.59)


class TestCapReachedAndMeter(unittest.TestCase):
    """11-5: D-CAP-3 hard stop (cap reached refuses before any
    provider request) + the live spend meter (ESTIMATE-labelled,
    R-18-6 staleness flag)."""

    def setUp(self):
        import tempfile

        import core.voice.cloud_text_helpers as h
        from core.cost_ledger import CostLedger

        self._h = h
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ledger = CostLedger(
            db_path=str(Path(self._tmp.name) / "ledger.sqlite3"))
        self._orig_ledger = h._COST_LEDGER
        h._COST_LEDGER = self.ledger

    def tearDown(self):
        self._h._COST_LEDGER = self._orig_ledger
        os.environ.pop("OPENAI_MONTHLY_CAP_USD", None)

    def test_cap_reached_refuses_with_zero_provider_requests(self):
        import core.config as _config
        import core.voice.cloud_text_turn as _turn
        from core.voice.cloud_text_client import GroqSession
        from core.voice.cloud_text_helpers import _GroqTurnError

        # $0.02 of OpenAI spend against a $0.01 cap.
        self.ledger.record_from_usage(
            "cloud_text", "gpt-6.1-terra",
            {"prompt_tokens": 20_000, "completion_tokens": 0})
        calls = []

        def _fake_post(url, key, payload, timeout=None, headers=None):
            calls.append(url)
            return 200, {"choices": [{"message": {"content": "ok"}}]}

        with unittest.mock.patch.dict(
                os.environ, {"OPENAI_MONTHLY_CAP_USD": "0.01"}), \
            unittest.mock.patch.object(
                _config, "resolve_provider_key",
                lambda p, _e=None: ("sk-test-" + p, "envelope")), \
            unittest.mock.patch.object(_turn, "_post_json", _fake_post), \
            unittest.mock.patch.object(
                _turn, "groq_offered_declarations", lambda: []), \
            unittest.mock.patch.object(
                _turn, "_cost_record", lambda *a, **k: None):
            with self.assertRaises(_GroqTurnError) as ctx:
                GroqSession(provider="openai")._chat_completion(
                    [{"role": "user", "content": "hi"}])
        self.assertIn("cap", str(ctx.exception).lower())
        self.assertIn("reached", str(ctx.exception).lower())
        self.assertEqual(calls, [])

    def test_cap_minus_one_cent_passes(self):
        from core.voice.cloud_text_helpers import (
            _byok_cap_preflight_or_raise,
        )

        self.ledger.record_from_usage(
            "cloud_text", "gpt-6.1-terra",
            {"prompt_tokens": 500_000, "completion_tokens": 0})
        with unittest.mock.patch.dict(
                os.environ, {"OPENAI_MONTHLY_CAP_USD": "1.00"}):
            # $0.50 spent < $1.00 cap: no refusal.
            _byok_cap_preflight_or_raise("openai", "gpt-6.1-terra", "hi")

    def test_meter_reports_spent_cap_remaining_projection(self):
        from core.voice.cloud_text_helpers import byok_spend_meter

        self.ledger.record_from_usage(
            "cloud_text", "gpt-6.1-terra",
            {"prompt_tokens": 1_000_000, "completion_tokens": 0})
        with unittest.mock.patch.dict(
                os.environ, {"OPENAI_MONTHLY_CAP_USD": "5.00"}):
            meter = byok_spend_meter("openai")
        self.assertEqual(meter["provider"], "openai")
        self.assertAlmostEqual(meter["spent_usd"], 1.0)
        self.assertAlmostEqual(meter["cap_usd"], 5.0)
        self.assertAlmostEqual(meter["remaining_usd"], 4.0)
        self.assertIsNotNone(meter["projected_usd"])
        self.assertGreater(meter["projected_usd"], 0.0)
        self.assertEqual(meter["measurement"], "ESTIMATE")
        self.assertEqual(meter["price_table_checked"], "2026-12-05")
        self.assertFalse(meter["price_table_stale"])
        self.assertIsNone(meter["error"])

    def test_meter_staleness_rule_is_90_days(self):
        from datetime import date

        from core.voice.cloud_text_helpers import _price_table_is_stale

        self.assertFalse(_price_table_is_stale(
            "2026-12-05", today=date(2026, 12, 5)))
        self.assertFalse(_price_table_is_stale(
            "2026-12-05", today=date(2027, 3, 5)))  # exactly 90 days
        self.assertTrue(_price_table_is_stale(
            "2026-12-05", today=date(2027, 3, 6)))  # 91 days
        self.assertTrue(_price_table_is_stale(""))
        self.assertTrue(_price_table_is_stale("not-a-date"))

    def test_meter_ledger_unreadable_reports_unknown_not_zero(self):
        from core.voice.cloud_text_helpers import byok_spend_meter

        class _Broken:
            def spend_month_for_provider(self, *a, **k):
                raise RuntimeError("file is not a database")

        self._h._COST_LEDGER = _Broken()
        meter = byok_spend_meter("openai")
        self.assertIsNone(meter["spent_usd"])
        self.assertIsNotNone(meter["error"])
        self.assertIn("database", meter["error"])


if __name__ == "__main__":
    unittest.main()


class TestVoiceProviderSwitch(unittest.TestCase):
    """Phase 11 (11-6): cloud_provider as a Class B
    voice-settable setting — propose -> confirm -> announce +
    undo, with the keyless refusal and the no-price-picking
    refusal. The .env write is stubbed (the persistence is
    the save_env_setting contract, tested elsewhere); the
    singleton's engine/provider fields are saved and restored.
    """

    def setUp(self):
        from core import app_settings as _as
        from core import settings_voice as _sv
        from core.config import config as _config

        self._as = _as
        self._sv = _sv
        self._config = _config
        self._engine_before = getattr(_config, "brain_engine", "local")
        self._provider_before = getattr(_config, "cloud_provider",
                                        "gemini")
        self._can_serve = {"claude", "gemini", "local"}
        self._serve_patch = unittest.mock.patch(
            "core.config.provider_can_serve",
            side_effect=lambda pid: pid in self._can_serve)
        self._serve_patch.start()
        self._save_patch = unittest.mock.patch.object(
            _as, "_save_env", lambda key, value: None)
        self._save_patch.start()
        _sv._PENDING = None
        _sv._LAST_CHANGE = None

    def tearDown(self):
        self._serve_patch.stop()
        self._save_patch.stop()
        self._config.brain_engine = self._engine_before
        self._config.cloud_provider = self._provider_before
        self._sv._PENDING = None
        self._sv._LAST_CHANGE = None

    def _set_engine(self, engine, provider):
        self._config.brain_engine = engine
        self._config.cloud_provider = provider

    def test_propose_and_confirm_switches_from_local_to_claude(self):
        self._set_engine("local", "gemini")
        proposal, message = self._sv.propose_setting_change(
            "cloud_provider", "Claude")
        self.assertIsNotNone(proposal)
        self.assertIn("Local", message)
        self.assertIn("Anthropic Claude", message)
        self.assertIn("next connect", message)
        # Proposing leaves the brain untouched.
        self.assertEqual(self._config.brain_engine, "local")
        announcement = self._sv.confirm_proposal(proposal["id"])
        self.assertEqual(self._config.cloud_provider, "claude")
        self.assertEqual(self._config.brain_engine, "gemini")
        self.assertIn("next time you connect", announcement)
        self.assertIn("on-PC brain", announcement)
        self.assertEqual(self._as._current("cloud_provider"),
                         "Anthropic Claude")
        # Undo restores Local and leaves the cloud pick stored.
        self.assertIn("Undone", self._sv.undo_last_change())
        self.assertEqual(self._config.brain_engine, "local")
        self.assertEqual(self._config.cloud_provider, "claude")
        self.assertEqual(self._as._current("cloud_provider"), "Local")

    def test_switch_to_local_keeps_last_cloud_pick(self):
        self._set_engine("gemini", "claude")
        proposal, _ = self._sv.propose_setting_change(
            "cloud_provider", "local")
        self.assertIsNotNone(proposal)
        self._sv.confirm_proposal(proposal["id"])
        self.assertEqual(self._config.brain_engine, "local")
        self.assertEqual(self._config.cloud_provider, "claude")
        self.assertEqual(self._as._current("cloud_provider"), "Local")

    def test_keyless_provider_is_refused_without_switching(self):
        self._can_serve = {"gemini", "local"}
        self._set_engine("local", "gemini")
        proposal, message = self._sv.propose_setting_change(
            "cloud_provider", "OpenAI")
        self.assertIsNone(proposal)
        self.assertIn("don't have a OpenAI key saved", message)
        self.assertIn("Settings → Advanced", message)
        self.assertIsNone(self._sv.pending_proposal())
        self.assertEqual(self._config.brain_engine, "local")
        # A direct chat set refuses too, and says the same thing.
        refused = self._as.set_setting("cloud_provider", "openai")
        self.assertIn("don't have a OpenAI key saved", refused)
        self.assertIn("isn't switched", refused)
        self.assertEqual(self._config.cloud_provider, "gemini")

    def test_gemini_refusal_names_the_sign_in(self):
        self._can_serve = {"local"}
        proposal, message = self._sv.propose_setting_change(
            "cloud_provider", "gemini")
        self.assertIsNone(proposal)
        self.assertIn("sign in with Google", message)
        self.assertIn("isn't switched", message)

    def test_unknown_name_lists_the_choices(self):
        proposal, message = self._sv.propose_setting_change(
            "cloud_provider", "flibberty")
        self.assertIsNone(proposal)
        self.assertIn("isn't a brain I know", message)
        self.assertIn("Choices:", message)
        self.assertIn("Anthropic Claude", message)
        self.assertIn("Local", message)

    def test_cheapest_names_the_servable_brains(self):
        self._can_serve = {"claude", "local"}
        proposal, message = self._sv.propose_setting_change(
            "cloud_provider", "cheapest")
        self.assertIsNone(proposal)
        self.assertIn("don't pick a brain by price", message)
        self.assertIn("Anthropic Claude", message)
        self.assertIn("Which one?", message)

    def test_cheapest_with_no_cloud_key_says_so(self):
        self._can_serve = {"local"}
        _proposal, message = self._sv.propose_setting_change(
            "cloud_provider", "cheapest")
        self.assertIn("None of the cloud brains have a key saved",
                      message)

    def test_already_on_provider_is_no_change(self):
        self._set_engine("gemini", "claude")
        proposal, message = self._sv.propose_setting_change(
            "cloud_provider", "Claude")
        self.assertIsNone(proposal)
        self.assertIn("already Anthropic Claude", message)

    def test_route_accepts_the_brain_aliases(self):
        self._set_engine("local", "gemini")
        routed = self._sv.route_voice_settings_request(
            "cloud brain", "Claude")
        self.assertEqual(routed["kind"], "class_b")
        self.assertIn("proposal", routed)
        routed = self._sv.route_voice_settings_request(
            "brain", "groq")
        # Groq has no key in this fixture — refused, not proposed.
        self.assertEqual(routed["kind"], "class_b")
        self.assertNotIn("proposal", routed)
        self.assertIn("Groq", routed["message"])

    def test_key_request_still_opens_connect(self):
        # The provider-switch exemption is narrow: naming no
        # provider still routes to the Connect screen.
        routed = self._sv.route_voice_settings_request(
            "cloud brain", "add a key")
        self.assertEqual(routed["kind"], "class_c")
        self.assertEqual(routed["action"], "open_connect")
        routed = self._sv.route_voice_settings_request(
            "connect to the cloud", "")
        self.assertEqual(routed["kind"], "class_c")

    def test_get_panel_lists_the_cloud_brain(self):
        self._set_engine("gemini", "claude")
        panel = self._as.get_settings()
        self.assertIn("cloud_provider (Cloud brain (provider)): "
                      "Anthropic Claude", panel)

    def test_set_accepts_ids_and_display_names(self):
        self._can_serve = {"claude", "openai", "xai", "gemini", "local"}
        self._set_engine("local", "gemini")
        out = self._as.set_setting("cloud_provider", "openai")
        self.assertIn("OpenAI", out)
        self.assertEqual(self._config.cloud_provider, "openai")
        out = self._as.set_setting("cloud_provider", "Claude")
        self.assertIn("Anthropic Claude", out)
        self.assertEqual(self._config.cloud_provider, "claude")
        out = self._as.set_setting("cloud_provider", "Grok")
        self.assertIn("xAI Grok", out)
        self.assertEqual(self._config.cloud_provider, "xai")


# ------------------------------------------------------------------ 11-7 UI
try:
    import PySide6  # noqa: F401 — availability probe only
    from tests.test_chat_ui import WindowBase as _WindowBase

    _QT = True
except Exception:  # noqa: BLE001 — no Qt here, the UI tests skip
    _WindowBase = unittest.TestCase  # type: ignore[assignment]
    _QT = False


def _pump_app(app, seconds=0.5):
    import time

    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.02)


def _provider_env_keys():
    keys = ["CLOUD_PROVIDER", "BRAIN_ENGINE", "GEMINI_API_KEY",
            "GROQ_API_KEY"]
    for pid in TEXT_PROVIDER_TABLE:
        upper = pid.upper()
        keys.extend([f"{upper}_API_KEY", f"{upper}_MODEL",
                     f"{upper}_FAST_MODEL",
                     f"{upper}_MONTHLY_CAP_USD"])
    return keys


def _provider_config_fields():
    fields = ["brain_engine", "cloud_provider", "api_key",
              "groq_api_key"]
    for pid, row in TEXT_PROVIDER_TABLE.items():
        fields.extend([row["key_field"], row["model_field"],
                       row["model_field"].replace(
                           "_model", "_fast_model"),
                       row["model_field"].replace(
                           "_model", "_monthly_cap_usd")])
    return fields


@unittest.skipUnless(_QT, "Qt unavailable")
class TestByokCardWindow(_WindowBase):
    """Phase 11 (11-7): the BYOK card — key boxes + picker live
    in Advanced, normal Settings shows no key box; save/test/
    remove/cap/model all work through the generic handlers. The
    .env writes land in a temp dir and the vault is the fake
    in-memory backend, so no test touches the real tree."""

    def setUp(self):
        import tempfile

        from core.desktop import keyring_store as ks

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        (self.tmp / ".env").write_text("", encoding="utf-8")
        self._ks = ks
        self._fake = _FakeKeyringBackend()
        ks.set_backend(self._fake)
        self.addCleanup(ks.reset_backend)
        self._root_patch = unittest.mock.patch(
            "core.config_env._project_root", lambda: self.tmp)
        self._root_patch.start()
        self.addCleanup(self._root_patch.stop)
        from core.config import config as _config

        self._config = _config
        self._bare_config = _config
        self._fields = {name: getattr(_config, name, None)
                        for name in _provider_config_fields()}
        self._env_saved = {k: os.environ.get(k)
                           for k in _provider_env_keys()}
        # Fix-up (11-7, D-A35): the window writes the FACADE
        # twin of the config singleton (voice_assistant.*), not
        # the bare core.* twin imported above — under the test
        # shim the two module objects are distinct, so a GUI
        # save read back through the bare twin always looked
        # unwritten (the cap save landed, the assertion read
        # the other object). Read the twin the window writes,
        # snapshotting it before the window is built; the bare
        # twin is snapshotted too and both are restored.
        _ensure_voice_assistant_shim()
        from voice_assistant.core.gui_facade import (
            config as _va_config)

        self._va_config = _va_config
        self._fields_va = {name: getattr(_va_config, name, None)
                           for name in _provider_config_fields()}
        self._config = _va_config
        super().setUp()
        self.window.resize(1280, 750)
        self.window.show()
        try:
            self.window._show_page(4)
        except Exception:  # noqa: BLE001 — page switch best-effort
            pass
        _pump_app(self.app, 0.6)
        combo = getattr(self.window, "combo_brain_engine", None)
        if combo is not None:
            idx = combo.findData("gemini")
            if idx >= 0:
                combo.setCurrentIndex(idx)
        try:
            self.window._sync_think_card()
        except Exception:  # noqa: BLE001 — sync best-effort
            pass
        _pump_app(self.app, 0.3)

    def tearDown(self):
        for name, value in self._fields.items():
            try:
                setattr(self._bare_config, name, value)
            except Exception:  # noqa: BLE001 — restore best-effort
                pass
        for name, value in getattr(self, "_fields_va", {}).items():
            try:
                setattr(self._va_config, name, value)
            except Exception:  # noqa: BLE001 — restore best-effort
                pass
        for key, value in self._env_saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        super().tearDown()

    def _is_descendant(self, widget, ancestor):
        node = widget
        while node is not None:
            if node is ancestor:
                return True
            node = node.parentWidget()
        return False

    def test_normal_settings_has_no_key_box(self):
        from PySide6.QtWidgets import QComboBox, QLineEdit

        think = self.window.think_cloud_box
        self.assertEqual(think.findChildren(QLineEdit), [])
        self.assertIsNone(think.findChild(QComboBox))
        # The Google sign-in stays in the normal card.
        self.assertTrue(self._is_descendant(
            self.window.btn_gemini_signin, think))
        self.assertEqual(self.window.btn_gemini_signin.text(),
                         "Continue with Google")
        # The picker lives in the Advanced card now, not here.
        self.assertFalse(self._is_descendant(
            self.window.combo_cloud_provider, think))

    def test_byok_card_has_one_row_per_provider(self):
        rows = self.window._byok_rows
        self.assertEqual(set(rows), {"gemini", "groq", "openai",
                                    "claude", "xai", "mistral",
                                    "deepseek"})
        for pid, row in rows.items():
            for part in ("field", "save_button", "test_button",
                         "remove_button", "status_label"):
                self.assertIn(part, row, pid)
            # Key fields are never pre-filled (D-A29).
            self.assertEqual(row["field"].text(), "", pid)
            self.assertEqual(row["status_label"].text(),
                             "No key saved.", pid)
        for pid in TEXT_PROVIDER_TABLE:
            self.assertIn("model_combo", rows[pid], pid)
            if TEXT_PROVIDER_TABLE[pid]["needs_cap"]:
                self.assertIn("cap_field", rows[pid], pid)
                self.assertIn("meter_label", rows[pid], pid)
            else:
                self.assertNotIn("cap_field", rows[pid], pid)
                self.assertNotIn("meter_label", rows[pid], pid)
        self.assertNotIn("model_combo", rows["gemini"])
        self.assertNotIn("cap_field", rows["gemini"])

    def test_picker_lists_every_provider(self):
        combo = self.window.combo_cloud_provider
        datas = [combo.itemData(i) for i in range(combo.count())]
        self.assertEqual(datas, ["gemini", "groq", "openai", "claude",
                                 "xai", "mistral", "deepseek"])

    def test_picker_switch_changes_the_cloud_service(self):
        combo = self.window.combo_cloud_provider
        combo.setCurrentIndex(combo.findData("claude"))
        self.assertEqual(self._config.cloud_provider, "claude")
        self.assertIn("Anthropic Claude",
                      self.window.cloud_provider_truth_lbl.text())

    def test_save_then_remove_roundtrip(self):
        row = self.window._byok_rows["claude"]
        row["field"].setText("sk-test-claude")
        row["save_button"].click()
        self.assertEqual(row["status_label"].text(),
                         "Key saved in your OS vault.")
        self.assertEqual(row["field"].text(), "")
        self.assertEqual(
            self._fake.get_password("VYUK-byok", "claude"),
            "sk-test-claude")
        row["remove_button"].click()
        self.assertEqual(row["status_label"].text(), "No key saved.")
        self.assertIsNone(
            self._fake.get_password("VYUK-byok", "claude"))

    def test_test_key_reports_the_validator_verdict(self):
        row = self.window._byok_rows["claude"]
        row["field"].setText("sk-test-claude")
        with unittest.mock.patch(
                # Fix-up (11-7, D-A34): the validator is reached
                # through the facade, which resolves the
                # voice_assistant.* twin of the module — patching
                # the bare core.* twin was a no-op, so the real
                # validator ran and hit the network. Tests must
                # never hit the real network.
                "voice_assistant.core.voice.cloud_text_client.validate_provider_key",
                return_value=(True, "ok",
                              "Claude answered — key works.")) as _v:
            self.window._test_provider_key("claude")
            _pump_app(self.app, 1.0)
        _v.assert_called_once_with("claude", "sk-test-claude")
        self.assertEqual(row["status_label"].text(),
                         "Claude answered — key works.")
        self.assertEqual(row["test_button"].text(), "Test key")
        self.assertTrue(row["test_button"].isEnabled())

    def test_cap_save_and_meter(self):
        row = self.window._byok_rows["claude"]
        row["cap_field"].setText("25")
        self.window._save_byok_cap("claude")
        self.assertEqual(self._config.claude_monthly_cap_usd, 25.0)
        self.assertIn("Spent $0.00 of $25.00 this month (estimate)",
                      row["meter_label"].text())
        row["cap_field"].setText("abc")
        self.window._save_byok_cap("claude")
        self.assertEqual(self._config.claude_monthly_cap_usd, 25.0)
        self.assertEqual(row["cap_field"].text(), "25")
        row["cap_field"].setText("")
        self.window._save_byok_cap("claude")
        self.assertIsNone(self._config.claude_monthly_cap_usd)
        self.assertIn("No monthly cap set",
                      row["meter_label"].text())

    def test_model_picker_writes_the_active_model(self):
        row = self.window._byok_rows["claude"]
        combo = row["model_combo"]
        combo.setCurrentIndex(combo.findData("claude-haiku-5-5"))
        self.assertEqual(self._config.claude_model,
                         "claude-haiku-5-5")


@unittest.skipUnless(_QT, "Qt unavailable")
class TestConnectDialogSignin(unittest.TestCase):
    """P5: the Connect dialog is the sign-in/repair surface now,
    not a key form. Providers live only in the Advanced BYOK card
    (TestByokCardWindow covers the listing, the keyless marking,
    and the vault-first save there) — this class pins that the
    dialog carries no provider UI at all, and that the shared
    key-test wording helpers survive the move."""

    def setUp(self):
        from PySide6.QtWidgets import QApplication

        _ensure_voice_assistant_shim()
        self.app = QApplication.instance() or QApplication([])

    def _dialog(self):
        from gui.connect_dialog import ConnectDialog

        return ConnectDialog()

    def test_dialog_has_no_provider_or_key_ui(self):
        from PySide6.QtWidgets import QLabel

        dlg = self._dialog()
        for attr in ("combo_provider", "input_key", "btn_save_key",
                     "btn_test_key", "btn_get_key", "key_status",
                     "key_hint"):
            self.assertFalse(hasattr(dlg, attr), attr)
        self.assertEqual(dlg.btn_signin.text(), "Sign in with Google")
        texts = [w.text() for w in dlg.findChildren(QLabel)]
        self.assertTrue(any(
            "Settings → Advanced → Your own model keys" in t
            for t in texts))

    def test_verdict_names_the_provider(self):
        from gui.connect_dialog import key_test_verdict

        self.assertIn("Anthropic Claude",
                      key_test_verdict("auth", "", "claude"))
        self.assertIn("xAI Grok",
                      key_test_verdict("network", "", "xai"))
        self.assertIn("Google rejected that key",
                      key_test_verdict("auth", ""))

    def test_diagnose_uses_the_provider_validator(self):
        from gui.connect_dialog import diagnose_key

        with unittest.mock.patch(
                # Fix-up (11-7, D-A34): same twin-module rule as
                # test_test_key_reports_the_validator_verdict —
                # the facade resolves voice_assistant.*, so the
                # bare core.* patch never took effect and the
                # real validator ran against the network.
                "voice_assistant.core.voice.cloud_text_client.validate_provider_key",
                return_value=(True, "ok", "ok")) as _v:
            self.assertEqual(diagnose_key("sk-test", "claude"),
                             (True, "ok", "ok"))
        _v.assert_called_once_with("claude", "sk-test")
