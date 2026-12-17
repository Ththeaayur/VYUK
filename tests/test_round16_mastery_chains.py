import io
import math
import unittest
from unittest import mock

import numpy as np
from PIL import Image

from core import click_anywhere_tool as cat
from core.desktop import live_staleness as ls
from core.desktop import reflex_loop as rl


def _png(arr):
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="PNG")
    return buf.getvalue()


def _ruleset(**rule_over):
    rule = {
        "id": "r",
        "state": "s",
        "trigger": {"kind": "probe", "rect": [0, 0, 16, 16],
                    "op": "dark_pixels_gt", "value": 10},
        "action": {"kind": "press", "key": "space",
                   "rung": "scancode"},
        "cooldown_ms": 20,
        "verify": {"rect": [0, 0, 16, 16], "op": "changed",
                   "value": 0.02, "settle_frames": 2},
    }
    rule.update(rule_over)
    return {"roi": [0, 0, 64, 64], "initial_state": "s",
            "rules": [rule]}


class _Actuator:
    def __init__(self):
        self.calls = []

    def press(self, *args, **kwargs):
        self.calls.append(("press", args))
        return True

    def click(self, *args, **kwargs):
        self.calls.append(("click", args))
        return True

    def move(self, *args, **kwargs):
        return True

    def scroll(self, *args, **kwargs):
        return True

    def hold_down(self, *args, **kwargs):
        return True

    def release(self, *args, **kwargs):
        return True


def _engine(frames, raw=None, stop_check=None):
    ruleset, errors = rl.compile_rule_set(raw or _ruleset())
    assert not errors, errors
    iterator = iter(frames)
    actuator = _Actuator()
    clock = [1000.0]
    engine = rl.ReflexEngine(
        ruleset, frame_source=lambda: next(iterator),
        actuator=actuator, clock=lambda: clock[0],
        stop_check=stop_check)
    return engine, actuator, clock


DARK = np.zeros((64, 64), dtype=np.uint8)
LIGHT = np.full((64, 64), 255, dtype=np.uint8)


class TestStaleFrame(unittest.TestCase):
    def test_old_frame_timestamp_never_acts(self):
        engine, actuator, _clock = _engine(
            [{"ok": True, "frame": DARK, "timestamp": 0.0}])
        record = engine.step()
        self.assertEqual(actuator.calls, [])
        self.assertEqual(record["outcome"], "frame_stale")

    def test_future_and_malformed_timestamps_never_act(self):
        for ts in (2000.0, "soon", float("nan"), float("inf"), True):
            engine, actuator, _clock = _engine(
                [{"ok": True, "frame": DARK, "timestamp": ts}])
            engine.step()
            self.assertEqual(actuator.calls, [], ts)

    def test_nan_and_empty_frames_are_misses_not_reuse(self):
        nan_frame = np.full((64, 64), np.nan)
        engine, actuator, clock = _engine([DARK, nan_frame])
        engine.step()
        clock[0] += 0.05
        record = engine.step()
        self.assertEqual(len(actuator.calls), 1)
        self.assertEqual(record["outcome"], "frame_miss")
        engine, actuator, _clock = _engine(
            [np.zeros((0, 0), dtype=np.uint8)])
        engine.step()
        self.assertEqual(actuator.calls, [])

    def test_identical_frame_does_not_refire_blind(self):
        engine, actuator, clock = _engine([DARK, DARK, DARK, LIGHT,
                                           DARK])
        for _ in range(5):
            clock[0] += 0.05
            engine.step()
        self.assertEqual(len(actuator.calls), 2)


class TestVerifyBaseline(unittest.TestCase):
    def test_effect_then_static_verifies_yes(self):
        engine, _actuator, clock = _engine(
            [DARK, LIGHT, LIGHT, LIGHT])
        for _ in range(4):
            clock[0] += 0.05
            engine.step()
        self.assertEqual(engine.records[0]["verified"], "yes")
        self.assertEqual(engine._unverified_streak, 0)

    def test_no_effect_verifies_no_and_streak_halts(self):
        raw = _ruleset()
        raw["rules"][0]["verify"]["settle_frames"] = 1
        frames = []
        for i in range(6):
            frame = DARK.copy()
            frame[63, 63] = 255 if i % 2 else 0
            frames.append(frame)
        engine, actuator, clock = _engine(frames, raw=raw)
        for _ in range(6):
            clock[0] += 0.05
            engine.step()
        self.assertEqual(engine.outcome, "paused")
        self.assertIsNotNone(engine.escalation)


class TestCompileBounds(unittest.TestCase):
    def test_non_finite_rule_numbers_refused(self):
        cases = [
            _ruleset(cooldown_ms=float("nan")),
            _ruleset(max_repeats=float("nan")),
            _ruleset(max_repeats=0),
            _ruleset(max_repeats=True),
        ]
        raw = _ruleset()
        raw["rules"][0]["verify"]["settle_frames"] = float("nan")
        cases.append(raw)
        raw = _ruleset()
        raw["rules"][0]["verify"]["settle_frames"] = 100000
        cases.append(raw)
        raw = _ruleset()
        raw["rules"][0]["trigger"]["value"] = float("inf")
        cases.append(raw)
        raw = _ruleset()
        raw["rules"][0]["action"] = {
            "kind": "click", "x": float("inf"), "y": True,
            "rung": "vk"}
        cases.append(raw)
        raw = _ruleset()
        raw["rules"][0]["trigger"] = {"kind": "timer",
                                      "after_ms": -5}
        cases.append(raw)
        raw = _ruleset()
        raw["roi"] = [0, 0, float("nan"), 64]
        cases.append(raw)
        for raw in cases:
            ruleset, errors = rl.compile_rule_set(raw)
            self.assertIsNone(ruleset, raw)
            self.assertTrue(errors, raw)

    def test_run_bound_invalid_is_bounded_not_unbounded(self):
        engine, actuator, _clock = _engine([DARK] * 5)
        report = engine.run(max_iterations=float("inf"))
        self.assertEqual(report["outcome"], "bounded")
        self.assertEqual(actuator.calls, [])


class TestStopMidChain(unittest.TestCase):
    def test_stop_raised_during_verify_blocks_the_act(self):
        state = {"stop": False}

        def stop_check():
            return state["stop"]

        changed = DARK.copy()
        changed[63, 63] = 255
        engine, actuator, clock = _engine(
            [DARK, changed], stop_check=stop_check)
        original = engine._check_verifies
        calls = [0]

        def verify_then_stop(frame, frac):
            original(frame, frac)
            calls[0] += 1
            if calls[0] > 1:
                state["stop"] = True

        engine._check_verifies = verify_then_stop
        engine.step()
        self.assertEqual(len(actuator.calls), 1)
        clock[0] += 0.05
        record = engine.step()
        self.assertEqual(record["outcome"], "stopped")
        self.assertEqual(len(actuator.calls), 1)


class TestMovedOccludedTarget(unittest.TestCase):
    def test_mark_without_stamp_reobserves(self):
        for mark, obs in (
                ({"number": 1, "x": 10, "y": 20}, {"stamp": "s2"}),
                ({"number": 1, "stamp": "old", "x": 10, "y": 20}, {}),
                ({"number": 1, "x": 10, "y": 20}, {})):
            result = cat.re_ground_mark(mark, obs)
            self.assertEqual(result["status"], "re-observe")

    def test_ladder_rejects_broken_candidates(self):
        for cand in (
                {"rung": "ocr", "x": 1, "y": 2,
                 "confidence": float("inf"), "label": "a"},
                {"rung": "ocr", "x": float("nan"), "y": 2,
                 "confidence": 0.9, "label": "a"},
                {"rung": "ocr", "x": True, "y": 2,
                 "confidence": 0.9, "label": "a"},
                {"rung": "ocr", "x": 1, "y": 2,
                 "confidence": 1.5, "label": "a"}):
            picked = cat.click_ladder_pick([cand])
            self.assertEqual(picked["status"], "refuse", cand)

    def test_desktop_picker_never_picks_corner_or_nan(self):
        vision = lambda target: {"status": "unavailable",
                                 "reason": "off"}
        shortcut = lambda *a, **k: None
        snapshots = [
            {"controls": [], "marks": [],
             "ocr_words": [{"text": "Save", "box": {}}]},
            {"controls": [{"name": "Save", "type": "Button",
                           "rect": [float("nan"), 0, 100, 50]}],
             "marks": [], "ocr_words": []},
            {"controls": [{"name": "Save", "type": "Button",
                           "rect": ["a", 0, 100, 50]}],
             "marks": [], "ocr_words": []},
            {"controls": [{"name": "Save", "type": "Button",
                           "rect": [0, 0, 100, 50],
                           "occluded": True}],
             "marks": [], "ocr_words": []},
        ]
        for snap in snapshots:
            picked = cat.pick_desktop(
                snap, "Save", shortcut_fn=shortcut,
                vision_fn=vision)
            self.assertNotEqual(picked["status"], "pick", snap)

    def test_browser_picker_never_picks_corner(self):
        vision = lambda target: {"status": "unavailable",
                                 "reason": "off"}
        observations = [
            {"dom": [{"name": "Save", "box": {}}]},
            {"dom": [{"name": "Save",
                      "box": {"x": 0, "y": 0, "width": 0,
                              "height": 0}}]},
            {"dom": [], "ocr_words": [{"text": "Save", "box": {}}]},
            {"dom": [{"name": "Save", "occluded": True,
                      "box": {"x": 10, "y": 10, "width": 50,
                              "height": 20}}]},
        ]
        for obs in observations:
            picked = cat.pick_browser(obs, "Save", vision_fn=vision)
            self.assertNotEqual(picked["status"], "pick", obs)

    def test_small_occluder_reads_stale(self):
        base = np.full((90, 160), 200, dtype=np.uint8)
        occluded = base.copy()
        occluded[40:48, 80:96] = 0
        ls.clear_delivery_ledger()
        try:
            self.assertTrue(ls.record_delivery(_png(base)))
            verdict = ls.check_staleness(
                grab=lambda: (160, 90, occluded.tobytes()))
            self.assertEqual(verdict["verdict"], "stale")
            verdict = ls.check_staleness(
                grab=lambda: (160, 90, base.tobytes()))
            self.assertEqual(verdict["verdict"], "fresh")
        finally:
            ls.clear_delivery_ledger()


class TestVisibleToggleRetry(unittest.TestCase):
    def _run(self, **kwargs):
        clicks = []
        with mock.patch.object(
                cat, "resolve_click_point",
                lambda x, y, space="physical": {
                    "ok": True, "point": (x, y)}), \
                mock.patch.object(
                    cat, "bring_window_at_point_to_front",
                    lambda x, y: (True, True, {})), \
                mock.patch.object(
                    cat, "_foreground_title", lambda: "App"), \
                mock.patch.object(
                    cat, "_verify_region_hash", lambda x, y: "same"), \
                mock.patch.object(
                    cat, "_downloads_snapshot", lambda d: {}), \
                mock.patch.object(
                    cat, "visible_click",
                    lambda x, y: (clicks.append((x, y))
                                  or (True, {}))):
            result = cat._visible_click_with_verify(
                100, 100, route="sight", target="100,100", **kwargs)
        return clicks, result

    def test_toggle_click_is_never_retried(self):
        clicks, result = self._run(state_change=True)
        self.assertEqual(len(clicks), 1)
        self.assertFalse(result["effect_seen"])
        self.assertIn("undo", result["report"])

    def test_plain_click_still_retries_once(self):
        clicks, result = self._run()
        self.assertEqual(len(clicks), 2)
        self.assertFalse(result["effect_seen"])

    def test_ground_call_rejects_bool_point(self):
        with mock.patch.object(
                cat, "_gemini_vision_text",
                lambda *a, **k: ('{"x": true, "y": 5}', None)):
            point, error = cat.gemini_ground_call(b"img", "Save")
        self.assertIsNone(point)
        self.assertIsNotNone(error)


if __name__ == "__main__":
    unittest.main()
