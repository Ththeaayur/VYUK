"""Phase 18 §4 — money (BYOK): cap, routing, keys, errors, privacy.

The mechanism Track A wires in (Phase 11): the fail-closed
unknown-estimate rule + first-use warning in/around CostLedger,
the spend-cap chain record, the routing decision + choice line,
the key endpoint allowlist + in-memory rule, the plain-language
error translator + one-tap key self-test, the provider-privacy
rows, and the R-18-6 Doctor check. Track A owns the provider
table, the versioned price table, the per-provider cap storage
+ gate, and the meter — this suite pins the Phase 18 side only,
against injected registries/rows, never a second provider layer.
"""

import datetime
import io
import json
import os
import re
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import doctor  # noqa: E402
from core import cost_ledger as cl  # noqa: E402
from core import privacy_copy as pc  # noqa: E402
from core import record_family as rf  # noqa: E402
from core.brain import task_coordinator_classify as tcc  # noqa: E402
from core.voice import cloud_text_helpers as cth  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


def _tmp_ledger(tmp, **caps):
    return cl.CostLedger(db_path=str(Path(tmp) / "cost.sqlite3"), **caps)


class _ChainBase(unittest.TestCase):
    """Redirect the audit chain to a tmp dir (the Phase 10
    merge lesson: never share a worktree's data/ across runs)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        rf.configure(data_dir=self._tmp.name)
        self.addCleanup(rf.reset_configuration)
        rf._private_line_written = False
        from core import config as _cfg

        self._cfg = _cfg
        self._old_private = getattr(_cfg.config, "private_mode", False)
        _cfg.config.private_mode = False
        self.addCleanup(setattr, _cfg.config, "private_mode",
                        self._old_private)


# ---------------------------------------------------------------------- #
# §4a — the fail-closed unknown-estimate rule (D-CAP-3 limit)
# ---------------------------------------------------------------------- #

class UnknownEstimateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        # Private mode suppresses cost rows — keep it off here.
        from core import config as _cfg

        self._cfg = _cfg
        self._old_private = getattr(_cfg.config, "private_mode", False)
        _cfg.config.private_mode = False
        self.addCleanup(setattr, _cfg.config, "private_mode",
                        self._old_private)

    def _ledger_with_spend(self, spent, **caps):
        ledger = _tmp_ledger(self._tmp.name, **caps)
        if spent:
            ledger.record_turn(
                "cloud_text", "llama-3.3-70b-versatile",
                1000, 500, "exact", cost_usd=spent)
        return ledger

    def test_unknown_rate_within_one_turn_of_cap_is_blocked(self):
        ledger = self._ledger_with_spend(9.99, monthly_cap_usd=10.0)
        verdict = ledger.preflight("cloud_text", "unpriced-model-x",
                                   prompt_tokens=100,
                                   completion_tokens=0)
        self.assertFalse(verdict["allowed"])
        self.assertEqual(verdict["action"], "blocked")
        self.assertTrue(verdict["degraded"])
        self.assertFalse(verdict["requires_confirm"])
        self.assertIn("unknown", verdict["warning"])
        self.assertIn("unpriced-model-x", verdict["warning"])

    def test_unknown_rate_far_from_cap_is_allowed(self):
        ledger = self._ledger_with_spend(5.0, monthly_cap_usd=10.0)
        verdict = ledger.preflight("cloud_text", "unpriced-model-x",
                                   prompt_tokens=100,
                                   completion_tokens=0)
        self.assertTrue(verdict["allowed"])
        self.assertEqual(verdict["action"], "allow")

    def test_unknown_rate_without_any_cap_is_allowed(self):
        ledger = self._ledger_with_spend(0.0)
        verdict = ledger.preflight("cloud_text", "unpriced-model-x",
                                   prompt_tokens=100,
                                   completion_tokens=0)
        self.assertTrue(verdict["allowed"])

    def test_unknown_rate_just_outside_the_buffer_warns_not_blocks(self):
        # $9.98 + $0.01 buffer = $9.99 < $10: the unknown rule
        # does not fire; the normal 80% ladder warns instead.
        ledger = self._ledger_with_spend(9.98, monthly_cap_usd=10.0)
        verdict = ledger.preflight("cloud_text", "unpriced-model-x",
                                   prompt_tokens=100,
                                   completion_tokens=0)
        self.assertTrue(verdict["allowed"])
        self.assertEqual(verdict["action"], "warn")

    def test_known_rate_near_cap_is_not_blocked_by_unknown_rule(self):
        # Same spend, priced model: the estimate is ~$0.00006,
        # so projected stays under the cap — warn, not blocked.
        ledger = self._ledger_with_spend(9.99, monthly_cap_usd=10.0)
        verdict = ledger.preflight(
            "cloud_text", "llama-3.3-70b-versatile",
            prompt_tokens=100, completion_tokens=0)
        self.assertTrue(verdict["allowed"])
        self.assertEqual(verdict["action"], "warn")

    def test_daily_cap_binds_the_unknown_rule_too(self):
        ledger = self._ledger_with_spend(9.99, daily_cap_usd=10.0)
        verdict = ledger.preflight("cloud_text", "unpriced-model-x",
                                   prompt_tokens=100,
                                   completion_tokens=0)
        self.assertFalse(verdict["allowed"])
        self.assertEqual(verdict["action"], "blocked")


# ---------------------------------------------------------------------- #
# §4a — first-use warning (D-CAP-5)
# ---------------------------------------------------------------------- #

class FirstUseWarningTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ledger = _tmp_ledger(self._tmp.name)
        self.ledger.set_rate("gpt-6.1-terra", 1.0, 5.0)

    def test_known_rate_sentence_carries_number_and_assumption(self):
        sentence = self.ledger.first_use_warning(
            "openai", "gpt-6.1-terra", billable=True,
            display="OpenAI")
        self.assertIsNotNone(sentence)
        # 20 turns x (1000 x $1 + 500 x $5) / 1M = $0.07.
        self.assertIn("$0.07", sentence)
        self.assertIn("OpenAI", sentence)
        self.assertIn("20 turns x 1000 tokens in / 500 out", sentence)
        self.assertIn("estimate", sentence)

    def test_warning_is_shown_once_per_provider(self):
        first = self.ledger.first_use_warning(
            "openai", "gpt-6.1-terra", billable=True)
        self.assertIsNotNone(first)
        self.assertTrue(self.ledger.first_use_warned("openai"))
        self.assertIsNone(self.ledger.first_use_warning(
            "openai", "gpt-6.1-terra", billable=True))
        # Another provider still warns.
        self.assertIsNotNone(self.ledger.first_use_warning(
            "claude", "claude-sonnet-5-5", billable=True))

    def test_free_tier_never_warns(self):
        self.assertIsNone(self.ledger.first_use_warning(
            "groq", "llama-3.3-70b-versatile", billable=False))
        self.assertFalse(self.ledger.first_use_warned("groq"))

    def test_unknown_rate_warns_without_a_number_and_records(self):
        sentence = self.ledger.first_use_warning(
            "openai", "unpriced-model-x", billable=True,
            display="OpenAI")
        self.assertIsNotNone(sentence)
        self.assertIn("unknown amount", sentence)
        self.assertNotIn("$", sentence)
        self.assertTrue(self.ledger.first_use_warned("openai"))

    def test_cheap_day_reads_less_than_a_cent(self):
        self.ledger.set_rate("cheap-model", 0.01, 0.01)
        sentence = self.ledger.first_use_warning(
            "openai", "cheap-model", billable=True)
        self.assertIn("less than a cent", sentence)

    def test_mark_is_idempotent(self):
        self.ledger.mark_first_use_warned("openai", 0.07, "assumed")
        self.ledger.mark_first_use_warned("openai", 9.99, "other")
        self.assertTrue(self.ledger.first_use_warned("openai"))


# ---------------------------------------------------------------------- #
# §4a/§4f — chain records: spend-cap + provider-choice
# ---------------------------------------------------------------------- #

class ChainRecordTests(_ChainBase):
    def test_spend_cap_record_is_typed_and_readable(self):
        entry_id = rf.record_spend_cap("openai", 10.0, 10.0,
                                       model="gpt-6.1-terra")
        self.assertTrue(entry_id)
        entries = rf.read_events("spend-cap")
        self.assertEqual(len(entries), 1)
        data = entries[0]["data"]
        self.assertEqual(data["provider"], "openai")
        self.assertEqual(data["cap_usd"], 10.0)
        self.assertEqual(data["spent_usd"], 10.0)
        self.assertEqual(data["model"], "gpt-6.1-terra")

    def test_spend_cap_never_raises(self):
        # Un-convertible amounts would raise outside the guard.
        self.assertEqual(
            rf.record_spend_cap("openai", "not-a-number", None), "")
        self.assertEqual(rf.record_provider_choice(None, "x"), "")

    def test_provider_choice_record_carries_screen_version(self):
        entry_id = rf.record_provider_choice(
            "claude", pc.PROVIDER_PRIVACY_SCREEN_VERSION,
            display="Anthropic Claude")
        self.assertTrue(entry_id)
        entries = rf.read_events("provider-choice")
        self.assertEqual(len(entries), 1)
        data = entries[0]["data"]
        self.assertEqual(data["provider"], "claude")
        self.assertEqual(data["display"], "Anthropic Claude")
        self.assertEqual(data["screen_version"],
                         pc.PROVIDER_PRIVACY_SCREEN_VERSION)


# ---------------------------------------------------------------------- #
# §4a — the preflight hook: spend-cap record + first-use warning
# ---------------------------------------------------------------------- #

class PreflightHookTests(_ChainBase):
    def setUp(self):
        super().setUp()
        self.ledger = _tmp_ledger(self._tmp.name,
                                  monthly_cap_usd=10.0)
        self.ledger.record_turn(
            "cloud_text", "llama-3.3-70b-versatile",
            1000, 500, "exact", cost_usd=10.0)
        self._old_ledger = cth._COST_LEDGER
        cth._COST_LEDGER = self.ledger
        self.addCleanup(setattr, cth, "_COST_LEDGER", self._old_ledger)
        self.lines = []
        self._old_log = cth._log_line
        cth._log_line = self.lines.append
        self.addCleanup(setattr, cth, "_log_line", self._old_log)

    def test_cap_refusal_records_spend_cap_in_chain(self):
        with self.assertRaises(cth._GroqTurnError):
            cth._cost_preflight_or_raise(
                "llama-3.3-70b-versatile", "hello")
        entries = rf.read_events("spend-cap")
        self.assertEqual(len(entries), 1)
        data = entries[0]["data"]
        self.assertEqual(data["provider"], "groq")
        self.assertEqual(data["cap_usd"], 10.0)
        self.assertEqual(data["spent_usd"], 10.0)

    def test_first_use_warning_fires_once_before_first_billable_call(self):
        free = _tmp_ledger(self._tmp.name)
        free.set_rate("gpt-6.1-terra", 1.0, 5.0)
        cth._COST_LEDGER = free
        # Merged tree (Phase 11): _cost_preflight_or_raise runs
        # the per-provider cap gate first (R-18-4) — a billable
        # provider with NO cap is refused before the warning is
        # ever reached (pinned by test_phase11_byok's
        # test_billing_provider_without_cap_refuses_with_zero_requests).
        # The warning fires on the first passing call, so the cap
        # must be set for this test to reach it.
        with mock.patch.dict(os.environ,
                             {"OPENAI_MONTHLY_CAP_USD": "10"}):
            cth._cost_preflight_or_raise(
                "gpt-6.1-terra", "hello", provider="openai",
                billable=True)
            warnings = [ln for ln in self.lines
                        if "typical day" in ln]
            self.assertEqual(len(warnings), 1)
            self.assertIn("$0.07", warnings[0])
            # Second call: the gate passes, the warning does not repeat.
            cth._cost_preflight_or_raise(
                "gpt-6.1-terra", "hello", provider="openai",
                billable=True)
        self.assertEqual(len([ln for ln in self.lines
                              if "typical day" in ln]), 1)

    def test_free_provider_never_warns_at_the_hook(self):
        cth._COST_LEDGER = _tmp_ledger(self._tmp.name)
        cth._cost_preflight_or_raise(
            "llama-3.3-70b-versatile", "hello", provider="groq",
            billable=False)
        self.assertEqual([ln for ln in self.lines
                          if "typical day" in ln], [])


# ---------------------------------------------------------------------- #
# §4b — smart routing: decision + choice line
# ---------------------------------------------------------------------- #

class RoutingTests(unittest.TestCase):
    def test_simple_routes_fast(self):
        model, line = cth.route_choice("simple", "fast-m", "strong-m")
        self.assertEqual(model, "fast-m")
        self.assertEqual(line, cth.FAST_MODEL_LINE)

    def test_multi_step_routes_strong(self):
        model, line = cth.route_choice("multi-step", "fast-m",
                                       "strong-m")
        self.assertEqual(model, "strong-m")
        self.assertEqual(line, cth.STRONG_MODEL_LINE)

    def test_long_context_routes_strong(self):
        model, line = cth.route_choice("long-context", "fast-m",
                                       "strong-m")
        self.assertEqual(model, "strong-m")
        self.assertEqual(line, cth.STRONG_MODEL_LINE)

    def test_unknown_difficulty_fails_closed_to_fast(self):
        for difficulty in (None, "", "mystery", "MULTI STEP"):
            model, line = cth.route_choice(difficulty, "fast-m",
                                           "strong-m")
            self.assertEqual(model, "fast-m")
            self.assertEqual(line, cth.FAST_MODEL_LINE)

    def test_fast_failure_escalates_with_its_own_line(self):
        model, line = cth.route_choice("simple", "fast-m", "strong-m",
                                       failed_on_fast=True)
        self.assertEqual(model, "strong-m")
        self.assertEqual(line, cth.ESCALATED_MODEL_LINE)
        self.assertIn("fast model", line)

    def test_missing_leg_falls_back_to_the_other(self):
        self.assertEqual(
            cth.route_choice("simple", "", "strong-m")[0], "strong-m")
        self.assertEqual(
            cth.route_choice("multi-step", "fast-m", "")[0], "fast-m")

    def test_choice_lines_are_the_plan_lines(self):
        self.assertIn("fast model", cth.FAST_MODEL_LINE)
        self.assertIn("strong model", cth.STRONG_MODEL_LINE)
        self.assertIn("bigger one", cth.STRONG_MODEL_LINE)


class RoutingDifficultyTests(unittest.TestCase):
    def test_multi_step_structure_is_multi_step(self):
        cls = tcc.classify_turn("first do X then do Y")
        self.assertEqual(cls.kind, "multi_step")
        self.assertEqual(tcc.routing_difficulty(cls), "multi-step")

    def test_saved_plan_and_routine_are_multi_step(self):
        self.assertEqual(
            tcc.routing_difficulty("saved_plan"), "multi-step")
        self.assertEqual(
            tcc.routing_difficulty("routine"), "multi-step")

    def test_long_turn_is_long_context(self):
        self.assertEqual(
            tcc.routing_difficulty("conversation", "x" * 4000),
            "long-context")
        self.assertEqual(
            tcc.routing_difficulty("conversation", "x" * 3999),
            "simple")

    def test_short_conversation_is_simple(self):
        cls = tcc.classify_turn("what's 2+2?")
        self.assertEqual(tcc.routing_difficulty(cls, "what's 2+2?"),
                         "simple")


# ---------------------------------------------------------------------- #
# §4c — key endpoint allowlist (D-KEY-5) + in-memory rule (D-KEY-4)
# ---------------------------------------------------------------------- #

class KeyEndpointAllowlistTests(unittest.TestCase):
    def setUp(self):
        self._old_hosts = cth.key_endpoint_hosts()
        self.addCleanup(cth.set_key_endpoint_hosts,
                        list(self._old_hosts))

    def _fake_opener(self, status=200, body=b'{"ok": true}'):
        import io as _io

        class _Resp:
            def __init__(self):
                self._buf = _io.BytesIO(body)

            def getcode(self):
                return status

            def read(self):
                return self._buf.read()

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        class _Opener:
            def __init__(self):
                self.requests = []

            def open(self, req, timeout=None):
                self.requests.append(req)
                return _Resp()

        opener = _Opener()
        return opener

    def test_allowlisted_host_proceeds(self):
        opener = self._fake_opener()
        with mock.patch.object(cth, "_build_opener",
                               return_value=opener):
            status, parsed = cth._request_json(
                "GET", "https://api.groq.com/openai/v1/models",
                "k", None, 1)
        self.assertEqual(status, 200)
        self.assertEqual(parsed, {"ok": True})

    def test_key_to_other_host_is_refused_before_any_request(self):
        opener = self._fake_opener()
        with mock.patch.object(
                cth, "_build_opener",
                side_effect=AssertionError("must not open")):
            with self.assertRaises(ValueError) as ctx:
                cth._request_json(
                    "POST", "https://evil.example.com/v1/chat",
                    "sk-sentinel-key", {}, 1)
        self.assertIn("evil.example.com", str(ctx.exception))
        self.assertNotIn("sk-sentinel-key", str(ctx.exception))

    def test_keyless_request_to_other_host_is_unaffected(self):
        opener = self._fake_opener()
        with mock.patch.object(cth, "_build_opener",
                               return_value=opener):
            status, _ = cth._request_json(
                "GET", "https://evil.example.com/x", "", None, 1)
        self.assertEqual(status, 200)

    def test_set_hosts_replaces_and_validates(self):
        cth.set_key_endpoint_hosts(
            ["api.openai.com", "API.ANTHROPIC.COM"])
        self.assertEqual(cth.key_endpoint_hosts(),
                         frozenset({"api.openai.com",
                                    "api.anthropic.com"}))
        with self.assertRaises(ValueError):
            cth.set_key_endpoint_hosts(["api.groq.com", ""])
        with self.assertRaises(ValueError):
            cth.set_key_endpoint_hosts([])


class KeyInMemoryTests(unittest.TestCase):
    """D-KEY-4: a key lives only for the call that needs it —
    no module-global cache, no key in a log/exception path, one
    os.environ export (the legacy .env path, being migrated by
    Phase 11 §5a). A new key-holding site fails this suite."""

    _CLOUD_MODULES = (
        "core/voice/cloud_text_helpers.py",
        "core/voice/cloud_text_lifecycle.py",
        "core/voice/cloud_text_goal.py",
    )

    def test_no_module_global_holds_a_key(self):
        # Module-level assignments whose name contains "key":
        # only the fixed message constant and the allowlist
        # (hosts, not keys) may exist.
        allowed = {"NO_KEY_STATUS", "_KEY_ENDPOINT_HOSTS"}
        found = {}
        for rel in self._CLOUD_MODULES:
            src = (ROOT / rel).read_text(encoding="utf-8")
            for match in re.finditer(
                    r"^([A-Za-z_][A-Za-z0-9_]*)\s*(?::[^=\n]*)?=",
                    src, re.M):
                name = match.group(1)
                if "key" in name.lower():
                    found.setdefault(name, []).append(rel)
        self.assertEqual(set(found), allowed,
                         "new key-named module global: %s" % found)

    def test_key_never_written_to_os_environ_except_legacy_path(self):
        # The os.environ key exports in the tree are BOTH in
        # core/config.py: save_api_key (the .env path Phase 11
        # §5a migrates) and the keyring-to-environ sync on load
        # (Phase 11: the Gemini key read back from the keyring
        # into os.environ + the config singleton so existing
        # GEMINI_API_KEY consumers work). Same file, same env
        # var, same key — not a second key path. Any site outside
        # config.py is a second key path and fails this test.
        pattern = re.compile(
            r"os\.environ\[[^\]]*KEY[^\]]*\]\s*=")
        sites = []
        for path in sorted((ROOT / "core").rglob("*.py")):
            src = path.read_text(encoding="utf-8")
            for line in src.splitlines():
                if pattern.search(line):
                    sites.append(str(path.relative_to(ROOT)))
        self.assertEqual(sites, ["core/config.py", "core/config.py"],
                         "os.environ key exports outside config.py: "
                         "%s" % sites)

    def test_log_lines_never_format_a_key_value(self):
        # A _log_line call that formats a variable named `key`
        # would echo the key into activity.log. The one hit
        # today is a fixed string ("no Groq API key
        # configured") — no formatting, no value.
        bad = []
        for rel in self._CLOUD_MODULES:
            src = (ROOT / rel).read_text(encoding="utf-8")
            for line in src.splitlines():
                if "_log_line" not in line:
                    continue
                if re.search(r"\{key|str\(key|%\s*key|\+ key|key\}",
                             line):
                    bad.append("%s: %s" % (rel, line.strip()))
        self.assertEqual(bad, [], "log lines formatting a key: %s"
                         % bad)

    def test_sentinel_key_is_sent_but_never_echoed(self):
        sentinel = "sk-sentinel-KEY-12345"
        seen = {}

        class _Opener:
            def open(self, req, timeout=None):
                seen["auth"] = req.get_header("Authorization")
                raise urllib.error.HTTPError(
                    "https://api.groq.com/test", 401,
                    "Unauthorized", {}, io.BytesIO(b'{"error": {}}'))

        with mock.patch.object(cth, "_build_opener",
                               return_value=_Opener()):
            status, parsed = cth._request_json(
                "POST", "https://api.groq.com/test",
                sentinel, {}, 1)
        # The key IS sent (Bearer header), correctly.
        self.assertEqual(seen["auth"], "Bearer " + sentinel)
        # And it is never echoed back in the result.
        self.assertEqual(status, 401)
        self.assertNotIn(sentinel, repr(parsed))
        self.assertNotIn(sentinel, repr(status))


# ---------------------------------------------------------------------- #
# §4e — plain-language provider errors + one-tap key self-test
# ---------------------------------------------------------------------- #

_OPENAI_ROW = {
    "display": "OpenAI",
    "console_url": "https://platform.openai.com",
    "key_url": "https://platform.openai.com/api-keys",
    "models_url": "https://api.openai.com/v1/models",
    "key_env": "OPENAI_API_KEY",
    "default_model": "gpt-6.1-terra",
}


class TranslateErrorTests(unittest.TestCase):
    def test_auth_401_has_no_code_and_names_the_fix(self):
        kind, sentence, fix = cth.translate_provider_error(
            "openai", 401, provider_row=_OPENAI_ROW)
        self.assertEqual(kind, "auth")
        self.assertIn("OpenAI", sentence)
        self.assertNotIn("401", sentence)
        self.assertIn("Settings", fix)
        self.assertIn("one tap", fix)

    def test_auth_403_is_auth(self):
        self.assertEqual(
            cth.translate_provider_error("groq", 403)[0], "auth")

    def test_bare_429_names_both_possibilities(self):
        kind, sentence, fix = cth.translate_provider_error(
            "openai", 429, provider_row=_OPENAI_ROW)
        self.assertEqual(kind, "quota")
        self.assertIn("out of credit", sentence)
        self.assertIn("try again", fix)

    def test_429_insufficient_quota_is_out_of_credit(self):
        kind, sentence, fix = cth.translate_provider_error(
            "openai", 429,
            parsed={"error": {"code": "insufficient_quota"}},
            provider_row=_OPENAI_ROW)
        self.assertEqual(kind, "quota")
        self.assertIn("Out of credit", sentence)
        self.assertIn("platform.openai.com", fix)
        self.assertIn("local brain", fix)

    def test_429_rate_limit_is_try_again(self):
        kind, sentence, fix = cth.translate_provider_error(
            "openai", 429,
            parsed={"error": {"code": "rate_limit_exceeded"}},
            provider_row=_OPENAI_ROW)
        self.assertEqual(kind, "quota")
        self.assertIn("rate limit", sentence)
        self.assertIn("Give it a moment", fix)

    def test_404_model_names_the_model(self):
        kind, sentence, fix = cth.translate_provider_error(
            "openai", 404, model="gpt-9", provider_row=_OPENAI_ROW)
        self.assertEqual(kind, "model")
        self.assertIn("gpt-9", sentence)
        self.assertIn("Pick another model", fix)

    def test_5xx_and_transport_errors_are_network(self):
        for error in (500, 503):
            kind, sentence, fix = cth.translate_provider_error(
                "groq", error)
            self.assertEqual(kind, "network", error)
            self.assertIn("having trouble", sentence)
            self.assertNotIn("check your connection", sentence.lower())
        for error in (urllib.error.URLError("dns fail"),
                      OSError("conn reset")):
            kind, sentence, fix = cth.translate_provider_error(
                "groq", error)
            self.assertEqual(kind, "network", error)
            self.assertIn("Couldn't reach Groq", sentence)

    def test_200_malformed_reply_is_unknown(self):
        kind, sentence, fix = cth.translate_provider_error(
            "groq", 200)
        self.assertEqual(kind, "unknown")
        self.assertIn("couldn't read", sentence)
        self.assertIn("nothing was run", sentence)

    def test_str_kind_passes_through(self):
        self.assertEqual(
            cth.translate_provider_error("gemini", "auth")[0],
            "auth")
        self.assertEqual(
            cth.translate_provider_error("gemini", "quota")[0],
            "quota")

    def test_no_sentence_contains_a_provider_code(self):
        shapes = [(401, None), (403, None), (429, None),
                  (429, {"error": {"code": "insufficient_quota"}}),
                  (429, {"error": {"code": "rate_limit_exceeded"}}),
                  (404, None), (500, None), (200, None),
                  (urllib.error.URLError("x"), None),
                  ("library", None), ("mystery-kind", None)]
        for error, parsed in shapes:
            _kind, sentence, fix = cth.translate_provider_error(
                "openai", error, parsed=parsed,
                provider_row=_OPENAI_ROW)
            for code in ("401", "403", "429", "404", "500",
                         "HTTP", "Unauthorized"):
                self.assertNotIn(code, sentence, (error, parsed))
            self.assertNotIn("http", fix.lower())

    def test_display_falls_back_to_provider_id(self):
        _kind, sentence, _fix = cth.translate_provider_error(
            "mistral", 401)
        self.assertIn("mistral", sentence)


class KeySelfTestTests(_ChainBase):
    def setUp(self):
        super().setUp()
        self._old_hosts = cth.key_endpoint_hosts()
        self.addCleanup(cth.set_key_endpoint_hosts,
                        list(self._old_hosts))
        # No ambient keys leak into the self-test.
        for key in ("GROQ_API_KEY", "OPENAI_API_KEY"):
            os.environ.pop(key, None)

    def _groq_key_env(self, sentinel):
        return mock.patch.dict(os.environ,
                               {"GROQ_API_KEY": sentinel})

    def test_groq_no_key_returns_auth_and_records_nothing(self):
        ok, kind, sentence = cth.test_provider_key("groq")
        self.assertFalse(ok)
        self.assertEqual(kind, "auth")
        self.assertEqual(sentence, "No API key to test.")
        self.assertEqual(
            [e for e in rf.read_ledger()
             if e["data"].get("what") == "key-test"], [])

    def test_groq_key_ok_names_the_model_and_records_egress(self):
        sentinel = "sk-sentinel-groq-1"
        with self._groq_key_env(sentinel), mock.patch.object(
                cth, "_get_json",
                return_value=(200, {"data": [
                    {"id": "llama-3.3-70b-versatile"},
                    {"id": "llama-3.1-8b-instant"}]})):
            ok, kind, sentence = cth.test_provider_key("groq")
        self.assertTrue(ok)
        self.assertEqual(kind, "ok")
        self.assertIn("llama-3.3-70b-versatile", sentence)
        self.assertNotIn(sentinel, sentence)
        entries = [e for e in rf.read_ledger()
                   if e["data"].get("what") == "key-test"]
        self.assertEqual(len(entries), 1)

    def test_groq_key_rejected_is_auth(self):
        with self._groq_key_env("sk-bad"), mock.patch.object(
                cth, "_get_json",
                return_value=(401, {"error": {"message": "bad"}})):
            ok, kind, sentence = cth.test_provider_key("groq")
        self.assertFalse(ok)
        self.assertEqual(kind, "auth")

    def test_generic_row_ok_names_default_model_availability(self):
        sentinel = "sk-sentinel-openai-1"
        row = dict(_OPENAI_ROW)
        with mock.patch.dict(os.environ,
                             {"OPENAI_API_KEY": sentinel}), \
                mock.patch.object(
                    cth, "_get_json",
                    return_value=(200, {"data": [
                        {"id": "gpt-6.1-terra"},
                        {"id": "gpt-6-luna"}]})):
            ok, kind, sentence = cth.test_provider_key(
                "openai", provider_row=row)
        self.assertTrue(ok)
        self.assertIn("gpt-6.1-terra is available on this key",
                      sentence)
        self.assertNotIn(sentinel, sentence)

    def test_generic_row_default_missing_says_so(self):
        row = dict(_OPENAI_ROW)
        with mock.patch.dict(os.environ,
                             {"OPENAI_API_KEY": "sk-x"}), \
                mock.patch.object(
                    cth, "_get_json",
                    return_value=(200, {"data": [
                        {"id": "gpt-6-luna"}]})):
            ok, kind, sentence = cth.test_provider_key(
                "openai", provider_row=row)
        self.assertTrue(ok)
        self.assertIn("isn't in the list", sentence)

    def test_generic_row_429_quota_is_translated(self):
        row = dict(_OPENAI_ROW)
        with mock.patch.dict(os.environ,
                             {"OPENAI_API_KEY": "sk-x"}), \
                mock.patch.object(
                    cth, "_get_json",
                    return_value=(429, {"error": {
                        "code": "insufficient_quota"}})):
            ok, kind, sentence = cth.test_provider_key(
                "openai", provider_row=row)
        self.assertFalse(ok)
        self.assertEqual(kind, "quota")
        self.assertIn("Out of credit", sentence)

    def test_generic_row_no_key_records_nothing(self):
        ok, kind, sentence = cth.test_provider_key(
            "openai", provider_row=dict(_OPENAI_ROW))
        self.assertFalse(ok)
        self.assertEqual(kind, "auth")
        self.assertIn("No OpenAI key saved", sentence)
        self.assertEqual(
            [e for e in rf.read_ledger()
             if e["data"].get("what") == "key-test"], [])

    def test_unknown_provider_without_a_row_is_unknown(self):
        ok, kind, sentence = cth.test_provider_key("mystery")
        self.assertFalse(ok)
        self.assertEqual(kind, "unknown")
        self.assertIn("No key test is wired", sentence)

    def test_gemini_not_signed_in_is_auth(self):
        with mock.patch("core.gemini_oauth.is_signed_in",
                        return_value=False):
            ok, kind, sentence = cth.test_provider_key("gemini")
        self.assertFalse(ok)
        self.assertEqual(kind, "auth")
        self.assertIn("Not signed in", sentence)

    def test_gemini_signed_in_returns_validate_token_result(self):
        with mock.patch("core.gemini_oauth.is_signed_in",
                        return_value=True), \
                mock.patch("core.gemini_oauth.validate_token",
                           return_value=(True, "ok",
                                         "Model 'x' is available.")):
            ok, kind, sentence = cth.test_provider_key("gemini")
        self.assertTrue(ok)
        self.assertEqual(kind, "ok")
        entries = [e for e in rf.read_ledger()
                   if e["data"].get("what") == "key-test"]
        self.assertEqual(len(entries), 1)


# ---------------------------------------------------------------------- #
# §4f — provider privacy rows
# ---------------------------------------------------------------------- #

class ProviderPrivacyRowTests(unittest.TestCase):
    def test_built_in_rows_are_local_then_gemini(self):
        rows = pc.provider_privacy_rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["provider"], "local")
        self.assertEqual(rows[1]["provider"], "gemini")
        self.assertIn("local-first", rows[0]["recommendation"])
        self.assertEqual(rows[1]["recommendation"], "")

    def test_every_row_has_every_column(self):
        registry = {
            "openai": {"display": "OpenAI",
                       "cost_line": "You pay OpenAI directly.",
                       "data_note": "Prompt text goes to OpenAI.",
                       "retention": "OpenAI retains API data."},
            "xai": {"display": "xAI Grok",
                    "cost_line": "You pay xAI directly.",
                    "data_note": "Prompt text goes to xAI's "
                                 "servers (China — jurisdiction "
                                 "named plainly).",
                    "retention": "xAI retains requests 30 days."},
            "mystery": {"display": "Mystery"},
        }
        rows = pc.provider_privacy_rows(registry)
        self.assertEqual(len(rows), 5)
        for row in rows:
            self.assertEqual(set(row), set(pc.PROVIDER_PRIVACY_COLUMNS),
                             row)

    def test_gemini_retention_is_googles_words_dated(self):
        rows = pc.provider_privacy_rows()
        stored = rows[1]["stored"]
        self.assertIn("Google says", stored)
        self.assertIn("55 days", stored)
        self.assertIn("2026-10-18", stored)
        self.assertIn("free-tier", stored)

    def test_registry_retention_is_prefixed_with_the_provider(self):
        rows = pc.provider_privacy_rows({
            "openai": {"display": "OpenAI",
                       "cost_line": "You pay OpenAI directly.",
                       "data_note": "Prompt text goes to OpenAI.",
                       "retention": "OpenAI retains API data."}})
        self.assertIn("OpenAI says: OpenAI retains API data.",
                      rows[2]["stored"])

    def test_missing_retention_renders_not_stated(self):
        rows = pc.provider_privacy_rows({
            "mystery": {"display": "Mystery"}})
        self.assertEqual(rows[2]["stored"], pc.RETENTION_NOT_STATED)

    def test_region_rides_the_where_column(self):
        rows = pc.provider_privacy_rows({
            "xai": {"display": "xAI Grok",
                    "cost_line": "You pay xAI directly.",
                    "data_note": "Prompt text goes to xAI's "
                                 "servers (China — jurisdiction "
                                 "named plainly).",
                    "retention": "xAI retains requests 30 days."}})
        self.assertIn("China", rows[2]["where"])
        self.assertIn("xAI Grok's servers", rows[2]["where"])

    def test_no_row_contains_a_banned_phrase(self):
        registry = {
            "openai": {"display": "OpenAI",
                       "cost_line": "You pay OpenAI directly.",
                       "data_note": "Prompt text goes to OpenAI.",
                       "retention": "OpenAI retains API data."},
            "claude": {"display": "Anthropic Claude",
                       "cost_line": "You pay Anthropic directly.",
                       "data_note": "Prompt text goes to Anthropic.",
                       "retention": "Anthropic retains API data."},
        }
        rows = pc.provider_privacy_rows(registry)
        text = " ".join(
            str(value) for row in rows for value in row.values())
        for phrase in pc.BANNED_PHRASES:
            self.assertNotIn(phrase, text, phrase)


# ---------------------------------------------------------------------- #
# R-18-6 — Doctor warns on a stale price table
# ---------------------------------------------------------------------- #

class PriceTableFreshnessTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        (self.root / "core").mkdir()
        self._old_root = doctor.ROOT
        doctor.ROOT = self.root
        self.addCleanup(setattr, doctor, "ROOT", self._old_root)
        self.reports = []
        self._old_report = doctor.report
        doctor.report = lambda *args: self.reports.append(args)
        self.addCleanup(setattr, doctor, "report", self._old_report)

    def _write_table(self, checked_date=None, raw=None):
        path = self.root / "core" / "byok_price_table.json"
        if raw is not None:
            path.write_text(raw, encoding="utf-8")
        else:
            path.write_text(json.dumps(
                {"version": 1, "checked_date": checked_date,
                 "providers": {"claude": {"rate_in_per_m": 2.0,
                                          "rate_out_per_m": 10.0}}}),
                encoding="utf-8")

    def _statuses(self):
        # report() is called as report(status, label, ...).
        return [args[0] for args in self.reports]

    def test_no_table_is_pass_not_a_warning(self):
        doctor.check_price_table_freshness()
        self.assertEqual(self._statuses(), ["PASS"])
        self.assertIn("doesn't arise", self.reports[0][2])

    def test_fresh_table_passes(self):
        today = datetime.date.today().isoformat()
        self._write_table(today)
        doctor.check_price_table_freshness()
        self.assertEqual(self._statuses(), ["PASS"])

    def test_ninety_days_is_fresh_ninety_one_is_stale(self):
        today = datetime.date.today()
        self._write_table((today - datetime.timedelta(days=90))
                          .isoformat())
        doctor.check_price_table_freshness()
        self.assertEqual(self._statuses(), ["PASS"])
        self.reports.clear()
        self._write_table((today - datetime.timedelta(days=91))
                          .isoformat())
        doctor.check_price_table_freshness()
        self.assertEqual(self._statuses(), ["WARN"])

    def test_missing_or_unparseable_date_is_stale(self):
        self._write_table(None)
        doctor.check_price_table_freshness()
        self.assertEqual(self._statuses(), ["WARN"])
        self.reports.clear()
        self._write_table("not-a-date")
        doctor.check_price_table_freshness()
        self.assertEqual(self._statuses(), ["WARN"])

    def test_unreadable_json_is_warn(self):
        self._write_table(raw="{not json")
        doctor.check_price_table_freshness()
        self.assertEqual(self._statuses(), ["WARN"])


if __name__ == "__main__":
    unittest.main()
