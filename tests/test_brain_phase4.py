"""Brain track Phase 4 (2026-12-07) — launch-week readiness.

What this suite proves (code-only, $0, fixtures only — no network,
no real key, no real clock sleeps):

* Slice 4a(i) — the USD-cap preflight is configurable WITHOUT a code
  change: the caps are constructor args / VYUK_COST_* env vars
  (CostLedger.from_env). Changing the env changes preflight()'s
  binding_cap_usd; with no caps set there is no binding cap.
* Slice 4a(ii) — the billing-mode flag (VYUK_BILLING_MODE, "free" /
  "paid", read at call time) swaps the "free allowance" wording to
  paid wording at all three sites the build can touch: the quota
  sentence (quota_fallback_message), the ledger warnings
  (cloud_request_status), and the privacy copy (the Gemini row /
  disclosure). Flag off -> free wording, flag on -> paid wording,
  no "free" anywhere in the paid wording. The BYOK sentence never
  named the free tier and is untouched by the flag. The GUI
  fallback line reuses the proxy's own sentence, so it swaps too.
* Slice 4a(iii) — the persisted daily-request cap accepts a new
  launch value: set it to a fixture launch value (25), a fresh
  ledger reads it back, and the router honors it (25 turns ->
  local, 24 -> cloud allowed).
* Slice 4b(i) — SIMULATED EXHAUSTION, in-cell: a seeded
  cloud_quota_blocked.json with today's Pacific date sends the
  brain straight to local with the pool-empty message (free and
  paid variants); a stale date does not block.

What this suite does NOT prove (still owed, honestly):

* The onboarding allowance hint (gui/onboarding_pages.py:909) is
  NOT swapped here: the installer track owns that file and it is
  a literal in a forbidden file. It is the one wording site this
  phase cannot cover — recorded in the report with its exact
  file:line and replacement wording.
* A live 429, a real Windows render, or the Console-side billing
  switch (rehearsals 4b-ii/iii/iv and check 4c are owner steps /
  launch-week checks, prepared in the report, not run here).
* The known gaps carried forward: (a) the text-path 429
  (make_summariser -> generate_content raising) does not flow
  through _forward_status, so the backoff does not cover it;
  (b) the BYOK attribution limit (the count/cap bind BYOK
  cloud-text turns too — no provider column).
"""

from __future__ import annotations

import asyncio
import ast
import json
import os
import pathlib
import sys
import tempfile
import unittest
from datetime import date, timedelta
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.brain.brain import BrainSession  # noqa: E402
from core.brain import brain_session_core as bsc  # noqa: E402
from core.brain.brain_session_core import (  # noqa: E402
    QUOTA_FALLBACK_MESSAGE,
    QUOTA_FALLBACK_MESSAGE_PAID,
    _write_quota_blocked_day,
    fallback_message_for_kind,
    quota_fallback_message,
)
from core.brain.cloud_failure import (  # noqa: E402
    BILLING_MODE_ENV,
    billing_mode,
    cap_hit_message,
    is_paid_billing,
)
from core.cost_ledger import CostLedger  # noqa: E402
from core.provider_identity import Engine  # noqa: E402
from core import privacy_copy as pc  # noqa: E402
from core import query_routing as qr  # noqa: E402

HARD = ("Explain step by step how to compare the pros and cons of "
        "investing in index funds versus individual stocks, and "
        "calculate the expected return for a 10-year horizon with "
        "monthly contributions, showing your working in detail")
TRIVIAL = "what time is it"
ALL = {"quality": True, "balanced": True, "lite": True}

# Fixture launch value for slice 4a(iii): NOT the launch cap — the
# real launch value comes from the launch-time measurement (Phase
# 0a pool + 0b drain). 25 is a fixture that proves the persisted
# setting accepts a new value and the router honors it.
FIXTURE_LAUNCH_CAP = 25


def _record(ledger, brain, ts=None):
    return ledger.record_turn(
        brain, "gemini-3.8-live", 10, 5,
        measurement="estimated", cost_usd=None, ts=ts)


def _free_env():
    """Env with the billing flag forced off, so a test never
    inherits the shell."""
    return {BILLING_MODE_ENV: "free"}


# ------------------------------------------------------------------
# Slice 4a(ii) — the flag itself
# ------------------------------------------------------------------

class TestBillingModeFlag(unittest.TestCase):
    def test_default_is_free(self):
        with mock.patch.dict(os.environ, _free_env(), clear=False):
            os.environ.pop(BILLING_MODE_ENV, None)
            self.assertEqual(billing_mode(), "free")
            self.assertFalse(is_paid_billing())

    def test_env_paid_selects_paid(self):
        self.assertEqual(
            billing_mode(environ={BILLING_MODE_ENV: "paid"}), "paid")
        self.assertTrue(
            is_paid_billing(environ={BILLING_MODE_ENV: "paid"}))

    def test_env_value_is_case_and_space_tolerant(self):
        self.assertEqual(
            billing_mode(environ={BILLING_MODE_ENV: "  PAID "}),
            "paid")

    def test_env_garbage_is_free_never_paid(self):
        # A typo must never silently claim paid billing.
        for raw in ("banana", "1", "true", "yes", ""):
            self.assertEqual(
                billing_mode(environ={BILLING_MODE_ENV: raw}), "free",
                msg=raw)
            self.assertFalse(
                is_paid_billing(environ={BILLING_MODE_ENV: raw}))

    def test_explicit_wins_over_env(self):
        self.assertEqual(
            billing_mode(explicit="paid",
                         environ={BILLING_MODE_ENV: "free"}), "paid")
        self.assertEqual(
            billing_mode(explicit="free",
                         environ={BILLING_MODE_ENV: "paid"}), "free")

    def test_flag_is_read_from_the_environment_at_call_time(self):
        # The launch switch is an env flip, not a code change:
        # the same process sees the swap.
        with mock.patch.dict(os.environ, _free_env()):
            os.environ.pop(BILLING_MODE_ENV, None)
            self.assertEqual(billing_mode(), "free")
            os.environ[BILLING_MODE_ENV] = "paid"
            self.assertEqual(billing_mode(), "paid")
            self.assertTrue(is_paid_billing())
            del os.environ[BILLING_MODE_ENV]
            self.assertEqual(billing_mode(), "free")


# ------------------------------------------------------------------
# Slice 4a(ii) — the quota sentence swaps
# ------------------------------------------------------------------

class TestQuotaSentenceBillingSwap(unittest.TestCase):
    def test_free_default_is_the_pinned_sentence(self):
        with mock.patch.dict(os.environ, _free_env()):
            self.assertEqual(quota_fallback_message(),
                             QUOTA_FALLBACK_MESSAGE)
            self.assertEqual(quota_fallback_message("gemini"),
                             QUOTA_FALLBACK_MESSAGE)
            self.assertEqual(quota_fallback_message("groq"),
                             QUOTA_FALLBACK_MESSAGE)

    def test_paid_flag_swaps_the_sentence(self):
        with mock.patch.dict(os.environ,
                             {BILLING_MODE_ENV: "paid"}):
            self.assertEqual(quota_fallback_message(),
                             QUOTA_FALLBACK_MESSAGE_PAID)
            self.assertEqual(quota_fallback_message("gemini"),
                             QUOTA_FALLBACK_MESSAGE_PAID)

    def test_explicit_billing_mode_swaps_without_env(self):
        self.assertEqual(quota_fallback_message(billing_mode="paid"),
                         QUOTA_FALLBACK_MESSAGE_PAID)
        self.assertEqual(quota_fallback_message(billing_mode="free"),
                         QUOTA_FALLBACK_MESSAGE)

    def test_paid_sentence_names_no_free_tier(self):
        self.assertNotIn("free", QUOTA_FALLBACK_MESSAGE_PAID.lower())
        self.assertIn("cloud allowance is used up",
                      QUOTA_FALLBACK_MESSAGE_PAID)
        # Same reset clause: the Pacific-day block is the same
        # mechanism on either tier.
        self.assertIn("midnight Pacific", QUOTA_FALLBACK_MESSAGE_PAID)
        self.assertNotEqual(QUOTA_FALLBACK_MESSAGE_PAID,
                            QUOTA_FALLBACK_MESSAGE)

    def test_byok_sentence_is_untouched_by_the_flag(self):
        # The BYOK sentence never named the free tier, so the
        # flag must leave it alone (and the count/cap BYOK
        # attribution limit is a separate known gap, not this).
        free = quota_fallback_message(Engine.OPENAI,
                                      billing_mode="free")
        paid = quota_fallback_message(Engine.OPENAI,
                                      billing_mode="paid")
        self.assertEqual(free, paid)
        self.assertIn("rate limit", paid)
        self.assertNotIn("free", paid.lower())

    def test_fallback_message_for_kind_passes_the_flag_through(self):
        self.assertEqual(
            fallback_message_for_kind("quota", billing_mode="paid"),
            QUOTA_FALLBACK_MESSAGE_PAID)
        self.assertEqual(
            fallback_message_for_kind("quota", billing_mode="free"),
            QUOTA_FALLBACK_MESSAGE)
        with mock.patch.dict(os.environ,
                             {BILLING_MODE_ENV: "paid"}):
            self.assertEqual(fallback_message_for_kind("quota"),
                             QUOTA_FALLBACK_MESSAGE_PAID)


# ------------------------------------------------------------------
# Slice 4a(ii) — the ledger warnings swap
# ------------------------------------------------------------------

class TestLedgerWarningsBillingSwap(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = pathlib.Path(self._tmp.name) / "ledger.sqlite3"

    def _ledger_at(self, used, budget=10):
        ledger = CostLedger(db_path=self.path,
                            daily_cloud_request_budget=budget)
        for _ in range(used):
            _record(ledger, "live")
        return ledger

    def test_warn_warning_free_names_the_free_allowance(self):
        with mock.patch.dict(os.environ, _free_env()):
            status = self._ledger_at(8).cloud_request_status()
        self.assertEqual(status["action"], "warn")
        self.assertIn("free cloud allowance", status["warning"])
        self.assertIn("8 of about 10", status["warning"])

    def test_warn_warning_paid_names_no_free_tier(self):
        with mock.patch.dict(os.environ,
                             {BILLING_MODE_ENV: "paid"}):
            status = self._ledger_at(8).cloud_request_status()
        self.assertEqual(status["action"], "warn")
        self.assertNotIn("free", status["warning"].lower())
        self.assertIn("cloud allowance", status["warning"])
        self.assertIn("8 of about 10", status["warning"])
        self.assertIn("midnight Pacific", status["warning"])

    def test_warn_warning_explicit_param_beats_env(self):
        with mock.patch.dict(os.environ,
                             {BILLING_MODE_ENV: "paid"}):
            status = self._ledger_at(8).cloud_request_status(
                billing_mode="free")
        self.assertIn("free cloud allowance", status["warning"])
        with mock.patch.dict(os.environ, _free_env()):
            status = self._ledger_at(8).cloud_request_status(
                billing_mode="paid")
        self.assertNotIn("free", status["warning"].lower())

    def test_over_warning_paid_names_no_free_tier(self):
        # The "over" warning is the cap-hit sentence (which never
        # named the free tier) plus the honest-limit note — the
        # note is the part that swaps.
        with mock.patch.dict(os.environ,
                             {BILLING_MODE_ENV: "paid"}):
            status = self._ledger_at(10).cloud_request_status()
        self.assertEqual(status["action"], "over")
        self.assertNotIn("free", status["warning"].lower())
        self.assertIn("You've used 10 of your 10 cloud turns",
                      status["warning"])
        self.assertTrue(cap_hit_message(10, 10).startswith(
            "You've used 10 of your 10 cloud turns for today - "
            "local brain until midnight Pacific."))
        self.assertIn("own provider key", cap_hit_message(10, 10))

    def test_over_warning_free_keeps_the_honest_limit_note(self):
        with mock.patch.dict(os.environ, _free_env()):
            status = self._ledger_at(10).cloud_request_status()
        self.assertEqual(status["action"], "over")
        self.assertIn("free allowance", status["warning"])

    def test_comfortable_count_warns_nothing_either_way(self):
        with mock.patch.dict(os.environ,
                             {BILLING_MODE_ENV: "paid"}):
            status = self._ledger_at(2).cloud_request_status()
        self.assertEqual(status["action"], "ok")
        self.assertIsNone(status["warning"])


# ------------------------------------------------------------------
# Slice 4a(ii) — the privacy copy swaps
# ------------------------------------------------------------------

class TestPrivacyCopyBillingSwap(unittest.TestCase):
    def test_free_disclosure_is_the_pinned_notice(self):
        with mock.patch.dict(os.environ, _free_env()):
            self.assertEqual(pc.gemini_cloud_disclosure(),
                             pc.FREE_CLOUD_NOT_GUARANTEED)
        self.assertIn(pc.FREE_TIER_PROMPT_USE_NOTICE,
                      pc.FREE_CLOUD_NOT_GUARANTEED)

    def test_paid_disclosure_names_no_free_tier(self):
        with mock.patch.dict(os.environ,
                             {BILLING_MODE_ENV: "paid"}):
            self.assertEqual(pc.gemini_cloud_disclosure(),
                             pc.PAID_CLOUD_NOT_GUARANTEED)
        self.assertNotIn("free", pc.PAID_CLOUD_NOT_GUARANTEED.lower())
        self.assertNotIn("free tier",
                         pc.PAID_CLOUD_NOT_GUARANTEED.lower())
        self.assertIn("billing turned on",
                      pc.PAID_CLOUD_NOT_GUARANTEED)
        # The single-app dependency stays: billing buys no
        # second Google app.
        self.assertIn("one Google app", pc.PAID_CLOUD_NOT_GUARANTEED)
        self.assertIn("not guaranteed", pc.PAID_CLOUD_NOT_GUARANTEED)

    def test_paid_row_names_no_free_tier_anywhere(self):
        with mock.patch.dict(os.environ,
                             {BILLING_MODE_ENV: "paid"}):
            row = pc.gemini_privacy_row()
        for key in ("display", "cost", "stored"):
            self.assertNotIn("free", row[key].lower(), msg=key)
        self.assertIn("paid", row["cost"].lower())
        self.assertIn("billing turned on", row["cost"])
        self.assertIn("not used to improve", row["stored"])
        self.assertEqual(row["provider"], "gemini")
        self.assertEqual(row["where"], "Google's servers")

    def test_free_row_is_unchanged(self):
        with mock.patch.dict(os.environ, _free_env()):
            row = pc.gemini_privacy_row()
        self.assertEqual(row, pc.GEMINI_PRIVACY_ROW)
        self.assertIn(pc.FREE_CLOUD_NOT_GUARANTEED, row["cost"])
        self.assertIn(pc.FREE_TIER_PROMPT_USE_NOTICE, row["cost"])

    def test_provider_rows_default_still_free(self):
        # Every existing caller passes no billing mode: the
        # default (flag unset) is the free row, unchanged.
        with mock.patch.dict(os.environ, _free_env()):
            os.environ.pop(BILLING_MODE_ENV, None)
            rows = pc.provider_privacy_rows()
        gemini = [r for r in rows if r["provider"] == "gemini"][0]
        self.assertIn(pc.FREE_CLOUD_NOT_GUARANTEED, gemini["cost"])

    def test_provider_rows_paid_swaps_the_gemini_row_only(self):
        rows = pc.provider_privacy_rows(billing_mode="paid")
        gemini = [r for r in rows if r["provider"] == "gemini"][0]
        local = [r for r in rows if r["provider"] == "local"][0]
        self.assertNotIn("free", gemini["cost"].lower())
        self.assertNotIn("free", gemini["display"].lower())
        # The local row is untouched by the flag.
        self.assertEqual(local, pc.LOCAL_PRIVACY_ROW)

    def test_gemini_row_returns_a_copy(self):
        row = pc.gemini_privacy_row(billing_mode="paid")
        row["cost"] = "mutated"
        self.assertNotEqual(pc.GEMINI_PRIVACY_ROW["cost"], "mutated")


# ------------------------------------------------------------------
# Slice 4a(ii) — the GUI fallback line reuses the swapped sentence
# ------------------------------------------------------------------

class TestGuiFallbackBillingSwap(unittest.TestCase):
    def _friendly_fallback(self):
        src = (ROOT / "gui" / "window_widgets_helpers.py").read_text(
            encoding="utf-8")
        tree = ast.parse(src)
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) \
                    and node.name == "_friendly_fallback":
                body = ast.get_source_segment(src, node)
                break
        else:
            self.fail("_friendly_fallback not found")
        namespace: dict = {}
        exec(body, namespace)  # noqa: S102 — test-only, own tree
        return namespace["_friendly_fallback"]

    def test_free_reason_keeps_the_pinned_line(self):
        friendly = self._friendly_fallback()
        out = friendly(QUOTA_FALLBACK_MESSAGE)
        self.assertIn("The free cloud allowance is used up", out)
        self.assertIn("midnight Pacific", out)
        self.assertIn("on-device brain", out)
        self.assertIn("tomorrow", out)

    def test_paid_reason_names_no_free_tier(self):
        friendly = self._friendly_fallback()
        out = friendly(QUOTA_FALLBACK_MESSAGE_PAID)
        self.assertTrue(
            out.startswith("The cloud allowance is used up"), msg=out)
        self.assertNotIn("free", out.lower())
        self.assertIn("midnight Pacific", out)
        self.assertIn("tomorrow", out)

    def test_raw_status_keeps_the_canonical_free_sentence(self):
        # A bare 429 carries no sentence to reuse: the GUI keeps
        # the canonical free-tier line (the proxy always sends
        # the sentence in production, so this is the fallback,
        # not the source of truth).
        friendly = self._friendly_fallback()
        out = friendly("ERROR: 429 too many requests")
        self.assertIn("The free cloud allowance is used up", out)


# ------------------------------------------------------------------
# Slice 4a(i) — the USD-cap preflight is configurable, no code change
# ------------------------------------------------------------------

class TestPreflightConfigurable(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = pathlib.Path(self._tmp.name) / "ledger.sqlite3"

    def _env_caps(self, daily=None, monthly=None, per_turn=None):
        env = {}
        if daily is not None:
            env["VYUK_COST_DAILY_CAP_USD"] = daily
        if monthly is not None:
            env["VYUK_COST_MONTHLY_CAP_USD"] = monthly
        if per_turn is not None:
            env["VYUK_COST_PER_TURN_CAP_USD"] = per_turn
        return env

    def test_no_caps_means_no_binding_cap(self):
        with mock.patch.dict(os.environ, self._env_caps()):
            for key in ("VYUK_COST_DAILY_CAP_USD",
                        "VYUK_COST_MONTHLY_CAP_USD",
                        "VYUK_COST_PER_TURN_CAP_USD"):
                os.environ.pop(key, None)
            ledger = CostLedger.from_env(db_path=self.path)
        result = ledger.preflight("live", "gemini-live", 10, 5)
        self.assertTrue(result["allowed"])
        self.assertIsNone(result["binding_cap_usd"])
        self.assertIsNone(ledger.daily_cap_usd)
        self.assertIsNone(ledger.monthly_cap_usd)
        self.assertIsNone(ledger.per_turn_cap_usd)

    def test_env_daily_cap_becomes_the_binding_cap(self):
        with mock.patch.dict(
                os.environ,
                self._env_caps(daily="1.00", monthly="30.00")):
            ledger = CostLedger.from_env(db_path=self.path)
        self.assertEqual(ledger.daily_cap_usd, 1.00)
        self.assertEqual(ledger.monthly_cap_usd, 30.00)
        result = ledger.preflight("live", "gemini-live", 10, 5)
        self.assertEqual(result["binding_cap_usd"], 1.00)

    def test_changing_the_env_cap_changes_preflight_no_code_change(self):
        # The launch control: raise the ceiling in the env, the
        # next ledger honors it — no code change, no rebuild.
        with mock.patch.dict(os.environ,
                             self._env_caps(daily="1.00")):
            first = CostLedger.from_env(db_path=self.path)
        self.assertEqual(
            first.preflight("live", "gemini-live", 10, 5)
            ["binding_cap_usd"], 1.00)
        with mock.patch.dict(os.environ,
                             self._env_caps(daily="2.50")):
            second = CostLedger.from_env(db_path=self.path)
        self.assertEqual(
            second.preflight("live", "gemini-live", 10, 5)
            ["binding_cap_usd"], 2.50)

    def test_monthly_cap_binds_when_it_is_tighter(self):
        # A priced model so the estimate is nonzero: the tighter
        # cap by fraction binds.
        with mock.patch.dict(
                os.environ,
                self._env_caps(daily="1000.00", monthly="0.01")):
            ledger = CostLedger.from_env(db_path=self.path)
        result = ledger.preflight("live", "llama-3.3-70b-versatile",
                                  1_000_000, 0)
        self.assertEqual(result["binding_cap_usd"], 0.01)

    def test_per_turn_cap_blocks_an_overpriced_turn(self):
        with mock.patch.dict(os.environ,
                             self._env_caps(per_turn="0.10")):
            ledger = CostLedger.from_env(db_path=self.path)
        result = ledger.preflight("live", "llama-3.3-70b-versatile",
                                  1_000_000, 0)
        self.assertFalse(result["allowed"])
        self.assertEqual(result["action"], "blocked")
        self.assertEqual(result["binding_cap_usd"], 0.10)

    def test_constructor_args_set_the_same_caps(self):
        ledger = CostLedger(db_path=self.path, daily_cap_usd=3.0,
                            monthly_cap_usd=90.0,
                            per_turn_cap_usd=0.25)
        result = ledger.preflight("live", "gemini-live", 10, 5)
        self.assertEqual(result["binding_cap_usd"], 3.0)

    def test_local_brain_bypasses_caps_entirely(self):
        with mock.patch.dict(os.environ,
                             self._env_caps(daily="0.01")):
            ledger = CostLedger.from_env(db_path=self.path)
        result = ledger.preflight("local", "gemini-live",
                                  1_000_000, 1_000_000)
        self.assertTrue(result["allowed"])
        self.assertIsNone(result["binding_cap_usd"])


# ------------------------------------------------------------------
# Slice 4b(i) — SIMULATED EXHAUSTION (in-cell rehearsal)
# ------------------------------------------------------------------

class _FakeInner:
    """Minimal inner session (Phase 2/3 shape)."""

    def __init__(self, connected=True):
        self.is_connected = connected
        self.started = False
        self.start_count = 0
        self.engine = Engine.LOCAL
        self.connected_model = None

    def stop(self):
        self.is_connected = False

    def release_model(self):
        return None

    async def send_text(self, text):
        return None

    async def start(self, audio_manager):
        self.started = True
        self.start_count += 1


class TestSimulatedExhaustion(unittest.TestCase):
    """Seed cloud_quota_blocked.json with today's Pacific date
    (the exact file the owner writes on Windows for rehearsal
    4b-i) and prove the brain goes local with the pool-empty
    message — no cloud attempt, no retry."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self._emitted = []
        self.ledger_path = pathlib.Path(self._tmp.name) / "ledger.sqlite3"
        self.state_path = pathlib.Path(self._tmp.name) / "blocked.json"

    def _ledger(self, budget=50):
        return CostLedger(db_path=self.ledger_path,
                          daily_cloud_request_budget=budget)

    def _run_start(self, engine="gemini", provider="gemini"):
        from core.config import config as _config

        local = _FakeInner(connected=True)
        proxy = BrainSession()
        proxy._cost_ledger_factory = self._ledger
        proxy._quota_state_path = self.state_path
        proxy.on_status_change = self._emitted.append
        proxy._start_companion = lambda: None
        proxy._build_local_inner = lambda: local
        cloud_attempts = []

        async def _fake_start_cloud(inner, audio_manager):
            cloud_attempts.append(inner)

        proxy._start_cloud = _fake_start_cloud
        saved_engine = _config.brain_engine
        saved_provider = _config.cloud_provider
        try:
            _config.brain_engine = engine
            _config.cloud_provider = provider
            with mock.patch.object(
                    bsc, "can_serve_configured",
                    lambda eng: {"ok": True, "reason": "test"}):
                asyncio.run(proxy.start(None))
        finally:
            _config.brain_engine = saved_engine
            _config.cloud_provider = saved_provider
        return proxy, local, cloud_attempts

    def _seed_block(self, day):
        self.assertTrue(_write_quota_blocked_day(
            day, self.state_path, provider="gemini"))
        raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(raw["providers"]["gemini"], day)

    def test_seeded_block_file_goes_local_with_pool_empty_message(self):
        today = bsc._pacific_today()
        self._seed_block(today)
        with mock.patch.dict(os.environ, _free_env()):
            proxy, local, cloud_attempts = self._run_start()
        self.assertEqual(cloud_attempts, [])
        self.assertTrue(local.started)
        self.assertEqual(proxy._engine, Engine.LOCAL)
        self.assertTrue(proxy._quota_blocked_start)
        self.assertEqual(proxy.provider_status()["fallback_reason"],
                         QUOTA_FALLBACK_MESSAGE)
        self.assertIn("FALLBACK: %s" % QUOTA_FALLBACK_MESSAGE,
                      self._emitted)

    def test_seeded_block_file_paid_mode_uses_paid_message(self):
        today = bsc._pacific_today()
        self._seed_block(today)
        with mock.patch.dict(os.environ,
                             {BILLING_MODE_ENV: "paid"}):
            proxy, local, cloud_attempts = self._run_start()
        self.assertEqual(cloud_attempts, [])
        self.assertTrue(local.started)
        self.assertEqual(proxy._engine, Engine.LOCAL)
        reason = proxy.provider_status()["fallback_reason"]
        self.assertEqual(reason, QUOTA_FALLBACK_MESSAGE_PAID)
        self.assertNotIn("free", reason.lower())
        self.assertIn("FALLBACK: %s" % QUOTA_FALLBACK_MESSAGE_PAID,
                      self._emitted)

    def test_stale_block_file_does_not_block(self):
        # The date matters, not just the file's presence: a
        # yesterday-Pacifc block is inert and the cloud is tried.
        today = date.fromisoformat(bsc._pacific_today())
        yesterday = (today - timedelta(days=2)).isoformat()
        self._seed_block(yesterday)
        with mock.patch.dict(os.environ, _free_env()):
            proxy, local, cloud_attempts = self._run_start()
        self.assertEqual(len(cloud_attempts), 1)
        self.assertEqual(proxy._engine, Engine.GEMINI)
        self.assertIsNone(proxy.provider_status()["fallback_reason"])
        self.assertFalse(any(
            s.startswith("FALLBACK:") for s in self._emitted))

    def test_no_block_file_attempts_the_cloud(self):
        with mock.patch.dict(os.environ, _free_env()):
            proxy, local, cloud_attempts = self._run_start()
        self.assertEqual(len(cloud_attempts), 1)
        self.assertEqual(proxy._engine, Engine.GEMINI)


# ------------------------------------------------------------------
# Slice 4a(iii) — the persisted cap accepts a launch value
# ------------------------------------------------------------------

class TestPersistedCapLaunchValue(unittest.TestCase):
    def setUp(self):
        super().setUp()
        qr._outcomes.clear()
        qr._history.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = pathlib.Path(self._tmp.name) / "ledger.sqlite3"

    def test_fixture_launch_value_persists_and_reloads(self):
        ledger = CostLedger(db_path=self.path)
        self.assertEqual(
            ledger.set_daily_cloud_request_budget(FIXTURE_LAUNCH_CAP),
            FIXTURE_LAUNCH_CAP)
        self.assertEqual(ledger.get_persisted_daily_cloud_requests(),
                         FIXTURE_LAUNCH_CAP)
        reopened = CostLedger(db_path=self.path)
        try:
            self.assertEqual(reopened.daily_cloud_request_budget,
                             FIXTURE_LAUNCH_CAP)
        finally:
            reopened.close()
        ledger.close()

    def test_router_honors_the_fixture_launch_value(self):
        with mock.patch.dict(os.environ, _free_env()):
            os.environ.pop("VYUK_DAILY_CLOUD_REQUEST_BUDGET", None)
            ledger = CostLedger(db_path=self.path)
            ledger.set_daily_cloud_request_budget(FIXTURE_LAUNCH_CAP)
            for _ in range(FIXTURE_LAUNCH_CAP):
                _record(ledger, "live")
            status = ledger.cloud_request_status()
        self.assertEqual(status["budget"], FIXTURE_LAUNCH_CAP)
        self.assertEqual(status["action"], "over")
        snap = {"cloud_requests_today": status["requests_today"],
                "cloud_request_budget": status["budget"],
                "cap_hit": status["action"] == "over"}
        decision = qr.route_for_turn(
            HARD, availability=ALL, effective_tier="balanced",
            ledger=snap)
        self.assertFalse(decision["cloud_allowed"])
        self.assertTrue(decision["cap_hit"])
        self.assertEqual(decision["loop"]["rule"], "daily-cap-hit")

    def test_one_turn_below_the_fixture_launch_value_allows_cloud(self):
        with mock.patch.dict(os.environ, _free_env()):
            os.environ.pop("VYUK_DAILY_CLOUD_REQUEST_BUDGET", None)
            ledger = CostLedger(db_path=self.path)
            ledger.set_daily_cloud_request_budget(FIXTURE_LAUNCH_CAP)
            for _ in range(FIXTURE_LAUNCH_CAP - 1):
                _record(ledger, "live")
            status = ledger.cloud_request_status()
        self.assertEqual(status["action"], "warn")
        snap = {"cloud_requests_today": status["requests_today"],
                "cloud_request_budget": status["budget"],
                "cap_hit": status["action"] == "over"}
        decision = qr.route_for_turn(
            HARD, availability=ALL, effective_tier="balanced",
            ledger=snap)
        self.assertTrue(decision["cloud_allowed"])
        self.assertFalse(decision["cap_hit"])


if __name__ == "__main__":
    unittest.main()
