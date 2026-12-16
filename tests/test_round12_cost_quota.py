import os
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timezone
from unittest import mock

from core.cost_ledger import CostLedger, extract_usage


class _Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self._tmp.name, "ledger.sqlite3")

    def tearDown(self):
        self._tmp.cleanup()

    def ledger(self, **kw):
        return CostLedger(db_path=self.path, **kw)

    def seed_live(self, ledger, n):
        for _ in range(n):
            ledger.record_live_turn("gemini-3.8-live")


class CapBoundaryTests(_Base):
    def test_49_50_51_boundary(self):
        ledger = self.ledger()
        self.seed_live(ledger, 39)
        self.assertEqual(
            ledger.cloud_request_status()["action"], "ok")
        self.seed_live(ledger, 1)
        self.assertEqual(
            ledger.cloud_request_status()["action"], "warn")
        self.seed_live(ledger, 9)
        self.assertEqual(ledger.cloud_requests_day(), 49)
        gate = ledger.pool_call_gate("vision")
        self.assertTrue(gate["allowed"])
        self.assertEqual(gate["requests_today"], 50)
        self.assertEqual(
            ledger.cloud_request_status()["action"], "over")
        gate = ledger.pool_call_gate("vision")
        self.assertFalse(gate["allowed"])
        self.assertEqual(ledger.cloud_requests_day(), 50)

    def test_concurrent_gate_admits_exactly_one_at_49(self):
        seed = self.ledger()
        self.seed_live(seed, 49)
        seed.close()
        barrier = threading.Barrier(10)
        results = []

        def attempt():
            led = CostLedger(db_path=self.path)
            barrier.wait(timeout=10)
            results.append(led.pool_call_gate("vision")["allowed"])
            led.close()

        threads = [threading.Thread(target=attempt)
                   for _ in range(10)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(sum(results), 1)
        self.assertEqual(self.ledger().cloud_requests_day(), 50)

    def test_reservation_released_by_recorded_row(self):
        ledger = self.ledger()
        gate = ledger.pool_call_gate("cloud_text")
        self.assertTrue(gate["allowed"])
        self.assertEqual(ledger.cloud_requests_day(), 1)
        ledger.record_from_usage(
            "cloud_text", "gemini-2.5-flash",
            {"prompt_tokens": 10, "completion_tokens": 5},
            provider="gemini", pool_reserved=True)
        self.assertEqual(ledger.cloud_requests_day(), 1)

    def test_failed_attempt_keeps_reservation_counted(self):
        ledger = self.ledger()
        ledger.pool_call_gate("cloud_text")
        self.assertEqual(ledger.cloud_requests_day(), 1)

    def test_private_gated_turn_counts_once(self):
        from core import config as config_mod

        ledger = self.ledger()
        ledger.pool_call_gate("cloud_text")
        old = config_mod.config.private_mode
        config_mod.config.private_mode = True
        try:
            row = ledger.record_from_usage(
                "cloud_text", "gemini-2.5-flash",
                {"prompt_tokens": 10, "completion_tokens": 5},
                provider="gemini", pool_reserved=True)
        finally:
            config_mod.config.private_mode = old
        self.assertEqual(row, 0)
        self.assertEqual(ledger.cloud_requests_day(), 1)
        self.assertEqual(ledger.recent_turns(), [])

    def test_confirm_approved_spend_still_pool_gated(self):
        from core.voice import cloud_text_helpers as helpers

        ledger = self.ledger(
            daily_cap_usd=0.0001, daily_cloud_request_budget=1,
            confirm_callback=lambda warning: True)
        ledger.record_turn("cloud_text", "m", cost_usd=1.0)
        self.seed_live(ledger, 1)
        old = helpers._COST_LEDGER
        helpers._COST_LEDGER = ledger
        try:
            with self.assertRaises(Exception) as ctx:
                helpers._cost_preflight_or_raise(
                    "gpt-6.1-terra", "hello", provider="gemini")
        finally:
            helpers._COST_LEDGER = old
        self.assertIn("cloud turns", str(ctx.exception))


class ByokExemptionTests(_Base):
    def test_provider_column_decides_not_model_name(self):
        ledger = self.ledger()
        ledger.record_from_usage(
            "cloud_text", "gemini-2.5-flash",
            {"prompt_tokens": 10, "completion_tokens": 5},
            provider="openai")
        self.assertEqual(ledger.cloud_requests_day(), 0)
        ledger.record_from_usage(
            "cloud_text", "custom-model",
            {"prompt_tokens": 10, "completion_tokens": 5},
            provider="gemini")
        self.assertEqual(ledger.cloud_requests_day(), 1)

    def test_legacy_rows_fall_back_to_model_shape(self):
        ledger = self.ledger()
        ledger.record_turn("cloud_text", "gemini-2.5-flash",
                           cost_usd=0.0)
        ledger.record_turn("cloud_text", "geminiX-custom",
                           cost_usd=0.0)
        ledger.record_turn("cloud_text", "gpt-6.1-terra",
                           cost_usd=0.0)
        self.assertEqual(ledger.cloud_requests_day(), 1)

    def test_non_gemini_pool_gate_exempt_and_uncounted(self):
        ledger = self.ledger(daily_cloud_request_budget=1)
        self.seed_live(ledger, 1)
        gate = ledger.pool_call_gate("vision", provider="openai")
        self.assertTrue(gate["allowed"])
        self.assertEqual(ledger.cloud_requests_day(), 1)
        ledger._note_pool_call("vision", provider="groq")
        self.assertEqual(ledger.cloud_requests_day(), 1)

    def test_provider_spend_attribution_custom_model(self):
        ledger = self.ledger()
        ledger.record_from_usage(
            "cloud_text", "my-custom-model",
            {"prompt_tokens": 1000000, "completion_tokens": 0},
            provider="openai")
        ledger.set_rate("my-custom-model", 2.0, 4.0)
        ledger.record_from_usage(
            "cloud_text", "my-custom-model",
            {"prompt_tokens": 1000000, "completion_tokens": 0},
            provider="openai")
        self.assertAlmostEqual(
            ledger.spend_month_for_provider("openai"), 2.0)


class SanitizationTests(_Base):
    def test_extract_usage_rejects_junk_counts(self):
        for usage in (
                {"prompt_tokens": -5, "completion_tokens": -1},
                {"prompt_tokens": True, "completion_tokens": False},
                {"prompt_tokens": float("inf"),
                 "completion_tokens": float("nan")},
                {"prompt_tokens": 10.9, "completion_tokens": 2.5}):
            prompt, completion, measurement = extract_usage(usage)
            self.assertEqual((prompt, completion), (None, None))
            self.assertEqual(measurement, "estimated")

    def test_negative_usage_never_negative_spend(self):
        ledger = self.ledger()
        ledger.record_from_usage(
            "cloud_text", "gpt-6.1-terra",
            {"prompt_tokens": -1000000, "completion_tokens": -5},
            provider="openai")
        self.assertEqual(ledger.spend_day(), 0.0)
        ledger.record_turn("cloud_text", "m", cost_usd=-100.0,
                           prompt_tokens=-3)
        self.assertEqual(ledger.spend_day(), 0.0)

    def test_constructor_rejects_invalid_caps_and_budget(self):
        for kw in ({"daily_cap_usd": 0.0},
                   {"daily_cap_usd": -1.0},
                   {"monthly_cap_usd": float("nan")},
                   {"per_turn_cap_usd": float("inf")},
                   {"daily_cloud_request_budget": 0},
                   {"daily_cloud_request_budget": -5},
                   {"daily_cloud_request_budget": True}):
            with self.assertRaises(ValueError):
                self.ledger(**kw)

    def test_mutated_invalid_cap_blocks_preflight(self):
        ledger = self.ledger(daily_cap_usd=10.0)
        ledger.daily_cap_usd = 0.0
        verdict = ledger.preflight("cloud_text", "gpt-6.1-terra",
                                   100, 100)
        self.assertFalse(verdict["allowed"])
        self.assertEqual(verdict["action"], "blocked")
        local = ledger.preflight("local", "m", 100, 100)
        self.assertTrue(local["allowed"])

    def test_env_inf_cap_reads_uncapped_not_infinite(self):
        with mock.patch.dict(
                os.environ,
                {"VYUK_COST_DAILY_CAP_USD": "inf"}):
            ledger = CostLedger.from_env(db_path=self.path)
        self.assertIsNone(ledger.daily_cap_usd)

    def test_estimate_matches_recorded_exact_cost(self):
        ledger = self.ledger()
        estimate, _ = ledger.estimate_cost(
            "gpt-6.1-terra", 2000, 500)
        ledger.record_from_usage(
            "cloud_text", "gpt-6.1-terra",
            {"prompt_tokens": 2000, "completion_tokens": 500},
            provider="openai")
        self.assertAlmostEqual(ledger.spend_day(), estimate)

    def test_estimate_clamps_negative_tokens(self):
        ledger = self.ledger(per_turn_cap_usd=0.01)
        cost, _ = ledger.estimate_cost(
            "gpt-6.1-terra", -100000, -100000)
        self.assertEqual(cost, 0.0)


class ResetBoundaryTests(_Base):
    def test_pacific_day_bounds_dst(self):
        from core.cost_ledger import _pacific_day_bounds

        for day, hours in (("2026-03-08", 23),
                           ("2026-11-01", 25),
                           ("2026-12-16", 24)):
            start, end = _pacific_day_bounds(day)
            self.assertEqual((end - start) / 3600, hours)

    def test_rows_split_at_pacific_midnight(self):
        from core.cost_ledger import _pacific_day_bounds

        ledger = self.ledger()
        start, end = _pacific_day_bounds("2026-12-15")
        ledger.record_turn("live", "gemini-3.8-live",
                           ts=start - 1, provider="gemini")
        ledger.record_turn("live", "gemini-3.8-live",
                           ts=start, provider="gemini")
        ledger.record_turn("live", "gemini-3.8-live",
                           ts=end - 1, provider="gemini")
        ledger.record_turn("live", "gemini-3.8-live",
                           ts=end, provider="gemini")
        self.assertEqual(
            ledger.cloud_requests_day("2026-12-15"), 2)
        self.assertEqual(
            ledger.cloud_requests_day("2026-12-16"), 1)

    def test_brain_pacific_today_converts_aware(self):
        from core.brain.brain_session_core import _pacific_today

        moment = datetime(2026, 12, 16, 5, 0,
                          tzinfo=timezone.utc)
        self.assertEqual(_pacific_today(moment), "2026-12-15")

    def test_quota_block_write_preserves_providers(self):
        from core.brain.brain_session_core import (
            _read_quota_blocked_day, _write_quota_blocked_day)

        path = os.path.join(self._tmp.name, "quota.json")
        _write_quota_blocked_day("2026-12-15", path,
                                 provider="gemini")
        _write_quota_blocked_day("2026-12-16", path)
        self.assertEqual(
            _read_quota_blocked_day(path, provider="gemini"),
            "2026-12-15")
        self.assertEqual(_read_quota_blocked_day(path),
                         "2026-12-16")

    def test_budget_persists_across_instances(self):
        ledger = self.ledger()
        ledger.set_daily_cloud_request_budget(37)
        self.assertEqual(
            self.ledger().daily_cloud_request_budget, 37)


class MigrationTests(_Base):
    def test_old_schema_gains_provider_column(self):
        conn = sqlite3.connect(self.path)
        conn.execute(
            "CREATE TABLE turns (id INTEGER PRIMARY KEY"
            " AUTOINCREMENT, ts REAL NOT NULL, day TEXT NOT NULL,"
            " month TEXT NOT NULL, brain TEXT NOT NULL,"
            " model TEXT NOT NULL, prompt_tokens INTEGER,"
            " completion_tokens INTEGER, measurement TEXT NOT NULL,"
            " rate_in_per_m REAL, rate_out_per_m REAL,"
            " rate_source TEXT NOT NULL, cost_usd REAL)")
        conn.commit()
        conn.close()
        ledger = self.ledger()
        ledger.record_from_usage(
            "cloud_text", "custom",
            {"prompt_tokens": 1, "completion_tokens": 1},
            provider="gemini")
        self.assertEqual(ledger.cloud_requests_day(), 1)


class MeterTests(_Base):
    def test_remaining_never_negative(self):
        from core.voice import cloud_text_helpers as helpers

        ledger = self.ledger()
        ledger.set_rate("gpt-6.1-terra", 10.0, 10.0)
        ledger.record_from_usage(
            "cloud_text", "gpt-6.1-terra",
            {"prompt_tokens": 1000000, "completion_tokens": 0},
            provider="openai")
        old = helpers._COST_LEDGER
        helpers._COST_LEDGER = ledger
        try:
            with mock.patch.object(
                    helpers, "_byok_monthly_cap_usd",
                    return_value=1.0):
                meter = helpers.byok_spend_meter("openai")
        finally:
            helpers._COST_LEDGER = old
        self.assertEqual(meter["remaining_usd"], 0.0)
        self.assertGreater(meter["spent_usd"], 1.0)


if __name__ == "__main__":
    unittest.main()
