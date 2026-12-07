"""Commercial Phase 4 (2026-12-03) — mid-session quota fallback.

What this suite proves (code-only, $0):

* A quota-classified mid-session drop (429 / RESOURCE_EXHAUSTED /
  LIVE_QUOTA, after the cloud DID connect) falls back to the
  local brain exactly once, with the plain-words reason
  "the free cloud allowance is used up; on-device brain until
  it resets at midnight Pacific" — not the raw error, not an
  auto-reconnect loop.
* A non-quota mid-session drop (network, model) does NOT
  fall back — it stays the GUI's auto-reconnect problem, exactly
  as v5.17 specified. (Auth used to be in this list; Phase 18
  §5b moved it to the fallback side — see
  tests/test_phase18_accounts.py — so a dead sign-in falls
  back to local with the plain sentence instead of retrying
  the dead client.) The connected-cloud suppression in
  test_phase1 is preserved for non-quota, non-auth drops.
* The quota block is remembered by Pacific date: a start later
  the same day skips the cloud entirely and serves local with
  the quota reason; a start the next day re-attempts the cloud.
  The block survives a restart (a small JSON state file); a
  missing or corrupt state file reads as "not blocked".
* The ledger counts cloud requests per day (rows, not dollars),
  warns at >= 80% of a conservative budget and reports "over"
  at/over 100%, counts only this device's turns, and never
  counts local turns or other days' turns. The mid-session
  warning seam (live_quota_after_turn) surfaces the count
  warning once per session.
* The GUI copy says the free-tier reality where cloud is
  offered (onboarding cloud card + sign-in page, Settings
  cloud row) and the friendly fallback line uses the same
  quota sentence as the proxy.

What this suite does NOT prove (still owed, honestly):

* The empirical quota-attribution test — whether the shared
  vyuk-515320 pool is really shared. That needs two real
  Google accounts doing ~10 cloud turns each on Windows.
* A live 429 from Google, a real Windows render of the copy,
  or the fallback running against the real Gemini Live
  session. Fault injection with fake inners is the lab seam,
  following the test_phase1 precedent.
"""

from __future__ import annotations

import asyncio
import ast
import json
import os
import pathlib
import sys
import tempfile
import time
import unittest
from datetime import date, timedelta
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.brain.brain import BrainSession
from core.brain import brain_session_core as bsc
from core.brain.brain_session_core import (
    QUOTA_FALLBACK_MESSAGE,
    _is_quota_status,
    _pacific_today,
    _read_quota_blocked_day,
    _write_quota_blocked_day,
)
from core import cost_ledger as cost_mod
from core.cost_ledger import CostLedger
from core.provider_identity import Engine
from core.voice import live_quota as lq

TREE = ROOT
GUI = TREE / "gui"


def _gui_source(name):
    return (GUI / name).read_text(encoding="utf-8")


def _yesterday_pacific() -> str:
    today = date.fromisoformat(_pacific_today())
    return (today - timedelta(days=1)).isoformat()


class _FakeInner:
    """Minimal inner session (test_phase1 shape): settable
    is_connected, conforms to the _bind interface."""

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


class _FakeCloudInner(_FakeInner):
    """A cloud inner whose start() is never driven here — the
    tests drive its statuses through the proxy trampoline
    instead, which is the path the real session takes."""

    def __init__(self):
        super().__init__(connected=True)
        self.engine = Engine.GEMINI


class _FakeLocalInner(_FakeInner):
    """Fallback-target inner: emits statuses through the bound
    trampoline like a real session would."""

    def __init__(self, connected=True, error=None):
        super().__init__(connected=connected)
        self._error = error

    async def start(self, audio_manager):
        self.started = True
        self.start_count += 1
        if self._error is not None:
            self.on_status_change(self._error)
        self.is_connected = self.is_connected


class _QuotaProxyMixin(unittest.TestCase):
    """Fresh proxy per test with the quota state file pointed
    at a tmp dir — a quota status must never write into the
    repo's data/ dir from a test."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.state_path = pathlib.Path(self._tmp.name) / "blocked.json"

    def _proxy(self, engine=Engine.GEMINI):
        proxy = BrainSession()
        proxy._quota_state_path = self.state_path
        proxy._requested_provider = "gemini"
        proxy._engine = engine
        return proxy

    def _cloud_proxy_with_drop(self, status):
        """Proxy whose cloud inner connected, then dropped with
        `status`. Returns (proxy, cloud_inner, emitted)."""
        proxy = self._proxy()
        cloud = _FakeCloudInner()
        proxy._inner = cloud
        emitted = []
        proxy.on_status_change = emitted.append
        proxy._bind(cloud)
        # The session was live: LISTENING through the trampoline.
        proxy._forward_status("LISTENING")
        self.assertTrue(proxy._saw_connected)
        # Then it dropped.
        cloud.is_connected = False
        proxy._forward_status(status)
        return proxy, cloud, emitted


# ------------------------------------------------------------------ classification

class TestQuotaClassification(unittest.TestCase):
    def test_quota_markers(self):
        for status in (
                "ERROR: LIVE_QUOTA: Google refused the voice models",
                "ERROR: 429 Too Many Requests",
                "ERROR: 429: RESOURCE_EXHAUSTED: quota exceeded",
                "ERROR: resource_exhausted: Quota exceeded",
                "ERROR: rate limit exceeded for this project",
                "ERROR: too many requests — slow down"):
            self.assertTrue(_is_quota_status(status), msg=status)

    def test_non_quota_statuses(self):
        for status in (
                "ERROR: 401 bad API key",
                "ERROR: 403 permission denied",
                "ERROR: network unreachable",
                "ERROR: Timed out reaching Google",
                "ERROR: MODEL_REJECTED: model not supported",
                "LISTENING",
                "DISCONNECTED",
                ""):
            self.assertFalse(_is_quota_status(status), msg=status)

    def test_forward_status_records_quota_only_for_cloud(self):
        # This class stands alone (no tmp-path mixin), so it
        # builds its own tmp proxy.
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        proxy = BrainSession()
        proxy._quota_state_path = pathlib.Path(tmp.name) / "b.json"
        proxy._engine = Engine.GEMINI
        proxy._inner = _FakeCloudInner()
        proxy.on_status_change = lambda s: None
        proxy._forward_status("ERROR: LIVE_QUOTA: 429")
        self.assertTrue(proxy._quota_exhausted)
        self.assertEqual(proxy._quota_exhausted_day, _pacific_today())
        self.assertEqual(
            _read_quota_blocked_day(proxy._quota_state_path),
            _pacific_today())

    def test_forward_status_ignores_quota_from_local_inner(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        proxy = BrainSession()
        proxy._quota_state_path = pathlib.Path(tmp.name) / "b.json"
        proxy._engine = Engine.LOCAL
        proxy._inner = _FakeInner(connected=True)
        proxy.on_status_change = lambda s: None
        proxy._forward_status("ERROR: LIVE_QUOTA: 429")
        self.assertFalse(proxy._quota_exhausted)
        self.assertIsNone(proxy._quota_exhausted_day)


# ------------------------------------------------------------------ mid-session fallback

class TestMidSessionQuotaFallback(_QuotaProxyMixin):
    def test_quota_drop_falls_back_once(self):
        proxy, _cloud, emitted = self._cloud_proxy_with_drop(
            "ERROR: LIVE_QUOTA: Google refused the voice models "
            "with a quota / rate limit (429).")
        self.assertTrue(proxy._quota_exhausted)
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertTrue(local.started)
        self.assertEqual(local.start_count, 1)
        self.assertEqual(proxy._engine, Engine.LOCAL)
        status = proxy.provider_status()
        self.assertTrue(status["fallback_active"])
        self.assertEqual(status["fallback_reason"], QUOTA_FALLBACK_MESSAGE)
        self.assertIn("the free cloud allowance is used up",
                      status["fallback_reason"])
        self.assertIn("midnight Pacific", status["fallback_reason"])
        fallbacks = [s for s in emitted if s.startswith("FALLBACK:")]
        self.assertEqual(len(fallbacks), 1)
        self.assertIn(QUOTA_FALLBACK_MESSAGE, fallbacks[0])
        # A second call is a no-op: one drop, one fallback.
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertEqual(local.start_count, 1)
        self.assertEqual(
            len([s for s in emitted if s.startswith("FALLBACK:")]), 1)

    def test_quota_drop_via_429_status(self):
        proxy, _cloud, _emitted = self._cloud_proxy_with_drop(
            "ERROR: 429 RESOURCE_EXHAUSTED")
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertTrue(local.started)
        self.assertEqual(proxy.provider_status()["fallback_reason"],
                         QUOTA_FALLBACK_MESSAGE)

    def test_quota_block_persisted_for_today(self):
        proxy, _cloud, _emitted = self._cloud_proxy_with_drop(
            "ERROR: LIVE_QUOTA: 429")
        asyncio.run(proxy._maybe_fallback_to_local(
            None, prepared=_FakeLocalInner(connected=True)))
        self.assertEqual(
            _read_quota_blocked_day(self.state_path), _pacific_today())
        self.assertTrue(proxy._cloud_quota_blocked_today())

    def test_non_quota_drop_does_not_fall_back(self):
        # Phase 18 §5b: "ERROR: 401 bad API key" is NOT in this
        # list any more — an auth drop falls back now (see
        # test_phase18_accounts.py). What stays non-fallback is
        # a network drop and a model rejection.
        for status in (
                "ERROR: network unreachable — connection reset",
                "ERROR: MODEL_REJECTED: model not supported"):
            proxy, _cloud, emitted = self._cloud_proxy_with_drop(status)
            self.assertFalse(proxy._quota_exhausted, msg=status)
            local = _FakeLocalInner(connected=True)
            asyncio.run(proxy._maybe_fallback_to_local(
                None, prepared=local))
            self.assertFalse(local.started, msg=status)
            self.assertEqual(proxy._engine, Engine.GEMINI)
            self.assertFalse(
                any(s.startswith("FALLBACK:") for s in emitted),
                msg=status)
            self.assertIsNone(
                proxy.provider_status()["fallback_reason"])

    def test_quota_while_still_connected_is_not_a_drop(self):
        # A quota refusal on one turn while the session stays
        # live is not a drop — the session keeps running, and
        # no fallback fires while the inner reports connected.
        proxy = self._proxy()
        cloud = _FakeCloudInner()
        proxy._inner = cloud
        proxy.on_status_change = lambda s: None
        proxy._bind(cloud)
        proxy._forward_status("LISTENING")
        proxy._forward_status("ERROR: LIVE_QUOTA: 429")
        self.assertTrue(proxy._quota_exhausted)
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertFalse(local.started)
        self.assertEqual(proxy._engine, Engine.GEMINI)

    def test_stop_requested_suppresses_quota_fallback(self):
        proxy, _cloud, emitted = self._cloud_proxy_with_drop(
            "ERROR: LIVE_QUOTA: 429")
        proxy._stop_requested = True
        local = _FakeLocalInner(connected=True)
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        self.assertFalse(local.started)
        self.assertFalse(any(s.startswith("FALLBACK:") for s in emitted))

    def test_quota_fallback_then_local_fails_names_both(self):
        proxy, _cloud, emitted = self._cloud_proxy_with_drop(
            "ERROR: LIVE_QUOTA: 429")
        local = _FakeLocalInner(
            connected=False, error="ERROR: model file missing")
        asyncio.run(proxy._maybe_fallback_to_local(None, prepared=local))
        combined = [s for s in emitted if s.startswith("ERROR:")]
        self.assertTrue(combined)
        self.assertIn("free cloud allowance", combined[-1])
        self.assertIn("model file missing", combined[-1])


# ------------------------------------------------------------------ next-day retry

class TestQuotaBlockedDay(_QuotaProxyMixin):
    def test_blocked_today(self):
        proxy = self._proxy()
        self.assertFalse(proxy._cloud_quota_blocked_today())
        _write_quota_blocked_day(_pacific_today(), self.state_path)
        self.assertTrue(proxy._cloud_quota_blocked_today())

    def test_yesterday_is_not_blocked(self):
        proxy = self._proxy()
        _write_quota_blocked_day(_yesterday_pacific(), self.state_path)
        self.assertFalse(proxy._cloud_quota_blocked_today())

    def test_missing_and_corrupt_state_is_not_blocked(self):
        proxy = self._proxy()
        self.assertFalse(proxy._cloud_quota_blocked_today())
        self.state_path.write_text("not json {{{", encoding="utf-8")
        self.assertFalse(proxy._cloud_quota_blocked_today())
        self.state_path.write_text(json.dumps({"day": "junk"}),
                                   encoding="utf-8")
        self.assertFalse(proxy._cloud_quota_blocked_today())
        self.assertIsNone(_read_quota_blocked_day(self.state_path))

    def test_write_then_read_round_trip(self):
        self.assertTrue(
            _write_quota_blocked_day("2026-12-03", self.state_path))
        self.assertEqual(
            _read_quota_blocked_day(self.state_path), "2026-12-03")

    def test_pacific_today_is_a_date(self):
        today = _pacific_today()
        self.assertEqual(len(today), 10)
        date.fromisoformat(today)  # raises unless YYYY-MM-DD


class TestStartRespectsBlock(_QuotaProxyMixin):
    """start() with the quota already out today goes straight
    to local; start() the next day re-attempts the cloud."""

    def test_blocked_start_skips_cloud(self):
        from core.config import config as _config

        saved_engine = _config.brain_engine
        saved_provider = _config.cloud_provider
        try:
            _write_quota_blocked_day(_pacific_today(), self.state_path)
            proxy = BrainSession()
            proxy._quota_state_path = self.state_path
            local = _FakeLocalInner(connected=True)
            emitted = []
            proxy.on_status_change = emitted.append
            _config.brain_engine = "gemini"
            _config.cloud_provider = "groq"
            cloud_attempts = []

            async def _fake_start_cloud(inner, audio_manager):
                cloud_attempts.append(inner)

            proxy._start_cloud = _fake_start_cloud
            proxy._start_companion = lambda: None
            proxy._build_local_inner = lambda: local
            with mock.patch.object(
                    bsc, "can_serve_configured",
                    lambda engine: {"ok": True, "reason": "test"}):
                asyncio.run(proxy.start(None))
            self.assertEqual(cloud_attempts, [])
            self.assertTrue(local.started)
            self.assertEqual(proxy._engine, Engine.LOCAL)
            self.assertEqual(
                proxy.provider_status()["fallback_reason"],
                QUOTA_FALLBACK_MESSAGE)
            self.assertTrue(any(
                s == f"FALLBACK: {QUOTA_FALLBACK_MESSAGE}"
                for s in emitted))
        finally:
            _config.brain_engine = saved_engine
            _config.cloud_provider = saved_provider

    def test_next_day_start_retries_cloud(self):
        from core.config import config as _config

        saved_engine = _config.brain_engine
        saved_provider = _config.cloud_provider
        try:
            _write_quota_blocked_day(_yesterday_pacific(), self.state_path)
            proxy = BrainSession()
            proxy._quota_state_path = self.state_path
            emitted = []
            proxy.on_status_change = emitted.append
            _config.brain_engine = "gemini"
            _config.cloud_provider = "groq"
            cloud_attempts = []

            async def _fake_start_cloud(inner, audio_manager):
                cloud_attempts.append(inner)
                proxy._saw_connected = True

            proxy._start_cloud = _fake_start_cloud
            proxy._start_companion = lambda: None
            with mock.patch.object(
                    bsc, "can_serve_configured",
                    lambda engine: {"ok": True, "reason": "test"}):
                asyncio.run(proxy.start(None))
            self.assertEqual(len(cloud_attempts), 1)
            self.assertEqual(proxy._engine, Engine.GROQ)
            self.assertFalse(any(
                s.startswith("FALLBACK:") for s in emitted))
            self.assertIsNone(
                proxy.provider_status()["fallback_reason"])
        finally:
            _config.brain_engine = saved_engine
            _config.cloud_provider = saved_provider


# ------------------------------------------------------------------ ledger counting

class TestLedgerCloudRequests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = pathlib.Path(self._tmp.name) / "ledger.sqlite3"

    def _ledger(self, budget=10):
        return CostLedger(db_path=self.path,
                          daily_cloud_request_budget=budget)

    def _record(self, ledger, brain, day=None, ts=None):
        return ledger.record_turn(
            brain, "gemini-3.8-live", 10, 5,
            measurement="estimated", cost_usd=None, ts=ts)

    def test_counts_live_and_cloud_text_rows(self):
        ledger = self._ledger()
        # Brain track Phase 2: the count's day is the PACIFIC
        # day now, not the local day — compute it from the
        # ledger's own Pacific helper.
        today = cost_mod._pacific_today()
        for _ in range(3):
            self._record(ledger, "live")
        for _ in range(2):
            self._record(ledger, "cloud_text")
        self.assertEqual(ledger.cloud_requests_day(today), 5)
        self.assertEqual(ledger.cloud_requests_day(), 5)

    def test_local_turns_and_other_days_do_not_count(self):
        ledger = self._ledger()
        today = cost_mod._pacific_today()
        yesterday_ts = time.time() - 86400
        yesterday = cost_mod._pacific_today(now=yesterday_ts)
        self._record(ledger, "live")
        self._record(ledger, "local")
        self._record(ledger, "local")
        self._record(ledger, "live", ts=yesterday_ts)
        self.assertEqual(ledger.cloud_requests_day(today), 1)
        self.assertEqual(ledger.cloud_requests_day(yesterday), 1)

    def test_warn_at_80_percent(self):
        ledger = self._ledger(budget=10)
        for _ in range(7):
            self._record(ledger, "live")
        status = ledger.cloud_request_status()
        self.assertEqual(status["action"], "ok")
        self.assertIsNone(status["warning"])
        self._record(ledger, "live")
        status = ledger.cloud_request_status()
        self.assertEqual(status["action"], "warn")
        self.assertEqual(status["requests_today"], 8)
        self.assertEqual(status["budget"], 10)
        self.assertAlmostEqual(status["fraction"], 0.8)
        self.assertIn("8 of about 10", status["warning"])
        self.assertIn("shared", status["warning"])
        self.assertIn("only this device", status["warning"])
        self.assertIn("midnight Pacific", status["warning"])

    def test_over_at_100_percent(self):
        ledger = self._ledger(budget=10)
        for _ in range(10):
            self._record(ledger, "cloud_text")
        status = ledger.cloud_request_status()
        self.assertEqual(status["action"], "over")
        # Brain track Phase 2: "over" is now ENFORCED, so the
        # warning IS the shared cap-hit sentence (the cap, the
        # turns used, the midnight-Pacific reset) — not the old
        # advisory "likely used up" guess.
        self.assertIn("You've used 10 of your 10 cloud turns "
                      "for today", status["warning"])
        self.assertIn("midnight Pacific", status["warning"])
        self.assertIn("only this device", status["warning"])

    def test_empty_ledger_is_ok(self):
        ledger = self._ledger()
        status = ledger.cloud_request_status()
        self.assertEqual(status, {"requests_today": 0, "budget": 10,
                                  "fraction": 0.0, "action": "ok",
                                  "warning": None})

    def test_default_budget_is_conservative(self):
        self.assertEqual(
            cost_mod.DEFAULT_DAILY_CLOUD_REQUESTS, 50)
        ledger = CostLedger(db_path=self.path)
        self.assertEqual(ledger.daily_cloud_request_budget, 50)

    def test_summary_carries_request_count(self):
        ledger = self._ledger(budget=10)
        self._record(ledger, "live")
        summary = ledger.summary()
        self.assertEqual(summary["cloud_requests_today"], 1)
        self.assertEqual(summary["cloud_request_budget"], 10)
        self.assertIsNone(summary["cloud_request_warning"])
        for _ in range(7):
            self._record(ledger, "live")
        self.assertIsNotNone(
            ledger.summary()["cloud_request_warning"])

    def test_after_turn_warns_on_request_count(self):
        # The USD preflight has no caps configured, so it
        # allows — the request count is what warns, once.
        ledger = self._ledger(budget=10)
        for _ in range(8):
            self._record(ledger, "live")
        warning = lq.live_quota_after_turn(
            ledger=ledger, model="gemini-3.8-live", warned=False)
        self.assertIsNotNone(warning)
        self.assertIn("8 of about 10", warning)
        self.assertIsNone(lq.live_quota_after_turn(
            ledger=ledger, model="gemini-3.8-live", warned=True))

    def test_after_turn_silent_below_threshold(self):
        ledger = self._ledger(budget=10)
        for _ in range(5):
            self._record(ledger, "live")
        self.assertIsNone(lq.live_quota_after_turn(
            ledger=ledger, model="gemini-3.8-live", warned=False))


# ------------------------------------------------------------------ GUI copy (AST / exec)

class TestGuiCopy(unittest.TestCase):
    def test_friendly_fallback_quota_sentence(self):
        # _friendly_fallback is pure — exec the real function
        # def out of the helpers file and call it.
        src = _gui_source("window_widgets_helpers.py")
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
        friendly = namespace["_friendly_fallback"]
        out = friendly(QUOTA_FALLBACK_MESSAGE)
        self.assertIn("The free cloud allowance is used up", out)
        self.assertIn("midnight Pacific", out)
        self.assertIn("on-device brain", out)
        self.assertIn("tomorrow", out)
        # A non-quota fallback keeps the old shape.
        self.assertIn("didn't connect",
                      friendly("ERROR: 401 bad API key"))

    def test_onboarding_cloud_card_names_shared_limit(self):
        src = _gui_source("onboarding_pages.py")
        self.assertIn("Shared, limited free allowance", src)
        self.assertIn(
            "the on-device brain takes over when it's used up", src)
        self.assertIn(
            "when the free cloud allowance runs out for the day", src)
        self.assertIn(
            "The cloud brain runs on a shared free allowance", src)
        self.assertIn("midnight Pacific", src)

    def test_settings_cloud_row_no_longer_promises_own_tier(self):
        src = _gui_source("window_settings_think.py")
        self.assertNotIn("same free tier", src)
        self.assertIn("shared, limited free allowance", src)
        self.assertIn("on-device brain takes over", src)


if __name__ == "__main__":
    unittest.main()
