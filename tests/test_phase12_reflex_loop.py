"""Phase 12 — reflex loop (two-tier real-time loop).

Headless tests for the reflex engine (core/desktop/reflex_loop.py)
and the ReflexTimings ring (core/voice/live_latency.py): rule
compilation checks (§4e), the §6a/§6b hot-loop contents (§9.3 —
zero funnel / disk / OCR / network calls per iteration), hold
lifecycle, stop word, async verify, strip-confined template
match, session ownership of the capture loop, degraded mode, and
the two proofs run against synthetic frame sources (R-1 Dino,
R-2 moving-target clicker). No Windows, no display, no network.
"""

import builtins
import os
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from core.desktop import reflex_loop as rl  # noqa: E402
from core.desktop.input_ladder import RungMemory  # noqa: E402
from core.voice.live_latency import ReflexTimings  # noqa: E402

FRAME_MS = 1000.0 / 60.0


class FakeClock:
    """Monotonic clock that only advances when the test says so."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, ms):
        self.now += ms / 1000.0


class FakeMemory:
    """RungMemory stand-in with a fixed verified rung per action."""

    def __init__(self, rungs=None):
        self.rungs = ({"hotkey": "scancode", "click": "vk",
                       "hold": "scancode"} if rungs is None else rungs)
        self.record_calls = []

    def remembered(self, app, action):
        return self.rungs.get(action)

    def record(self, app, action, rung, ok):
        self.record_calls.append((app, action, rung, ok))


def _light_frame(w=400, h=300, value=240):
    return np.full((h, w, 3), value, dtype=np.uint8)


class DinoSim:
    """Synthetic Dino (R-1): light canvas, a ground line, a dark
    obstacle sliding left, a dark Dino that rises when the
    actuator presses Space. The frame source advances the fake
    clock one frame interval per frame."""

    def __init__(self, clock, strip=(200, 200, 280, 240)):
        self.clock = clock
        self.strip = strip
        self.obstacle_x = 380
        self.jump_t = None
        self.jumps = []  # (iter, obstacle_x, in_strip)
        self.iter = 0

    def press(self):
        if self.jump_t is None:
            self.jump_t = 0
        self.jumps.append((self.iter, self.obstacle_x,
                           self.strip[0] <= self.obstacle_x
                           <= self.strip[2]))

    def frame(self):
        self.clock.advance(FRAME_MS)
        self.iter += 1
        img = _light_frame()
        img[250:253, :] = 0  # ground line
        # Dino body: rises on a 12-frame parabola after a jump.
        offset = 0
        if self.jump_t is not None:
            t = self.jump_t
            if t <= 12:
                offset = int(60 * (1 - ((t - 6) / 6.0) ** 2))
            else:
                self.jump_t = None
            self.jump_t = t + 1 if t <= 12 else None
        img[220 - offset:250 - offset, 60:80] = 0
        # Obstacle slides left; respawns at the right.
        self.obstacle_x -= 6
        if self.obstacle_x < -20:
            self.obstacle_x = 380
        img[220:250, self.obstacle_x:self.obstacle_x + 20] = 0
        return {"ok": True, "frame": img, "timestamp": self.clock(),
                "backend": "dxcam"}

    def frame_source(self):
        return lambda: self.frame()


class ClickerSim:
    """Synthetic moving target (R-2): a white 20x20 target on a
    grey field, bouncing inside a 60x40 strip."""

    def __init__(self, clock):
        self.clock = clock
        self.tx, self.ty = 105, 110
        self.dx = 2
        self.clicks = []

    def frame(self):
        self.clock.advance(FRAME_MS)
        img = np.full((300, 400, 3), 128, dtype=np.uint8)
        self.tx += self.dx
        if self.tx > 135 or self.tx < 105:
            self.dx = -self.dx
        img[self.ty:self.ty + 20, self.tx:self.tx + 20] = 255
        return {"ok": True, "frame": img, "timestamp": self.clock(),
                "backend": "dxcam"}

    def frame_source(self):
        return lambda: self.frame()


class RecordingActuator(rl.NullActuator):
    def __init__(self, on_press=None):
        super().__init__()
        self.on_press = on_press

    def press(self, key, rung="scancode", vk=None, scan=None):
        if self.on_press is not None:
            self.on_press()
        return super().press(key, rung, vk, scan)

    def click(self, x, y, button="left"):
        return super().click(x, y, button)


def _compiled(raw, memory=None):
    ruleset, errors = rl.compile_rule_set(
        raw, rung_memory=memory, app="chrome")
    assert errors == [], errors
    return ruleset


class TestCompileRuleSet(unittest.TestCase):
    def test_dino_and_clicker_factories_compile(self):
        rs = _compiled(rl.dino_rule_set(
            [0, 0, 400, 300], strip=[200, 200, 280, 240]))
        self.assertEqual(rs["version"], "dino-1")
        tpl = np.full((20, 20, 3), 255, dtype=np.uint8)
        rs = _compiled(rl.clicker_rule_set(
            [0, 0, 400, 300], template=tpl, strip=[100, 100, 160, 140]))
        self.assertEqual(rs["version"], "clicker-1")

    def test_rect_outside_roi_refused(self):
        _rs, errors = rl.compile_rule_set({
            "version": "bad", "roi": [0, 0, 100, 100],
            "rules": [{"id": "r", "trigger": {
                "kind": "probe", "rect": [90, 90, 200, 200],
                "op": "dark_pixels_gt", "value": 1},
                "action": {"kind": "press", "key": "space",
                           "rung": "scancode"}, "cooldown_ms": 20}]})
        self.assertTrue(any("outside the roi" in e for e in errors))

    def test_unverified_rung_refused(self):
        mem = FakeMemory(rungs={})  # nothing verified for chrome
        _rs, errors = rl.compile_rule_set(
            rl.dino_rule_set([0, 0, 400, 300],
                             strip=[200, 200, 280, 240]),
            rung_memory=mem, app="chrome")
        self.assertTrue(any("no verified rung" in e for e in errors))

    def test_wrong_rung_refused(self):
        mem = FakeMemory(rungs={"hotkey": "vk"})
        _rs, errors = rl.compile_rule_set(
            rl.dino_rule_set([0, 0, 400, 300],
                             strip=[200, 200, 280, 240]),
            rung_memory=mem, app="chrome")
        self.assertTrue(any("not the verified rung" in e
                            for e in errors))

    def test_hold_without_exit_refused(self):
        _rs, errors = rl.compile_rule_set({
            "version": "bad", "roi": [0, 0, 400, 300],
            "rules": [{"id": "h", "trigger": {
                "kind": "probe", "rect": [10, 10, 50, 50],
                "op": "dark_pixels_gt", "value": 1},
                "action": {"kind": "hold", "key": "w",
                           "rung": "scancode"},
                "cooldown_ms": 20}]})
        self.assertTrue(any("no exit" in e for e in errors))

    def test_cooldown_below_frame_interval_refused(self):
        _rs, errors = rl.compile_rule_set({
            "version": "bad", "roi": [0, 0, 400, 300],
            "rules": [{"id": "r", "trigger": {
                "kind": "probe", "rect": [10, 10, 50, 50],
                "op": "dark_pixels_gt", "value": 1},
                "action": {"kind": "press", "key": "space",
                           "rung": "scancode"}, "cooldown_ms": 5}]})
        self.assertTrue(any("below the frame interval" in e
                            for e in errors))

    def test_template_without_confined_strip_refused(self):
        tpl = np.full((20, 20, 3), 255, dtype=np.uint8)
        _rs, errors = rl.compile_rule_set({
            "version": "bad", "roi": [0, 0, 400, 300],
            "rules": [{"id": "t", "trigger": {
                "kind": "template", "strip": [0, 0, 400, 300],
                "template": tpl, "op": "score_lt", "value": 500},
                "action": {"kind": "click", "x": "match",
                           "y": "match", "rung": "vk"},
                "cooldown_ms": 20}]})
        self.assertTrue(any("exceeds the 60x40 cap" in e
                            for e in errors))

    def test_typing_action_refused(self):
        _rs, errors = rl.compile_rule_set({
            "version": "bad", "roi": [0, 0, 400, 300],
            "rules": [{"id": "r", "trigger": {
                "kind": "probe", "rect": [10, 10, 50, 50],
                "op": "dark_pixels_gt", "value": 1},
                "action": {"kind": "type", "text": "hello"},
                "cooldown_ms": 20}]})
        self.assertTrue(any("forbidden action kind" in e
                            for e in errors))


class TestPixelPrimitives(unittest.TestCase):
    def test_roi_diff_finds_changed_rect(self):
        a = _light_frame()
        b = _light_frame()
        b[100:120, 50:70] = 0
        frac, rect, _mean = rl.roi_diff(a, b)
        self.assertGreater(frac, 0.0)
        self.assertEqual(rect, (50, 100, 70, 120))

    def test_roi_diff_unchanged_is_zero(self):
        a = _light_frame()
        frac, rect, _mean = rl.roi_diff(a, a.copy())
        self.assertEqual(frac, 0.0)
        self.assertIsNone(rect)

    def test_probe_dark_pixels(self):
        img = _light_frame()
        img[10:20, 10:20] = 0
        self.assertEqual(rl.probe_read(img, [10, 10, 20, 20]), 100.0)

    def test_template_match_confined_to_strip(self):
        img = np.full((300, 400, 3), 128, dtype=np.uint8)
        img[110:130, 120:140] = 255
        tpl = np.full((20, 20, 3), 255, dtype=np.uint8)
        found = rl.template_match_ssd(img, tpl, [100, 100, 160, 140])
        self.assertIsNotNone(found)
        self.assertEqual((found[0], found[1]), (120, 110))
        self.assertLess(found[2], 1.0)

    def test_template_match_misses_outside_strip(self):
        img = np.full((300, 400, 3), 128, dtype=np.uint8)
        img[200:220, 300:320] = 255  # target outside the strip
        tpl = np.full((20, 20, 3), 255, dtype=np.uint8)
        found = rl.template_match_ssd(img, tpl, [100, 100, 160, 140])
        # A match inside the strip is a poor one (background).
        self.assertTrue(found is None or found[2] > 500.0)


class TestReflexEngine(unittest.TestCase):
    def _dino_engine(self, runs=180):
        clock = FakeClock()
        sim = DinoSim(clock)
        actuator = RecordingActuator(on_press=sim.press)
        ruleset = _compiled(rl.dino_rule_set(
            [0, 0, 400, 300], strip=[200, 200, 280, 240],
            dino_rect=[50, 180, 90, 220]))
        engine = rl.ReflexEngine(
            ruleset, frame_source=sim.frame_source(),
            actuator=actuator, clock=clock)
        return engine, sim, actuator, clock

    def test_dino_proof_headless(self):
        """R-1 headless: the loop jumps when the obstacle enters
        the strip, never otherwise; reaction is measured."""
        engine, sim, actuator, _clock = self._dino_engine()
        report = engine.run(max_iterations=180)
        presses = [c for c in actuator.calls if c[0] == "press"]
        self.assertGreater(len(presses), 0,
                           "no jump fired in 180 frames")
        # Every jump had the obstacle in the strip (no false jumps).
        self.assertTrue(all(in_strip for _i, _x, in_strip
                            in sim.jumps),
                        "false jump: %r" % (sim.jumps,))
        # Reaction latency is measured per jump, within budget.
        reactions = [r["reaction_ms"] for r in engine.records
                     if r.get("reaction_ms") is not None]
        self.assertEqual(len(reactions), len(presses))
        self.assertLessEqual(max(reactions), 100.0)
        summary = report["timings"]
        self.assertEqual(summary["iterations"], 180)
        self.assertGreater(summary["actions"], 0)
        self.assertEqual(report["outcome"], "bounded")
        # Async verify: jumps whose effect was seen on a later frame.
        self.assertGreater(summary["verified"], 0)
        self.assertEqual(summary["unverified"], 0)

    def test_clicker_proof_headless(self):
        """R-2 headless: 3 runs of 20 targets, clicks land in
        the target's bounds (checked at click time)."""

        class ClickRecorder(rl.NullActuator):
            def __init__(self, sim):
                super().__init__()
                self.sim = sim
                self.hits = 0
                self.total = 0

            def click(self, x, y, button="left"):
                self.total += 1
                if self.sim.tx <= x <= self.sim.tx + 20 and \
                        self.sim.ty <= y <= self.sim.ty + 20:
                    self.hits += 1
                return True

        tpl = np.full((20, 20, 3), 255, dtype=np.uint8)
        ruleset = _compiled(rl.clicker_rule_set(
            [0, 0, 400, 300], template=tpl, strip=[100, 100, 160, 140]))
        for _run in range(3):
            clock = FakeClock()
            sim = ClickerSim(clock)
            actuator = ClickRecorder(sim)
            engine = rl.ReflexEngine(
                ruleset, frame_source=sim.frame_source(),
                actuator=actuator, clock=clock)
            engine.run(max_iterations=20)
            self.assertGreater(actuator.total, 0)
            # Clicks aim at the matched centre; allow a couple
            # of edge misses from the target moving between the
            # matched frame and the click.
            self.assertGreaterEqual(actuator.hits,
                                    actuator.total - 2)

    def test_step_timings_recorded(self):
        engine, _sim, _act, _clock = self._dino_engine()
        engine.run(max_iterations=30)
        for rec in engine.records:
            for stage in ("capture_ms", "diff_ms", "read_ms",
                          "match_ms", "act_ms", "step_ms"):
                self.assertIn(stage, rec)
                self.assertGreaterEqual(rec[stage], 0.0)
            self.assertEqual(rec["rules_version"], "dino-1")

    def test_stop_within_one_iteration_releases_holds(self):
        clock = FakeClock()
        stopped = {"flag": False}
        ruleset = _compiled({
            "version": "hold-1", "roi": [0, 0, 400, 300],
            "initial_state": "walking",
            "rules": [{"id": "walk", "state": "walking",
                       "trigger": {"kind": "timer", "after_ms": 0},
                       "action": {"kind": "hold", "key": "w",
                                  "rung": "scancode",
                                  "exit": {"after_ms": 5000}},
                       "cooldown_ms": 1000}]})
        frames = [({"ok": True, "frame": _light_frame(),
                    "timestamp": clock(), "backend": "dxcam"})
                  for _ in range(20)]
        it = iter(frames)
        actuator = RecordingActuator()
        engine = rl.ReflexEngine(
            ruleset, frame_source=lambda: next(it),
            actuator=actuator,
            stop_check=lambda: stopped["flag"], clock=clock)
        engine.step()  # hold entered
        self.assertIn(("hold_down", "w", "scancode"),
                      actuator.calls)
        stopped["flag"] = True
        rec = engine.step()  # stop: one iteration, hold released
        self.assertEqual(rec["outcome"], "stopped")
        self.assertEqual(engine.outcome, "stopped")
        self.assertIn(("release", "w", "scancode"), actuator.calls)
        self.assertEqual(engine.report()["holds_open"], [])

    def test_hold_exits_on_after_ms(self):
        clock = FakeClock()
        ruleset = _compiled({
            "version": "hold-1", "roi": [0, 0, 400, 300],
            "initial_state": "walking",
            "rules": [{"id": "walk", "state": "walking",
                       "trigger": {"kind": "timer", "after_ms": 0},
                       "action": {"kind": "hold", "key": "w",
                                  "rung": "scancode",
                                  "exit": {"after_ms": 50}},
                       "cooldown_ms": 1000}]})
        actuator = RecordingActuator()

        def source():
            clock.advance(FRAME_MS)
            return {"ok": True, "frame": _light_frame(),
                    "timestamp": clock(), "backend": "dxcam"}

        engine = rl.ReflexEngine(
            ruleset, frame_source=source, actuator=actuator,
            clock=clock)
        engine.run(max_iterations=10)
        self.assertIn(("hold_down", "w", "scancode"),
                      actuator.calls)
        self.assertIn(("release", "w", "scancode"), actuator.calls)

    def test_unverified_streak_escalates(self):
        """3 unverified actions in a row pause the loop (§4g)."""
        clock = FakeClock()
        ruleset = _compiled({
            "version": "stuck-1", "roi": [0, 0, 400, 300],
            "initial_state": "s",
            "rules": [{"id": "poke", "state": "s",
                       "trigger": {"kind": "timer", "after_ms": 0},
                       "action": {"kind": "press", "key": "space",
                                  "rung": "scancode"},
                       "cooldown_ms": 20,
                       "verify": {"rect": [10, 10, 50, 50],
                                  "op": "changed", "value": 0.02,
                                  "settle_frames": 1}}]})
        escalated = []

        def source():
            clock.advance(FRAME_MS)
            return {"ok": True, "frame": _light_frame(),
                    "timestamp": clock(), "backend": "dxcam"}

        engine = rl.ReflexEngine(
            ruleset, frame_source=source,
            actuator=RecordingActuator(), clock=clock,
            on_escalate=lambda r, e: escalated.append(r))
        engine.run(max_iterations=40)
        self.assertEqual(engine.outcome, "paused")
        self.assertEqual(engine.escalation["reason"], "unverified_x3")
        self.assertEqual(escalated, ["unverified_x3"])

    def test_foreground_change_pauses_and_releases(self):
        clock = FakeClock()
        identity = {"value": ("hwnd-1", "Dino")}
        ruleset = _compiled(rl.dino_rule_set(
            [0, 0, 400, 300], strip=[200, 200, 280, 240]))
        sim = DinoSim(clock)
        engine = rl.ReflexEngine(
            ruleset, frame_source=sim.frame_source(),
            actuator=RecordingActuator(), clock=clock,
            identity_check=lambda: identity["value"])
        for _ in range(5):
            engine.step()
        self.assertEqual(engine.outcome, "running")
        identity["value"] = ("hwnd-2", "Settings")  # user alt-tabbed
        for _ in range(5):
            engine.step()
            if engine.outcome != "running":
                break
        self.assertEqual(engine.outcome, "paused")
        self.assertEqual(engine.escalation["reason"],
                         "foreground_changed")

    def test_capture_misses_escalate(self):
        clock = FakeClock()
        ruleset = _compiled(rl.dino_rule_set(
            [0, 0, 400, 300], strip=[200, 200, 280, 240]))
        engine = rl.ReflexEngine(
            ruleset,
            frame_source=lambda: {"ok": False,
                                  "reason": "camera lost"},
            actuator=RecordingActuator(), clock=clock)
        engine.run(max_iterations=10)
        self.assertEqual(engine.outcome, "paused")
        self.assertEqual(engine.escalation["reason"],
                         "capture_failed")

    def test_hand_down_applies_between_iterations(self):
        clock = FakeClock()
        sim = DinoSim(clock)
        ruleset = _compiled(rl.dino_rule_set(
            [0, 0, 400, 300], strip=[200, 200, 280, 240]))
        engine = rl.ReflexEngine(
            ruleset, frame_source=sim.frame_source(),
            actuator=RecordingActuator(), clock=clock)
        engine.step()
        self.assertEqual(engine.records[-1]["rules_version"],
                         "dino-1")
        new = _compiled(rl.dino_rule_set(
            [0, 0, 400, 300], strip=[200, 200, 280, 240],
            version="dino-2"))
        engine.hand_down(new)
        engine.step()
        self.assertEqual(engine.records[-1]["rules_version"],
                         "dino-2")
        self.assertEqual(engine.version, "dino-2")

    def test_hot_loop_makes_zero_forbidden_calls(self):
        """§9.3: per iteration the loop makes zero funnel calls,
        zero disk writes, zero OCR calls, zero network calls.
        The engine has no such seams: it is driven only through
        the injected frame source + actuator + stop flag. The
        static half is AST-based (prose mentions in docstrings
        do not count — only real imports and calls do)."""
        import ast
        import pathlib
        tree = ast.parse(pathlib.Path(rl.__file__).read_text())
        imports = set()
        calls = set()
        attrs = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(a.name.split(".")[0]
                               for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    imports.add(node.module.split(".")[0])
            elif isinstance(node, ast.Call):
                func = node.func
                if isinstance(func, ast.Name):
                    calls.add(func.id)
                elif isinstance(func, ast.Attribute):
                    attrs.add(func.attr)
                    if isinstance(func.value, ast.Name):
                        attrs.add(func.value.id + "." + func.attr)
        for bad in ("tools", "socket", "requests", "urllib",
                    "subprocess", "audit_chain"):
            self.assertNotIn(bad, imports, bad)
        for bad in ("open", "eval", "exec"):
            self.assertNotIn(bad, calls, bad)
        self.assertNotIn("tools.execute", attrs)
        clock = FakeClock()
        sim = DinoSim(clock)
        actuator = RecordingActuator(on_press=sim.press)
        ruleset = _compiled(rl.dino_rule_set(
            [0, 0, 400, 300], strip=[200, 200, 280, 240],
            dino_rect=[50, 180, 90, 220]))
        engine = rl.ReflexEngine(
            ruleset, frame_source=sim.frame_source(),
            actuator=actuator, clock=clock)
        opens = []

        def counting_open(*args, **kwargs):
            opens.append(args)
            return orig_open(*args, **kwargs)

        orig_open = builtins.open
        builtins.open = counting_open
        try:
            engine.run(max_iterations=60)
        finally:
            builtins.open = orig_open
        self.assertEqual(opens, [])
        # The only calls the run made are actuator calls.
        self.assertTrue(all(c[0] in ("press", "click", "move",
                                     "scroll", "hold_down", "release")
                            for c in actuator.calls))
        self.assertNotIn("tools", sys.modules)


class TestReflexTimings(unittest.TestCase):
    def test_p50_p95(self):
        ring = ReflexTimings(maxlen=10)
        for i in range(10):
            ring.record({"iter": i, "capture_ms": 1.0, "diff_ms": 1.0,
                         "read_ms": 1.0, "match_ms": 1.0,
                         "act_ms": float(i), "step_ms": float(i),
                         "rule_id": None, "verified": None})
        summary = ring.summary()
        self.assertEqual(summary["iterations"], 10)
        self.assertAlmostEqual(summary["stages"]["step_ms"]["p50"],
                               4.5)
        self.assertAlmostEqual(summary["stages"]["step_ms"]["p95"],
                               8.55, places=2)

    def test_update_verification(self):
        ring = ReflexTimings()
        ring.record({"iter": 0, "capture_ms": 1.0, "diff_ms": 1.0,
                     "read_ms": 1.0, "match_ms": 1.0, "act_ms": 1.0,
                     "step_ms": 1.0, "rule_id": "r",
                     "verified": "pending"})
        ring.update_verification(0, "yes")
        self.assertEqual(ring.summary()["verified"], 1)
        self.assertEqual(ring.summary()["pending_verify"], 0)


class FakeCapture:
    """Injected capture loop for session tests."""

    def __init__(self, backend="dxcam"):
        self.backend = backend
        self.started = False
        self.stopped = 0
        self.frames = 0

    def start_capture(self, monitor=1, region=None, target_fps=60):
        if self.started:
            return {"ok": False, "reason":
                    "a capture loop is already running — stop it first"}
        self.started = True
        return {"ok": True, "monitor": monitor, "region": region,
                "target_fps": target_fps, "reason": ""}

    def latest_frame(self):
        self.frames += 1
        return {"ok": True, "frame": _light_frame(),
                "timestamp": 1000.0 + self.frames * 0.0167,
                "backend": self.backend}

    def stop_capture(self):
        self.started = False
        self.stopped += 1
        return {"ok": True, "reason": ""}

    def fns(self):
        return (self.start_capture, self.latest_frame,
                self.stop_capture)


class TestReflexSession(unittest.TestCase):
    def _session(self, capture, memory=None, raw=None):
        raw = raw or rl.dino_rule_set(
            [0, 0, 400, 300], strip=[200, 200, 280, 240])
        return rl.ReflexSession(
            raw, app="chrome", monitor=1, target_fps=60,
            rung_memory=memory or FakeMemory(),
            actuator=RecordingActuator(),
            capture_fns=capture.fns(),
            guard=lambda: None,
            preflight=lambda *a, **k: (None, []))

    def test_session_stops_capture_on_every_exit(self):
        capture = FakeCapture()
        session = self._session(capture)
        report = session.run(max_iterations=10)
        self.assertTrue(report["ok"])
        self.assertEqual(capture.stopped, 1)
        self.assertFalse(capture.started)

    def test_second_start_refused_never_worked_around(self):
        capture = FakeCapture()
        session = self._session(capture)
        started = session.start()
        self.assertTrue(started["ok"])
        second = capture.start_capture(monitor=1, region=(0, 0, 1, 1),
                                       target_fps=60)
        self.assertFalse(second["ok"])
        session.end()
        self.assertEqual(capture.stopped, 1)

    def test_degraded_on_imagegrab(self):
        capture = FakeCapture(backend="imagegrab")
        session = self._session(capture)
        started = session.start()
        self.assertTrue(started["ok"])
        self.assertTrue(started["degraded"])
        self.assertTrue(session.degraded)
        session.end()

    def test_guard_blocks_before_any_capture(self):
        capture = FakeCapture()
        session = rl.ReflexSession(
            rl.dino_rule_set([0, 0, 400, 300],
                             strip=[200, 200, 280, 240]),
            app="chrome", capture_fns=capture.fns(),
            guard=lambda: "capture refused — sensitive window",
            preflight=lambda *a, **k: (None, []))
        started = session.start()
        self.assertFalse(started["ok"])
        self.assertFalse(capture.started)
        self.assertEqual(capture.stopped, 0)

    def test_preflight_refusal_blocks_before_any_capture(self):
        capture = FakeCapture()
        session = rl.ReflexSession(
            rl.dino_rule_set([0, 0, 400, 300],
                             strip=[200, 200, 280, 240]),
            app="chrome", capture_fns=capture.fns(),
            guard=lambda: None,
            preflight=lambda *a, **k: ("anti-cheat title", []))
        started = session.start()
        self.assertFalse(started["ok"])
        self.assertIn("anti-cheat", started["reason"])
        self.assertFalse(capture.started)

    def test_rung_memory_not_touched_during_run(self):
        """I9: RungMemory is read once at session start into RAM;
        no disk write happens during the run."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "input_rungs.json")
            memory = RungMemory(path=path)
            memory.record("chrome", "hotkey", "scancode", True)
            memory.record("chrome", "click", "vk", True)
            saves = []
            orig_save = memory._save
            memory._save = lambda: saves.append(1)
            capture = FakeCapture()
            session = self._session(capture, memory=memory)
            session.run(max_iterations=10)
            # No save during the run; no rung changed, so none at end.
            self.assertEqual(saves, [])

    def test_check_run_allowed_anti_cheat(self):
        refusal, _notes = rl.check_run_allowed(
            "Valorant", anti_cheat=True)
        self.assertIsNotNone(refusal)


if __name__ == "__main__":
    unittest.main()
