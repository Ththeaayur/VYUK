import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import power_policy as pp
from core.resilience.resilience_clock import (
    classify_dual_clock,
    deadline_expired,
    deadline_remaining,
    live_handle_alive,
    monotonic_deadline,
)
from core.resilience.resilience_power import CrashCounter, battery_state


class FakeBattery:
    def __init__(self, percent, plugged, secsleft=3600):
        self.percent = percent
        self.power_plugged = plugged
        self.secsleft = secsleft


class BatteryReadingValidationTests(unittest.TestCase):
    def test_out_of_range_percent_is_no_reading(self):
        for percent in (150, -5, float("nan"), float("inf"), True, "50"):
            self.assertIsNone(
                pp.detect_battery(
                    reader=lambda p=percent: FakeBattery(p, False)),
                percent)

    def test_unknown_plugged_state_is_not_on_battery(self):
        reading = pp.detect_battery(
            reader=lambda: FakeBattery(15, None))
        self.assertEqual(reading["percent"], 15)
        self.assertIsNone(reading["charging"])
        policy = pp.current_policy(battery=reading, metered=False)
        self.assertEqual(policy["power_source"], "unknown")
        self.assertFalse(policy["throttle_watchers"])
        self.assertIn("unknown", policy["reason"])

    def test_wild_time_left_is_dropped_not_fatal(self):
        for secs in (float("inf"), float("nan"), 10 ** 12, -1, True):
            reading = pp.detect_battery(
                reader=lambda s=secs: FakeBattery(50, False, s))
            self.assertEqual(reading["percent"], 50)
            self.assertIsNone(reading["minutes_left"], secs)
        reading = pp.detect_battery(
            reader=lambda: FakeBattery(50, False, 5400))
        self.assertEqual(reading["minutes_left"], 90)

    def test_injected_battery_dict_is_validated(self):
        for battery in ({}, {"percent": 150, "charging": False},
                        {"percent": "50", "charging": "false"},
                        {"percent": 50, "charging": "false"},
                        {"percent": True, "charging": False}):
            policy = pp.current_policy(battery=battery, metered=False)
            self.assertEqual(policy["power_source"], "unknown", battery)
            self.assertFalse(policy["throttle_watchers"], battery)

    def test_summary_unknown_is_not_ac_and_no_inference_claim(self):
        policy = pp.current_policy(
            battery={"percent": None, "charging": None}, metered=False)
        summary = pp.policy_summary(policy)
        self.assertIn("Power source unknown", summary)
        self.assertNotIn("On AC power", summary)
        battery_policy = pp.current_policy(
            battery={"percent": 15, "charging": False}, metered=False)
        summary = pp.policy_summary(battery_policy)
        self.assertIn("slowed x8", summary)
        self.assertNotIn("inference", summary)
        self.assertNotIn("inference", battery_policy["reason"])

    def test_poll_and_factor_arithmetic_is_bounded(self):
        self.assertEqual(pp.watcher_poll_seconds(float("nan")), 30.0)
        self.assertEqual(pp.watcher_poll_seconds(-30), 30.0)
        self.assertEqual(
            pp.watcher_poll_seconds(
                30, {"throttle_watchers": True,
                     "watcher_multiplier": float("nan")}), 120.0)
        self.assertEqual(
            pp.watcher_poll_seconds(
                30, {"throttle_watchers": True,
                     "watcher_multiplier": 10 ** 9}), 1920.0)
        for value in (float("nan"), float("inf"), "x", True, None):
            self.assertEqual(
                pp.local_inference_factor(
                    {"local_inference_factor": value}), 1.0)
        self.assertEqual(
            pp.local_inference_factor(
                {"local_inference_factor": 2}), 1.0)
        self.assertEqual(
            pp.local_inference_factor(
                {"local_inference_factor": -1}), 0.0)


class BatterySurfaceTests(unittest.TestCase):
    def _fake_psutil(self, battery):
        return types.SimpleNamespace(
            sensors_battery=lambda: battery,
            POWER_TIME_UNLIMITED=-2, POWER_TIME_UNKNOWN=-1)

    def test_battery_info_never_crashes_or_overclaims(self):
        from core.desktop.control_plus_desktop import battery_info

        cases = [
            (FakeBattery(150, False, float("inf")), "not a sane"),
            (FakeBattery(50, None, 3600), "charging state unknown"),
            (FakeBattery(50, False, float("inf")), "Battery: 50%"),
            (FakeBattery(50, False, 5400), "1h 30m"),
        ]
        for battery, expected in cases:
            with mock.patch.dict(
                    sys.modules, {"psutil": self._fake_psutil(battery)}):
                self.assertIn(expected, battery_info())

    def test_resilience_battery_state_validates(self):
        with mock.patch.dict(
                sys.modules,
                {"psutil": self._fake_psutil(FakeBattery(150, False))}):
            self.assertFalse(battery_state()["available"])
        with mock.patch.dict(
                sys.modules,
                {"psutil": self._fake_psutil(FakeBattery(50, None))}):
            state = battery_state()
            self.assertTrue(state["available"])
            self.assertIsNone(state["power_plugged"])


class WatcherPowerTests(unittest.TestCase):
    def _engine(self, reading, policy=None):
        from core.watchers import WatcherEngine

        events = []
        engine = WatcherEngine(
            on_event=lambda kind, message: events.append((kind, message)),
            probes={"battery": lambda: reading},
            power_policy=policy)
        return engine, events

    def test_unknown_charging_fires_no_low_claim(self):
        engine, events = self._engine((5, None, None))
        out = []
        engine._watch_battery(out)
        self.assertEqual(events, [])
        self.assertEqual(engine._last_batt_percent, 5)
        self.assertIsNone(engine._last_batt_charging)

    def test_out_of_range_percent_fires_nothing(self):
        for percent in (150, -5, float("nan")):
            engine, events = self._engine((percent, False, None))
            engine._watch_battery([])
            self.assertEqual(events, [], percent)

    def test_throttle_applies_once_low_has_fired(self):
        policy = lambda: pp.current_policy(
            battery={"percent": 15, "charging": False}, metered=False)
        engine, events = self._engine((15, False, None), policy=policy)
        engine._watch_battery([])
        self.assertTrue(any(kind == "battery_low" for kind, _ in events))
        self.assertEqual(engine.current_poll_seconds(), 240.0)

    def test_fast_poll_only_while_approaching_low(self):
        policy = lambda: pp.current_policy(
            battery={"percent": 24, "charging": False}, metered=False)
        engine, _events = self._engine((24, False, None), policy=policy)
        engine._watch_battery([])
        self.assertEqual(engine.current_poll_seconds(), 5.0)


class SleepClockTests(unittest.TestCase):
    def test_non_finite_records_are_unknown_never_sleep(self):
        base = {"wall": 1000, "monotonic": 100, "session_id": "s"}
        for now in (
                {"wall": float("inf"), "monotonic": 101,
                 "session_id": "s"},
                {"wall": "2000", "monotonic": 101, "session_id": "s"},
                {"wall": 2000, "monotonic": float("nan"),
                 "session_id": "s"},
                {"wall": True, "monotonic": 101, "session_id": "s"}):
            self.assertEqual(
                classify_dual_clock(base, now)["verdict"], "unknown")
        self.assertEqual(
            classify_dual_clock(
                base, {"wall": 2000, "monotonic": 101,
                       "session_id": "s"},
                tolerance_s=float("nan"))["verdict"], "unknown")

    def test_handle_fails_closed_on_broken_numbers(self):
        base = {"wall": 1000, "monotonic": 100, "session_id": "s"}
        now = {"wall": 1300, "monotonic": 101, "session_id": "s"}
        self.assertFalse(live_handle_alive(
            base, now, window_s=float("nan"),
            suspend_confirmed=True)["alive"])
        self.assertFalse(live_handle_alive(
            base, now, suspend_confirmed=True,
            expiry_mono=float("inf"))["alive"])
        self.assertTrue(live_handle_alive(
            base, now, suspend_confirmed=True)["alive"])

    def test_deadline_helpers_reject_broken_numbers(self):
        with self.assertRaises(ValueError):
            monotonic_deadline(float("nan"), clock=lambda: 5)
        with self.assertRaises(ValueError):
            monotonic_deadline(-1, clock=lambda: 5)
        self.assertEqual(
            deadline_remaining(float("nan"), clock=lambda: 5), 0.0)
        self.assertTrue(
            deadline_expired(float("inf"), clock=lambda: 5))

    def test_future_crash_stamps_do_not_count_forever(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "crashes.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump([10 ** 10, 10 ** 10, 10 ** 10], handle)
            counter = CrashCounter(path)
            self.assertEqual(counter.count_recent(now=1000), 0)
            self.assertFalse(counter.should_enter_safe_mode(now=1000))


class MidDownloadTransitionTests(unittest.TestCase):
    def test_resumable_pauses_and_keeps_partial_on_metered_flip(self):
        from core.resilience import resilience_offline

        class Resp:
            status = 200
            headers = {}

            def __init__(self):
                self.reads = 0

            def read(self, _size):
                self.reads += 1
                return b"x" * 100 if self.reads == 1 else b"y" * 100

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        ticks = iter([0.0, 0.0, 3.0, 3.0])
        with tempfile.TemporaryDirectory() as tmp:
            dest = os.path.join(tmp, "file.bin")
            with mock.patch.object(
                    resilience_offline.urllib.request, "urlopen",
                    lambda req, timeout=None: Resp()), \
                    mock.patch.object(
                        resilience_offline.time, "monotonic",
                        lambda: next(ticks, 3.0)), \
                    mock.patch(
                        "core.power_policy.current_policy",
                        return_value={"pause_downloads": False}), \
                    mock.patch(
                        "core.power_policy.downloads_still_allowed",
                        return_value=False):
                result = resilience_offline.download_resumable(
                    "https://example.invalid/file.bin", dest)
            self.assertEqual(result["status"], "error")
            self.assertIn("became metered", result["error"])
            self.assertEqual(result["bytes_written"], 100)
            self.assertTrue(os.path.isfile(dest))


if __name__ == "__main__":
    unittest.main()
