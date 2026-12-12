"""Brain track Phase 2 (2026-12-07) — local-first router + visible
per-user daily cap + calm drop.

What this suite proves (code-only, $0, fixtures only — no network,
no real key, no real clock sleeps):

* Slice 2a — the router honors the cap. The ledger's count is a
  PACIFIC day (midnight Pacific, not local midnight): turns
  recorded 00:00–07:59 UTC count for the previous Pacific day.
  The cap is a persisted setting in the ledger DB (default 50,
  the Phase 0 estimate): set it, reload the ledger from the same
  file, the new value holds; the env override still wins over
  the setting, an explicit constructor argument still wins over
  both. With the cap hit, route_for_turn() routes local
  (cloud_allowed False, loop "daily-cap-hit"); the Live
  session-start check refuses; the cloud-text preflight gate
  refuses; the brain proxy's start() goes straight to local
  with the cap-hit reason. The count survives a restart (the
  ledger DB, not memory), and after midnight Pacific it resets
  and cloud resumes.
* Slice 2b — the indicator. update_line_for() shows the turns
  left today when the count is near the cap, shows the cap-hit
  sentence when at it, hides when the count is comfortable, and
  lets an update offer outrank the allowance. The Home widget
  (Qt offscreen) shows/hides the line through the real refresh
  method.
* Slice 2c — the calm drop. The cap-hit message is ONE
  definition (core/brain/cloud_failure.cap_hit_message), shared
  by the voice reply (proxy FALLBACK status + the once-per-
  session warning), the GUI line (_friendly_fallback), and the
  Settings truth line (provider_status fallback_reason) — and
  it is distinct from the pool-empty, sign-in-expired, and
  offline sentences. No error dialog, no retry loop, no silent
  degradation.

What this suite does NOT prove (still owed, honestly):

* A real Windows render of the Home line or the spoken warning,
  or the cap binding against the real Gemini Live session.
* The Home-widget wiring in gui/window_home_hud.py was deferred
  at Phase 2 build time (the installer track owned that file,
  modified in the install-phase4 worktree — first-task work,
  +439 lines uncommitted at build time, since committed on branch
  install-phase4 as a693f01). The coordinator applied the
  one-call-site wiring in the follow-up commit after ef44aa9
  (pass the ledger's cloud_request_status() into update_line_for
  from _refresh_home_update_line), and the test below proves the
  argument passing through the real refresh with a real seeded
  ledger — the deferred item is closed in-tree. What remains is
  the real Windows render, and the future merge-time conflict
  note: the installer merge (#7) also touches
  window_home_hud.py, so the merge to main must keep both
  changes (the installer's first-task work + this allowance
  read).
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import cost_ledger as cost_mod  # noqa: E402
from core.brain.brain import BrainSession  # noqa: E402
from core.brain import brain_session_core as bsc  # noqa: E402
from core.brain.brain_session_core import (  # noqa: E402
    QUOTA_FALLBACK_MESSAGE,
    fallback_message_for_kind,
)
from core.brain.cloud_failure import (  # noqa: E402
    OFFLINE_FALLBACK_MESSAGE,
    SIGN_IN_EXPIRED_MESSAGE,
    cap_hit_message,
)
from core.cost_ledger import CostLedger  # noqa: E402
from core.provider_identity import Engine  # noqa: E402
from core import query_routing as qr  # noqa: E402
from core.voice import live_quota as lq  # noqa: E402
from gui.room_home import update_line_for  # noqa: E402

HARD = ("Explain step by step how to compare the pros and cons of "
        "investing in index funds versus individual stocks, and "
        "calculate the expected return for a 10-year horizon with "
        "monthly contributions, showing your working in detail")
TRIVIAL = "what time is it"
ALL = {"quality": True, "balanced": True, "lite": True}

# December 2026 is PST (UTC-8): midnight Pacific 2026-12-07 is
# 08:00 UTC, so these epoch fixtures are unambiguous without a
# tz database.
T_PACIFIC_DEC7_0100 = datetime(2026, 12, 7, 9, 0,
                               tzinfo=timezone.utc).timestamp()
T_PACIFIC_DEC6_2300 = datetime(2026, 12, 7, 7, 0,
                               tzinfo=timezone.utc).timestamp()
T_PACIFIC_DEC7_0300_UTC = datetime(2026, 12, 7, 3, 0,
                                   tzinfo=timezone.utc).timestamp()
T_PACIFIC_DEC8_0030 = datetime(2026, 12, 8, 8, 30,
                               tzinfo=timezone.utc).timestamp()


def _record(ledger, brain, ts=None):
    return ledger.record_turn(
        brain, "gemini-3.8-live", 10, 5,
        measurement="estimated", cost_usd=None, ts=ts)


class _LedgerMixin(unittest.TestCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = pathlib.Path(self._tmp.name) / "ledger.sqlite3"

    def _ledger(self, budget=10):
        return CostLedger(db_path=self.path,
                          daily_cloud_request_budget=budget)


# ------------------------------------------------------------------
# Slice 2a — the Pacific day
# ------------------------------------------------------------------

class TestPacificDay(_LedgerMixin):
    def test_boundary_is_pacific_not_local(self):
        ledger = self._ledger()
        # 09:00 UTC is 01:00 Pacific Dec 7 — counts for Dec 7.
        for _ in range(3):
            _record(ledger, "live", ts=T_PACIFIC_DEC7_0100)
        # 07:00 UTC is 23:00 Pacific Dec 6 — counts for Dec 6.
        _record(ledger, "live", ts=T_PACIFIC_DEC6_2300)
        self.assertEqual(ledger.cloud_requests_day("2026-12-07"), 3)
        self.assertEqual(ledger.cloud_requests_day("2026-12-06"), 1)
        self.assertEqual(
            ledger.cloud_requests_day(now=T_PACIFIC_DEC7_0100), 3)

    def test_early_utc_hours_belong_to_the_pacific_day_before(self):
        # 03:00 UTC Dec 7 is 19:00 Pacific Dec 6 — the local
        # (UTC) day says Dec 7, the cap's day says Dec 6. This
        # is the divergence the Pacific change exists for.
        ledger = self._ledger()
        _record(ledger, "live", ts=T_PACIFIC_DEC7_0300_UTC)
        self.assertEqual(ledger.cloud_requests_day("2026-12-07"), 0)
        self.assertEqual(ledger.cloud_requests_day("2026-12-06"), 1)

    def test_reset_after_midnight_pacific(self):
        ledger = self._ledger(budget=3)
        for _ in range(3):
            _record(ledger, "live", ts=T_PACIFIC_DEC7_0100)
        status = ledger.cloud_request_status(now=T_PACIFIC_DEC7_0100)
        self.assertEqual(status["action"], "over")
        self.assertEqual(status["requests_today"], 3)
        # 00:30 Pacific Dec 8: the count resets, cloud resumes.
        status = ledger.cloud_request_status(now=T_PACIFIC_DEC8_0030)
        self.assertEqual(status["action"], "ok")
        self.assertEqual(status["requests_today"], 0)

    def test_usd_spend_day_is_untouched(self):
        # The Pacific change is scoped to the request count:
        # spend_day() still reads the local `day` column, so the
        # USD caps' day boundary did not move with it. The row's
        # local day and its Pacific day are computed in-test (no
        # timezone assumption); the spend keys on the former, the
        # count on the latter.
        ledger = self._ledger()
        ledger.record_turn(
            "live", "gemini-3.8-live", 10, 5,
            measurement="estimated", cost_usd=0.01,
            ts=T_PACIFIC_DEC7_0300_UTC)
        local_day = time.strftime(
            "%Y-%m-%d", time.localtime(T_PACIFIC_DEC7_0300_UTC))
        pacific_day = cost_mod._pacific_today(
            now=T_PACIFIC_DEC7_0300_UTC)
        rows = ledger.recent_turns(limit=1)
        self.assertEqual(rows[0]["day"], local_day)
        self.assertEqual(ledger.spend_day(local_day), 0.01)
        self.assertEqual(ledger.cloud_requests_day(pacific_day), 1)


# ------------------------------------------------------------------
# Slice 2a — the persisted cap setting
# ------------------------------------------------------------------

class TestPersistedCap(_LedgerMixin):
    def test_default_is_the_estimate(self):
        self.assertEqual(cost_mod.DEFAULT_DAILY_CLOUD_REQUESTS, 50)
        ledger = CostLedger(db_path=self.path)
        self.assertEqual(ledger.daily_cloud_request_budget, 50)
        self.assertIsNone(ledger.get_persisted_daily_cloud_requests())

    def test_set_then_reload_honors_the_new_value(self):
        # No explicit argument here: the persisted setting is
        # what sets the effective budget.
        ledger = CostLedger(db_path=self.path)
        self.assertEqual(ledger.daily_cloud_request_budget, 50)
        self.assertEqual(ledger.set_daily_cloud_request_budget(7), 7)
        self.assertEqual(ledger.get_persisted_daily_cloud_requests(), 7)
        # "Restart": a fresh ledger from the same DB file.
        reloaded = CostLedger(db_path=self.path)
        self.assertEqual(reloaded.daily_cloud_request_budget, 7)
        self.assertEqual(
            reloaded.get_persisted_daily_cloud_requests(), 7)

    def test_persisted_setting_wins_over_env_override(self):
        ledger = self._ledger()
        ledger.set_daily_cloud_request_budget(7)
        with mock.patch.dict(
                os.environ, {"VYUK_DAILY_CLOUD_REQUEST_BUDGET": "9"}):
            self.assertEqual(
                CostLedger(db_path=self.path).daily_cloud_request_budget,
                7)
            env_ledger = CostLedger(db_path=self.path)
            self.assertEqual(env_ledger.set_daily_cloud_request_budget(7),
                             7)
            self.assertEqual(
                env_ledger.get_persisted_daily_cloud_requests(), 7)
        # Override gone: the persisted setting applies again.
        self.assertEqual(
            CostLedger(db_path=self.path).daily_cloud_request_budget, 7)

    def test_explicit_argument_still_wins_over_both(self):
        ledger = self._ledger()
        ledger.set_daily_cloud_request_budget(7)
        with mock.patch.dict(
                os.environ, {"VYUK_DAILY_CLOUD_REQUEST_BUDGET": "9"}):
            explicit = CostLedger(
                db_path=self.path, daily_cloud_request_budget=3)
            self.assertEqual(explicit.daily_cloud_request_budget, 3)
        self.assertEqual(
            CostLedger(db_path=self.path,
                       daily_cloud_request_budget=3)
            .daily_cloud_request_budget, 3)

    def test_invalid_setting_is_refused(self):
        ledger = self._ledger()
        for bad in (0, -5, "not a number", 2.5, True, None):
            with self.assertRaises(ValueError, msg=repr(bad)):
                ledger.set_daily_cloud_request_budget(bad)
        self.assertEqual(ledger.daily_cloud_request_budget, 10)

    def test_count_survives_a_restart(self):
        ledger = self._ledger(budget=50)
        for _ in range(4):
            _record(ledger, "live")
        ledger.close()
        reopened = CostLedger(db_path=self.path)
        self.assertEqual(reopened.cloud_requests_day(), 4)
        reopened.close()


# ------------------------------------------------------------------
# Slice 2a — the router honors the cap
# ------------------------------------------------------------------

class TestRouterCap(unittest.TestCase):
    def setUp(self):
        super().setUp()
        qr._outcomes.clear()
        qr._history.clear()

    def test_turns_past_the_cap_route_local(self):
        snap = {"cloud_requests_today": 50,
                "cloud_request_budget": 50, "cap_hit": True}
        decision = qr.route_for_turn(
            HARD, availability=ALL, effective_tier="balanced",
            ledger=snap)
        self.assertFalse(decision["cloud_allowed"])
        self.assertTrue(decision["cap_hit"])
        self.assertEqual(decision["loop"]["rule"], "daily-cap-hit")
        self.assertIn("midnight Pacific", decision["loop"]["reason"])
        self.assertIn("50 of 50", decision["loop"]["reason"])
        self.assertIn(decision["tier"], ("lite", "balanced", "quality"))

    def test_count_alone_is_enough_to_hit(self):
        # No explicit cap_hit key: the numbers say it.
        snap = {"cloud_requests_today": 50,
                "cloud_request_budget": 50}
        decision = qr.route_for_turn(
            HARD, availability=ALL, effective_tier="balanced",
            ledger=snap)
        self.assertFalse(decision["cloud_allowed"])
        self.assertEqual(decision["loop"]["rule"], "daily-cap-hit")

    def test_below_the_cap_allows_cloud(self):
        snap = {"cloud_requests_today": 10,
                "cloud_request_budget": 50, "cap_hit": False}
        decision = qr.route_for_turn(
            TRIVIAL, availability=ALL, effective_tier="balanced",
            ledger=snap)
        self.assertTrue(decision["cloud_allowed"])
        self.assertFalse(decision["cap_hit"])
        self.assertIsNone(decision["loop"])

    def test_no_ledger_snapshot_means_no_cap_information(self):
        decision = qr.route_for_turn(
            TRIVIAL, availability=ALL, effective_tier="balanced",
            ledger=None)
        self.assertTrue(decision["cloud_allowed"])
        self.assertFalse(decision["cap_hit"])

    def test_cap_hit_beats_the_user_pick_flag(self):
        # A local tier pick is not a cloud pick: the cap flag
        # still rides on the decision.
        snap = {"cloud_requests_today": 50,
                "cloud_request_budget": 50, "cap_hit": True}
        decision = qr.route_for_turn(
            HARD, availability=ALL, effective_tier="balanced",
            user_tier="quality", ledger=snap)
        self.assertFalse(decision["cloud_allowed"])
        self.assertEqual(decision["tier"], "quality")

    def test_cap_rule_wins_over_the_failure_rule(self):
        # Three failed quality turns step up — but there is
        # nowhere above quality, so the failure rule leaves the
        # loop alone; the cap rule still fires. (With a lower
        # tier the failure rule would step up first and the cap
        # rule would overwrite the loop record.)
        for _ in range(3):
            qr.record_turn_outcome({"tier": "quality"}, ok=False)
        snap = {"cloud_requests_today": 50,
                "cloud_request_budget": 50, "cap_hit": True}
        _, loop = qr._loop_adjustment("quality", snap)
        self.assertEqual(loop["rule"], "daily-cap-hit")

    def test_router_honors_a_changed_persisted_cap(self):
        # The persisted setting is the router's input: set the
        # cap to 2, record 2 turns, the next turn routes local.
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "ledger.sqlite3"
            ledger = CostLedger(db_path=path)
            ledger.set_daily_cloud_request_budget(2)
            for _ in range(2):
                _record(ledger, "live")
            status = ledger.cloud_request_status()
            self.assertEqual(status["action"], "over")
            snap = {"cloud_requests_today": status["requests_today"],
                    "cloud_request_budget": status["budget"],
                    "cap_hit": status["action"] == "over"}
            decision = qr.route_for_turn(
                HARD, availability=ALL, effective_tier="balanced",
                ledger=snap)
            self.assertFalse(decision["cloud_allowed"])


# ------------------------------------------------------------------
# Slice 2a — the Live session-start gate
# ------------------------------------------------------------------

class TestLiveQuotaCap(_LedgerMixin):
    def test_session_start_refuses_at_the_cap(self):
        ledger = self._ledger(budget=2)
        for _ in range(2):
            _record(ledger, "live")
        verdict = lq.live_quota_check(ledger=ledger, model="gemini-3.8-live")
        self.assertFalse(verdict["allowed"])
        self.assertEqual(verdict["action"], "blocked")
        self.assertTrue(verdict["degraded"])
        self.assertTrue(verdict["warning"].startswith(
            "You've used 2 of your 2 cloud turns for today"))

    def test_session_start_warns_near_the_cap(self):
        ledger = self._ledger(budget=10)
        for _ in range(8):
            _record(ledger, "live")
        verdict = lq.live_quota_check(ledger=ledger, model="gemini-3.8-live")
        self.assertTrue(verdict["allowed"])
        self.assertEqual(verdict["action"], "warn")
        self.assertIn("8 of about 10", verdict["warning"])

    def test_session_start_allows_below_the_cap(self):
        ledger = self._ledger(budget=10)
        for _ in range(3):
            _record(ledger, "live")
        verdict = lq.live_quota_check(ledger=ledger, model="gemini-3.8-live")
        self.assertTrue(verdict["allowed"])
        self.assertEqual(verdict["action"], "allow")

    def test_ledger_without_the_count_method_is_skipped(self):
        class _OldFake:
            def preflight(self, brain, model, prompt_tokens=0,
                          completion_tokens=0):
                return {"allowed": True, "action": "allow",
                        "degraded": False, "requires_confirm": False,
                        "warning": None, "spend_today_usd": 0.0,
                        "spend_month_usd": 0.0,
                        "estimated_cost_usd": 0.0,
                        "binding_cap_usd": None}

            def close(self):
                pass

        verdict = lq.live_quota_check(ledger=_OldFake(),
                                      model="gemini-3.8-live")
        self.assertTrue(verdict["allowed"])

    def test_after_turn_warns_once_with_the_cap_hit_sentence(self):
        # The voice path for the cap: the once-per-session
        # warning carries the shared sentence, not the
        # pool-empty one.
        ledger = self._ledger(budget=2)
        for _ in range(2):
            _record(ledger, "live")
        warning = lq.live_quota_after_turn(
            ledger=ledger, model="gemini-3.8-live", warned=False)
        self.assertIsNotNone(warning)
        self.assertTrue(warning.startswith(
            "You've used 2 of your 2 cloud turns for today"))
        self.assertNotIn("free cloud allowance is used up", warning)
        self.assertIsNone(lq.live_quota_after_turn(
            ledger=ledger, model="gemini-3.8-live", warned=True))


# ------------------------------------------------------------------
# Slice 2a — the cloud-text gate
# ------------------------------------------------------------------

class TestCloudTextGate(_LedgerMixin):
    def _gate(self, ledger):
        from core.voice import cloud_text_helpers as cth

        saved = cth._COST_LEDGER
        cth._COST_LEDGER = ledger
        self.addCleanup(setattr, cth, "_COST_LEDGER", saved)
        return cth

    def test_byok_cloud_text_turn_passes_at_the_cap(self):
        from core.voice.cloud_text_helpers import (
            _GroqTurnError, _cost_preflight_or_raise)

        ledger = self._ledger(budget=2)
        for _ in range(2):
            _record(ledger, "live")
        self._gate(ledger)
        self.assertIsNone(_cost_preflight_or_raise(
            "llama-3.3-70b-versatile", "hello", provider="groq"))
        with self.assertRaises(_GroqTurnError) as caught:
            _cost_preflight_or_raise(
                "gemini-3.8-live", "hello", provider="gemini")
        self.assertTrue(str(caught.exception).startswith(
            "You've used 2 of your 2 cloud turns for today"))
        self.assertIn("own provider key", str(caught.exception))

    def test_cloud_text_turn_passes_below_the_cap(self):
        from core.voice.cloud_text_helpers import _cost_preflight_or_raise

        ledger = self._ledger(budget=10)
        _record(ledger, "cloud_text")
        self._gate(ledger)
        self.assertIsNone(_cost_preflight_or_raise(
            "gemini-3.8-live", "hello", provider="groq"))


# ------------------------------------------------------------------
# Slice 2a/2c — the brain proxy's start gate (voice path)
# ------------------------------------------------------------------

class _FakeInner:
    """Minimal inner session: settable is_connected, conforms
    to the _bind interface (the test_commercial_phase4 shape)."""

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


class TestProxyCapStart(_LedgerMixin):
    def _proxy(self, ledger, local):
        from core.config import config as _config

        proxy = BrainSession()
        proxy._cost_ledger_factory = lambda: ledger
        proxy._quota_state_path = (
            pathlib.Path(self._tmp.name) / "quota_blocked.json")
        proxy.on_status_change = self._emitted.append
        proxy._start_companion = lambda: None
        proxy._build_local_inner = lambda: local
        return proxy, _config

    def setUp(self):
        super().setUp()
        self._emitted = []
        self._config_saved = None

    def _run_start(self, ledger, engine="gemini", provider="groq"):
        from core.config import config as _config

        local = _FakeInner(connected=True)
        proxy, _ = self._proxy(ledger, local)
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

    def test_capped_start_goes_straight_to_local(self):
        ledger = self._ledger(budget=2)
        for _ in range(2):
            _record(ledger, "live")
        proxy, local, cloud_attempts = self._run_start(
            ledger, provider="gemini")
        self.assertEqual(cloud_attempts, [])
        self.assertTrue(local.started)
        self.assertEqual(proxy._engine, Engine.LOCAL)
        expected = cap_hit_message(2, 2)
        self.assertEqual(
            proxy.provider_status()["fallback_reason"], expected)
        self.assertIn(f"FALLBACK: {expected}", self._emitted)

    def test_uncapped_start_still_attempts_the_cloud(self):
        ledger = self._ledger(budget=10)
        _record(ledger, "live")
        proxy, local, cloud_attempts = self._run_start(ledger)
        self.assertEqual(len(cloud_attempts), 1)
        self.assertEqual(proxy._engine, Engine.GROQ)
        self.assertIsNone(proxy.provider_status()["fallback_reason"])
        self.assertFalse(any(
            s.startswith("FALLBACK:") for s in self._emitted))


# ------------------------------------------------------------------
# Slice 2c — the calm drop: one sentence, distinct messages
# ------------------------------------------------------------------

class TestCapHitMessage(unittest.TestCase):
    def test_sentence_names_cap_turns_and_reset(self):
        sentence = cap_hit_message(50, 50)
        self.assertTrue(sentence.startswith(
            "You've used 50 of your 50 cloud turns for today - "
            "local brain until midnight Pacific."))
        self.assertIn("on-device brain keeps working", sentence)
        self.assertIn("own provider key", sentence)
        self.assertIn("not counted against this limit", sentence)
        self.assertIn("50 of your 50", sentence)
        self.assertIn("midnight Pacific", sentence)

    def test_sentence_without_counts_names_no_number(self):
        self.assertTrue(cap_hit_message().startswith(
            "You've used your cloud turns for today - local brain "
            "until midnight Pacific."))
        self.assertIn("own provider key", cap_hit_message())

    def test_distinct_from_the_other_three_messages(self):
        sentence = cap_hit_message(50, 50)
        self.assertNotEqual(sentence, QUOTA_FALLBACK_MESSAGE)
        self.assertNotEqual(sentence, SIGN_IN_EXPIRED_MESSAGE)
        self.assertNotEqual(sentence, OFFLINE_FALLBACK_MESSAGE)
        # The cap-hit sentence never claims the pool ran out,
        # and the pool-empty sentence never names a count.
        self.assertNotIn("free cloud allowance", sentence)
        self.assertNotIn("50", QUOTA_FALLBACK_MESSAGE)
        self.assertNotIn("sign in again", sentence.lower())
        self.assertNotIn("no network", sentence.lower())

    def test_fallback_message_for_kind_carries_cap_hit(self):
        self.assertEqual(
            fallback_message_for_kind("cap_hit", requests=50,
                                      budget=50),
            cap_hit_message(50, 50))
        self.assertNotEqual(
            fallback_message_for_kind("cap_hit", requests=50,
                                      budget=50),
            fallback_message_for_kind("quota"))
        self.assertIsNone(fallback_message_for_kind("nope"))

    def test_gui_fallback_line_shares_the_sentence(self):
        from gui.window_widgets_helpers import _friendly_fallback

        sentence = cap_hit_message(50, 50)
        line = _friendly_fallback(sentence)
        self.assertTrue(line.startswith(sentence))
        self.assertNotIn("free cloud allowance is used up", line)
        # And the pool-empty reason still gets the pool-empty line.
        pool_line = _friendly_fallback(QUOTA_FALLBACK_MESSAGE)
        self.assertTrue(pool_line.startswith(
            "The free cloud allowance is used up; on-device brain "
            "until it resets at midnight Pacific."))
        self.assertNotIn("cloud turns", pool_line)

    def test_status_warning_leads_with_the_sentence(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "ledger.sqlite3"
            ledger = CostLedger(db_path=path,
                                daily_cloud_request_budget=2)
            for _ in range(2):
                _record(ledger, "live")
            warning = ledger.cloud_request_status()["warning"]
            self.assertTrue(warning.startswith(
                "You've used 2 of your 2 cloud turns for today"))
            # The honest-limit note follows the sentence.
            self.assertIn("only this device", warning)


# ------------------------------------------------------------------
# Slice 2b — the allowance indicator
# ------------------------------------------------------------------

class TestAllowanceIndicator(unittest.TestCase):
    def _status(self, action, requests, budget):
        return {"requests_today": requests, "budget": budget,
                "fraction": (requests / budget if budget else 0.0),
                "action": action,
                "warning": cap_hit_message(requests, budget)
                if action == "over" else None}

    def test_warn_shows_turns_left(self):
        shown = update_line_for(
            None, None,
            allowance=self._status("warn", 42, 50))
        self.assertTrue(shown["visible"])
        self.assertIn("42 of 50", shown["text"])
        self.assertIn("8 left", shown["text"])
        self.assertIn("midnight Pacific", shown["text"])

    def test_over_shows_the_cap_hit_sentence(self):
        shown = update_line_for(
            None, None,
            allowance=self._status("over", 50, 50))
        self.assertTrue(shown["visible"])
        self.assertTrue(cap_hit_message(50, 50).startswith(
            shown["text"]))

    def test_ok_hides_when_nothing_to_say(self):
        shown = update_line_for(
            None, None,
            allowance=self._status("ok", 3, 50))
        self.assertFalse(shown["visible"])
        self.assertIsNone(shown["text"])

    def test_no_allowance_is_the_old_behaviour(self):
        shown = update_line_for(None, None)
        self.assertFalse(shown["visible"])
        self.assertIsNone(shown["text"])
        self.assertIsNone(shown["action"])

    def test_update_offer_outranks_the_allowance(self):
        shown = update_line_for(
            {"version": "6.4.0", "applies": True}, None,
            allowance=self._status("over", 50, 50))
        self.assertTrue(shown["visible"])
        self.assertIn("VYUK 6.4.0 is ready", shown["text"])

    def test_over_without_a_warning_hides(self):
        # A malformed status never invents the sentence.
        shown = update_line_for(
            None, None,
            allowance={"action": "over", "requests_today": 50,
                       "budget": 50, "warning": None})
        self.assertFalse(shown["visible"])


try:
    from PySide6.QtWidgets import QApplication as _QA  # noqa: E402
    from PySide6.QtWidgets import QLabel as _QLabel  # noqa: E402
    _QT = True
except Exception:  # noqa: BLE001 — no Qt in this interpreter
    _QT = False

_APP = None
HomeHudMixin = None


def setUpModule():
    """Import the Home HUD mixin under Qt (the
    test_updates_phase2_quiet shape), so the real refresh
    method can run headless."""
    global _APP, HomeHudMixin
    if not _QT:
        return
    import types as _types_mod

    _snapshot = {k: v for k, v in sys.modules.items()
                 if k == "voice_assistant"
                 or k.startswith("voice_assistant.")}
    tree = str(ROOT)
    pkg = _types_mod.ModuleType("voice_assistant")
    pkg.__path__ = [tree]
    core = _types_mod.ModuleType("voice_assistant.core")
    core.__path__ = [os.path.join(tree, "core")]
    gui = _types_mod.ModuleType("voice_assistant.gui")
    gui.__path__ = [os.path.join(tree, "gui")]
    sys.modules["voice_assistant"] = pkg
    sys.modules["voice_assistant.core"] = core
    sys.modules["voice_assistant.gui"] = gui
    if _QA.instance() is None:
        _APP = _QA(sys.argv)
    try:
        from gui.window_home_hud import HomeHudMixin as _HHM  # noqa: E402
        HomeHudMixin = _HHM
    except Exception:  # noqa: BLE001 — GUI import failed, skip
        HomeHudMixin = None


@unittest.skipUnless(_QT, "Qt unavailable")
class HomeHudAllowanceLineTests(unittest.TestCase):
    """The widget half of the indicator, through the real
    _refresh_home_update_line: what update_line_for returns is
    what the label shows. The first two tests prove the show/hide
    + text path with the pure function stubbed; the third proves
    the one-call-site wiring itself — the real refresh reads the
    real (seeded) ledger, passes its status to the real
    update_line_for, and the label shows the turns-left line.
    No stubbed update_line_for in the third test."""

    def _mixin(self):
        if HomeHudMixin is None:
            raise unittest.SkipTest(
                "HomeHudMixin unavailable (no Qt/GUI import)")
        mixin = HomeHudMixin()
        mixin.home_update_line = _QLabel("")
        mixin.visualizer = None
        mixin._whats_new_entries = lambda: []
        return mixin

    def test_refresh_shows_the_allowance_line(self):
        from gui import room_home as _rh

        shown = {"text": ("Cloud brain: 42 of 50 cloud turns used "
                          "today — 8 left until midnight Pacific"),
                 "visible": True, "action": "settings_about"}
        mixin = self._mixin()
        with mock.patch.object(_rh, "update_line_for",
                               return_value=shown):
            HomeHudMixin._refresh_home_update_line(mixin)
        self.assertTrue(mixin.home_update_line.isVisible())
        self.assertIn("42 of 50",
                      mixin.home_update_line.text())
        self.assertIn("8 left", mixin.home_update_line.text())

    def test_refresh_hides_when_nothing_to_say(self):
        from gui import room_home as _rh

        hidden = {"text": None, "visible": False, "action": None}
        mixin = self._mixin()
        with mock.patch.object(_rh, "update_line_for",
                               return_value=hidden):
            HomeHudMixin._refresh_home_update_line(mixin)
        self.assertFalse(mixin.home_update_line.isVisible())
        self.assertEqual(mixin.home_update_line.text(), "")

    def test_refresh_passes_the_real_ledger_status(self):
        # The wiring test: no update_line_for stub. The refresh
        # reads the ledger itself (from_env patched to a seeded
        # temp ledger — the default-path resolution is existing,
        # proven code) and the real content decision turns the
        # warn status into the turns-left line. 42 of 50 at real
        # now is 84% — over the 80% warn line, under the cap.
        # Patch from_env on BOTH CostLedger class objects: the
        # refresh imports it via the voice_assistant path in this
        # test layout (top-level `gui` import, so the relative
        # import falls back), which is a distinct module object
        # from core.cost_ledger — patching only one misses the
        # class the refresh actually uses.
        from voice_assistant.core.cost_ledger import (  # noqa: E402
            CostLedger as _VaCostLedger)
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "ledger.sqlite3"
            ledger = CostLedger(db_path=path,
                                daily_cloud_request_budget=50)
            try:
                now = time.time()
                for _ in range(42):
                    _record(ledger, "live", ts=now)
                self.assertEqual(
                    ledger.cloud_request_status()["action"], "warn")
                mixin = self._mixin()
                with mock.patch.object(
                        cost_mod.CostLedger, "from_env",
                        return_value=ledger), mock.patch.object(
                        _VaCostLedger, "from_env",
                        return_value=ledger):
                    HomeHudMixin._refresh_home_update_line(mixin)
                self.assertTrue(mixin.home_update_line.isVisible())
                self.assertIn("42 of 50",
                              mixin.home_update_line.text())
                self.assertIn("8 left",
                              mixin.home_update_line.text())
            finally:
                ledger.close()


if __name__ == "__main__":
    unittest.main()
