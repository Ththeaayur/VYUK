"""Phase 17.5 speed tests (P1-P6): parallel reads, cached layouts,
shortcut-first, re-read enforcement, speculative prefetch, turn
timings.

Linux numbers here are structural proofs (threads differ, cache
hits, shortcuts pressed, stages recorded) plus measured wall
times printed by the tests — the field check replaces them with
Windows p50/p95 on the owner's PC.
"""

import asyncio
import threading
import time
import unittest

from core.brain import turn_machine_state as tms
from core import screen_qa
from core.desktop import perception_adapter as pa
from core.desktop import uia_marks as um
from core.desktop import app_adapters as adapters
from core import click_anywhere_tool as ca
from core.voice import local_client_plangoal as plangoal
from core.voice import local_client_builtin as builtin
from core import phase17_tools as p17
from core.funnel.tools_registry import tools  # noqa: F401 — registers the shipped adapters


class _FakeClock:
    """A monotonic clock the test drives by hand (seconds)."""

    def __init__(self, start=1000.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class TurnTimingsTests(unittest.TestCase):
    def setUp(self):
        tms.reset_turn_tracking()

    def tearDown(self):
        tms.reset_turn_tracking()

    def test_record_stage_offsets_and_durations(self):
        clock = _FakeClock()
        timings = tms.TurnTimings(now_fn=clock)
        timings.record_stage("planner")
        clock.advance(0.250)
        timings.record_stage("dispatch")
        clock.advance(0.050)
        timings.record_stage("tts")
        clock.advance(0.100)
        timings.finish()
        summary = timings.summary()
        self.assertEqual(summary["turn_ms"], 400.0)
        stages = {s["stage"]: s for s in summary["stages"]}
        self.assertEqual(stages["planner"]["offset_ms"], 0.0)
        self.assertEqual(stages["planner"]["duration_ms"], 250.0)
        self.assertEqual(stages["dispatch"]["offset_ms"], 250.0)
        self.assertEqual(stages["dispatch"]["duration_ms"], 50.0)
        self.assertEqual(stages["tts"]["offset_ms"], 300.0)
        self.assertEqual(stages["tts"]["duration_ms"], 100.0)

    def test_begin_end_turn_ids_and_last_record(self):
        first = tms.begin_turn()
        self.assertEqual(tms.current_turn_id(), first)
        tms.record_turn_stage("planner")
        closed = tms.end_turn()
        self.assertEqual(closed, first)
        self.assertIsNone(tms.current_turn_id())
        last = tms.last_turn_timings()
        self.assertIsNotNone(last)
        summary = tms.summarize_turn_timings()
        self.assertEqual(summary["turn_id"], first)
        self.assertEqual(
            [s["stage"] for s in summary["stages"]], ["planner"])
        second = tms.begin_turn()
        self.assertEqual(second, first + 1)

    def test_record_outside_turn_is_none_and_summary_empty(self):
        self.assertIsNone(tms.record_turn_stage("planner"))
        self.assertEqual(tms.summarize_turn_timings(), {})

    def test_new_turn_timings_standalone(self):
        timings = tms.new_turn_timings()
        timings.record_stage("dispatch")
        self.assertIs(tms.current_turn_timings(), timings)
        self.assertEqual(
            [s["stage"] for s in tms.summarize_turn_timings()["stages"]],
            ["dispatch"])


class ReReadViolationTests(unittest.TestCase):
    def setUp(self):
        tms.reset_turn_tracking()

    def tearDown(self):
        tms.reset_turn_tracking()

    def test_same_frame_twice_in_one_turn_is_a_violation(self):
        tms.begin_turn()
        self.assertFalse(tms.note_screen_read("abcd1234"))
        self.assertTrue(
            tms.note_screen_read("abcd1234", purpose="observe"))
        self.assertEqual(tms.re_read_violation_count(), 1)
        violation = tms.re_read_violations()[0]
        self.assertEqual(violation["turn_id"], tms.current_turn_id())
        self.assertEqual(violation["purpose"], "observe")
        # A different frame in the same turn is fine.
        self.assertFalse(tms.note_screen_read("wxyz9876"))
        self.assertEqual(tms.re_read_violation_count(), 1)

    def test_outside_a_turn_nothing_is_recorded(self):
        self.assertFalse(tms.note_screen_read("abcd1234"))
        self.assertEqual(tms.re_read_violation_count(), 0)

    def test_collect_screen_evidence_flags_the_second_read(self):
        evidence_kwargs = {
            "capture": lambda: b"fake-jpeg-bytes",
            "window": lambda: "Notepad",
            "controls": lambda: ["Save (Button)"],
            "ocr": lambda data: ("", ""),
        }
        tms.begin_turn()
        first = screen_qa.collect_screen_evidence(**evidence_kwargs)
        self.assertFalse(first["re_read_violation"])
        self.assertEqual(first["turn_id"], tms.current_turn_id())
        second = screen_qa.collect_screen_evidence(**evidence_kwargs)
        self.assertTrue(second["re_read_violation"])
        self.assertEqual(tms.re_read_violation_count(), 1)
        # A different frame is not a violation.
        third = screen_qa.collect_screen_evidence(
            capture=lambda: b"other-jpeg-bytes",
            window=lambda: "Notepad",
            controls=lambda: ["Save (Button)"],
            ocr=lambda data: ("", ""))
        self.assertFalse(third["re_read_violation"])
        tms.end_turn()
        # Outside a turn the same bytes are not a violation.
        fourth = screen_qa.collect_screen_evidence(**evidence_kwargs)
        self.assertFalse(fourth["re_read_violation"])
        self.assertEqual(tms.re_read_violation_count(), 1)


class ParallelReadsTests(unittest.TestCase):
    def test_window_and_controls_run_on_different_threads(self):
        tids = {}
        started = time.monotonic()

        def _window():
            tids["window"] = threading.get_ident()
            time.sleep(0.05)
            return "Notepad"

        def _controls():
            tids["controls"] = threading.get_ident()
            time.sleep(0.05)
            return ["Save (Button)"]

        evidence = screen_qa.collect_screen_evidence(
            capture=lambda: b"fake-jpeg-bytes",
            window=_window, controls=_controls,
            ocr=lambda data: ("", ""))
        wall_ms = (time.monotonic() - started) * 1000.0
        self.assertEqual(evidence["window"], "Notepad")
        self.assertEqual(evidence["controls"], ["Save (Button)"])
        self.assertNotEqual(tids["window"], tids["controls"])
        # Parallel: the two 50 ms reads overlap (serial would be
        # >= 100 ms of provider time). The bound is generous so a
        # loaded box still passes; the thread ids are the proof.
        print("P1 screen_qa window+controls wall: %.1f ms" % wall_ms)
        self.assertLess(wall_ms, 500.0)
        self.assertIn("window_ms", evidence["timings"])
        self.assertIn("controls_ms", evidence["timings"])

    def test_provider_result_never_raises(self):
        value, _ms = screen_qa._provider_result(
            lambda: 1 / 0, "fallback")
        self.assertEqual(value, "fallback")

    def test_observe_sections_run_concurrently(self):
        tids = {}
        received = {}

        class _Backend:
            def foreground_identity(self):
                return {"hwnd": 1, "pid": 2, "title": "Notepad",
                        "proc": "notepad.exe"}

            def bounds(self):
                return (0, 0, 800, 600)

            def capture_block_reason(self):
                return None

            def capture(self):
                return b"fake-image"

            def ocr_words(self, capture):
                tids["ocr"] = threading.get_ident()
                time.sleep(0.03)
                return [{"text": "save"}], ""

            def marks(self, capture, fg, ocr_words):
                tids["marks"] = threading.get_ident()
                # Marks run AFTER ocr words: they receive them.
                received["ocr_words"] = list(ocr_words)
                return [{"id": 1, "name": "Save"}], ""

            def controls(self, capture, fg):
                tids["controls"] = threading.get_ident()
                time.sleep(0.03)
                return [{"name": "Save"}], ""

            def pixels(self, capture):
                tids["pixels"] = threading.get_ident()
                time.sleep(0.03)
                return {"centre": (1, 2, 3)}, ""

        started = time.monotonic()
        snap = pa.observe(backend=_Backend())
        wall_ms = (time.monotonic() - started) * 1000.0
        self.assertEqual(snap["capture_status"], "ok")
        self.assertEqual(snap["ocr_words"], [{"text": "save"}])
        self.assertEqual(received["ocr_words"], [{"text": "save"}])
        self.assertEqual(snap["controls"], [{"name": "Save"}])
        self.assertEqual(snap["pixels"], {"centre": (1, 2, 3)})
        self.assertEqual([m["name"] for m in snap["marks"]], ["Save"])
        for key in ("ocr_ms", "marks_ms", "controls_ms", "pixels_ms",
                    "total_ms"):
            self.assertIn(key, snap["timings"])
        # The three independent sections ran on more than one
        # thread (serial would be one thread for all three).
        distinct = {tids["ocr"], tids["controls"], tids["pixels"]}
        self.assertGreaterEqual(len(distinct), 2)
        print("P1 observe wall: %.1f ms" % wall_ms)


class LayoutCacheTests(unittest.TestCase):
    def setUp(self):
        # vision_capture needs PIL, which the Qt venv lacks
        # (B-17-2) — stub just its foreground rect in sys.modules
        # so the cache key can be built. layout_cache_key imports
        # it lazily, so the stub is what it sees.
        import sys
        import types

        self._vc_mod_name = "core.desktop.vision_capture"
        self._vc_orig = sys.modules.get(self._vc_mod_name)
        fake_vc = types.ModuleType(self._vc_mod_name)
        fake_vc.foreground_window_rect = lambda: (0, 0, 800, 600)
        sys.modules[self._vc_mod_name] = fake_vc
        self._vc = fake_vc
        self._orig_hwnd = um.foreground_hwnd
        self._orig_title = um.foreground_title
        self._orig_enum = um.enumerate_marks
        self._orig_block = um._marks_capture_block
        um.foreground_hwnd = lambda: 1234
        um.foreground_title = lambda: "Notepad"
        self.walks = []

        def _fake_enum(window_title=""):
            self.walks.append(window_title)
            return ([{"id": 1, "name": "Save",
                      "control_type": "Button",
                      "rect": (0, 0, 100, 20), "source": "uia"}], "")

        um.enumerate_marks = _fake_enum
        um.clear_layout_cache()

    def tearDown(self):
        import sys

        um.foreground_hwnd = self._orig_hwnd
        um.foreground_title = self._orig_title
        um.enumerate_marks = self._orig_enum
        um._marks_capture_block = self._orig_block
        if self._vc_orig is None:
            sys.modules.pop(self._vc_mod_name, None)
        else:
            sys.modules[self._vc_mod_name] = self._vc_orig
        um.clear_layout_cache()

    def test_key_is_hwnd_title_bounds(self):
        self.assertEqual(um.layout_cache_key(""),
                         (1234, "Notepad", (0, 0, 800, 600)))

    def test_second_snapshot_is_cached_and_costs_no_walk(self):
        first = um.control_list_snapshot("")
        self.assertFalse(first["cached"])
        self.assertEqual(len(self.walks), 1)
        started = time.monotonic()
        second = um.control_list_snapshot("")
        cached_ms = (time.monotonic() - started) * 1000.0
        self.assertTrue(second["cached"])
        self.assertEqual(len(self.walks), 1)
        self.assertEqual(second["controls"], first["controls"])
        print("P2 cached snapshot: %.3f ms" % cached_ms)

    def test_ttl_expiry_rewalks(self):
        um.control_list_snapshot("", ttl_s=0)
        self.assertEqual(len(self.walks), 1)
        # ttl 0: the entry is already expired on the next consult.
        um.control_list_snapshot("", ttl_s=0)
        self.assertEqual(len(self.walks), 2)

    def test_bounds_change_misses(self):
        um.control_list_snapshot("")
        self.assertEqual(len(self.walks), 1)
        self._vc.foreground_window_rect = lambda: (0, 0, 1024, 768)
        um.control_list_snapshot("")
        self.assertEqual(len(self.walks), 2)

    def test_named_background_window_bypasses_the_cache(self):
        # A title that does not match the foreground is a
        # background window: no key, no cache, fresh walk.
        self.assertIsNone(um.layout_cache_key("Some Other App"))
        um.control_list_snapshot("Some Other App")
        um.control_list_snapshot("Some Other App")
        self.assertEqual(len(self.walks), 2)

    def test_invalidate_drops_one_entry(self):
        um.control_list_snapshot("")
        self.assertEqual(len(self.walks), 1)
        key = um.layout_cache_key("")
        um.invalidate_layout_cache(key)
        um.control_list_snapshot("")
        self.assertEqual(len(self.walks), 2)

    def test_cache_is_capped(self):
        for i in range(12):
            um.foreground_hwnd = lambda i=i: 1000 + i
            um.control_list_snapshot("")
        self.assertLessEqual(len(um._layout_cache),
                             um._LAYOUT_CACHE_MAX)


class PrefetchTests(unittest.TestCase):
    def setUp(self):
        # Same vision_capture stub as LayoutCacheTests (B-17-2).
        import sys
        import types

        self._vc_mod_name = "core.desktop.vision_capture"
        self._vc_orig = sys.modules.get(self._vc_mod_name)
        fake_vc = types.ModuleType(self._vc_mod_name)
        fake_vc.foreground_window_rect = lambda: (0, 0, 800, 600)
        sys.modules[self._vc_mod_name] = fake_vc
        self._vc = fake_vc
        self._orig_hwnd = um.foreground_hwnd
        self._orig_title = um.foreground_title
        self._orig_enum = um.enumerate_marks
        self._orig_block = um._marks_capture_block
        um.foreground_hwnd = lambda: 1234
        um.foreground_title = lambda: "Notepad"
        self.walks = []

        def _fake_enum(window_title=""):
            self.walks.append(window_title)
            return ([{"id": 1, "name": "Save",
                      "control_type": "Button",
                      "rect": (0, 0, 100, 20), "source": "uia"}], "")

        um.enumerate_marks = _fake_enum
        um.clear_layout_cache()

    def tearDown(self):
        import sys

        um.foreground_hwnd = self._orig_hwnd
        um.foreground_title = self._orig_title
        um.enumerate_marks = self._orig_enum
        um._marks_capture_block = self._orig_block
        if self._vc_orig is None:
            sys.modules.pop(self._vc_mod_name, None)
        else:
            sys.modules[self._vc_mod_name] = self._vc_orig
        um.clear_layout_cache()

    def _wait_status(self, want, timeout_s=2.0):
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            status = um.prefetch_layout_status("")
            if status["status"] == want:
                return status
            time.sleep(0.01)
        return um.prefetch_layout_status("")

    def test_prefetch_warms_the_cache(self):
        result = um.prefetch_layout("")
        self.assertTrue(result["ok"])
        self.assertTrue(result["warming"])
        status = self._wait_status("done")
        self.assertEqual(status["status"], "done")
        snap = um.control_list_snapshot("")
        self.assertTrue(snap["cached"])
        self.assertEqual(len(self.walks), 1)

    def test_prefetch_when_cached_does_not_walk(self):
        um.control_list_snapshot("")
        self.assertEqual(len(self.walks), 1)
        result = um.prefetch_layout("")
        self.assertTrue(result["ok"])
        self.assertFalse(result["warming"])
        self.assertEqual(result["reason"], "layout already cached")
        self.assertEqual(len(self.walks), 1)

    def test_prefetch_refuses_a_denylisted_foreground(self):
        um._marks_capture_block = lambda: "denylisted app"
        result = um.prefetch_layout("")
        self.assertFalse(result["ok"])
        self.assertFalse(result["warming"])
        self.assertIn("denylisted", result["reason"])
        self.assertEqual(len(self.walks), 0)

    def test_wrong_prediction_drop_rewalks(self):
        um.prefetch_layout("")
        self._wait_status("done")
        self.assertEqual(len(self.walks), 1)
        um.invalidate_layout_cache(um.layout_cache_key(""))
        um.control_list_snapshot("")
        self.assertEqual(len(self.walks), 2)

class ShortcutTests(unittest.TestCase):
    CHROME_FG = {"hwnd": 99, "pid": 7, "title": "New Tab - Google Chrome",
                 "proc": "chrome.exe",
                 "window_class": "Chrome_WidgetWin_1"}

    def setUp(self):
        record = adapters._REGISTRY.get("chrome")
        self.assertIsNotNone(record, "chrome adapter is registered")
        # Fail loudly if the fixture drifts: the tests below need
        # these exact facts about the shipped Chrome adapter.
        self.assertIn("new tab", record["vocabulary"])
        self.assertEqual(record["shortcuts"].get("menu:New tab"),
                         ["ctrl+t"])
        self.assertNotIn("menu:Settings",
                         record.get("shortcuts") or {})
        self.assertIn("action:close tab",
                      record.get("confirm_actions") or [])
        self.assertEqual(record["shortcuts"].get("action:close tab"),
                         ["ctrl+w"])
        self._quirks_before = dict(record.get("quirks") or {})

    def tearDown(self):
        record = adapters._REGISTRY.get("chrome")
        if record is not None:
            record["quirks"] = dict(self._quirks_before)

    def _marks_changing(self):
        calls = {"n": 0}

        def _marks():
            calls["n"] += 1
            if calls["n"] == 1:
                return [{"name": "A", "rect": (0, 0, 10, 10)}]
            return [{"name": "B", "rect": (0, 0, 10, 10)}]

        return _marks

    def _marks_same(self):
        marks = [{"name": "A", "rect": (0, 0, 10, 10)}]
        return lambda: [dict(m) for m in marks]

    def test_shortcut_pressed_and_verified(self):
        pressed = []

        def _press(combo):
            pressed.append(combo)
            return "Pressed hotkey %s" % combo

        result = ca.try_adapter_shortcut(
            {"foreground_identity": self.CHROME_FG}, "New tab",
            press_fn=_press, marks_fn=self._marks_changing(),
            title_fn=lambda: "New Tab - Google Chrome")
        self.assertIsNotNone(result)
        self.assertEqual(result["status"], "shortcut-ok")
        self.assertEqual(result["combos"], ["ctrl+t"])
        self.assertEqual(pressed, ["ctrl+t"])
        self.assertTrue(result["verified"])

    def test_shortcut_pressed_but_effect_not_observed(self):
        result = ca.try_adapter_shortcut(
            {"foreground_identity": self.CHROME_FG}, "New tab",
            press_fn=lambda combo: "Pressed hotkey %s" % combo,
            marks_fn=self._marks_same(),
            title_fn=lambda: "New Tab - Google Chrome")
        self.assertEqual(result["status"], "shortcut-ok")
        self.assertFalse(result["verified"])
        self.assertIn("looks unchanged", result["verification"])

    def test_failed_press_records_a_quirk(self):
        def _press(combo):
            raise RuntimeError("SendInput failed")

        result = ca.try_adapter_shortcut(
            {"foreground_identity": self.CHROME_FG}, "New tab",
            press_fn=_press, marks_fn=self._marks_same(),
            title_fn=lambda: "New Tab - Google Chrome")
        self.assertEqual(result["status"], "shortcut-failed")
        self.assertIn("SendInput failed", result["reason"])
        record = adapters._REGISTRY["chrome"]
        slug = result["quirk"]
        self.assertIsNotNone(slug)
        self.assertIn(slug, record.get("quirks") or {})
        self.assertFalse(record["quirks"][slug]["working"])

    def test_no_shortcut_returns_none(self):
        # "open settings" has no Chrome hotkey.
        result = ca.try_adapter_shortcut(
            {"foreground_identity": self.CHROME_FG}, "open settings",
            press_fn=lambda combo: "Pressed hotkey %s" % combo,
            marks_fn=self._marks_same(),
            title_fn=lambda: "x")
        self.assertIsNone(result)

    def test_unknown_app_returns_none(self):
        result = ca.try_adapter_shortcut(
            {"hwnd": 1, "pid": 2, "title": "Mystery",
             "proc": "mystery.exe"}, "New tab",
            press_fn=lambda combo: "Pressed hotkey %s" % combo,
            marks_fn=self._marks_same(),
            title_fn=lambda: "x")
        self.assertIsNone(result)

    def test_confirm_gated_action_never_shortcuts(self):
        # "close tab" has a shortcut (ctrl+w) AND is confirm-gated:
        # the shortcut must never bypass the confirmation.
        pressed = []
        result = ca.try_adapter_shortcut(
            {"foreground_identity": self.CHROME_FG}, "close tab",
            press_fn=lambda combo: pressed.append(combo) or "Pressed",
            marks_fn=self._marks_same(),
            title_fn=lambda: "x")
        self.assertIsNone(result)
        self.assertEqual(pressed, [])

    def test_note_adapter_quirk_api(self):
        record = adapters._REGISTRY["chrome"]
        out = adapters.note_adapter_quirk(
            "chrome", "shortcut-test-quirk",
            "test quirk for the speed suite")
        self.assertTrue(out["ok"])
        self.assertFalse(out["persisted"])  # shipped: session-only
        self.assertIn("shortcut-test-quirk", record["quirks"])
        bad = adapters.note_adapter_quirk("chrome", "", "detail")
        self.assertFalse(bad["ok"])
        unknown = adapters.note_adapter_quirk(
            "no-such-app", "q", "detail")
        self.assertFalse(unknown["ok"])

    def test_pick_desktop_tries_shortcut_first(self):
        snap = {
            "foreground_identity": dict(self.CHROME_FG),
            "controls": [],
            "marks": [],
            "ocr_words": [],
        }
        picked = ca.pick_desktop(
            snap, "New tab",
            press_fn=lambda combo: "Pressed hotkey %s" % combo,
            marks_fn=self._marks_changing(),
            title_fn=lambda: "New Tab - Google Chrome")
        self.assertEqual(picked["status"], "pick")
        self.assertEqual(picked["rung"], "shortcut")
        self.assertEqual(picked["shortcut"], ["ctrl+t"])
        self.assertTrue(picked["verified"])

    def test_pick_desktop_falls_back_to_ladder_once(self):
        snap = {
            "foreground_identity": dict(self.CHROME_FG),
            "controls": [{"name": "New tab", "type": "MenuItem",
                          "rect": [0, 0, 100, 20]}],
            "marks": [],
            "ocr_words": [],
        }

        def _press(combo):
            raise RuntimeError("SendInput failed")

        picked = ca.pick_desktop(
            snap, "New tab", press_fn=_press,
            marks_fn=self._marks_same(),
            title_fn=lambda: "New Tab - Google Chrome")
        self.assertEqual(picked["status"], "pick")
        self.assertEqual(picked["rung"], "uia_name")
        # The failed shortcut left its quirk on the adapter.
        record = adapters._REGISTRY["chrome"]
        self.assertTrue(any(
            name.startswith("shortcut-menu-new-tab-failed")
            for name in (record.get("quirks") or {})))

    def test_click_anywhere_named_click_presses_shortcut(self):
        from core.desktop import control as _control
        from core.desktop import control_gesture as _gesture
        from core.desktop import control_input as _input

        orig_ident_fn = _gesture._foreground_identity_fn
        orig_press = _input.press_hotkey
        orig_route = ca._route_available
        pressed = []
        try:
            _gesture._foreground_identity_fn = (
                lambda: dict(self.CHROME_FG))
            _input.press_hotkey = lambda keys, mode="vk": (
                pressed.append(keys) or "Pressed hotkey %s" % keys)
            ca._route_available = lambda route: (True, "")
            result = ca.click_anywhere(
                "click", name="New tab", route="desktop")
        finally:
            _gesture._foreground_identity_fn = orig_ident_fn
            _input.press_hotkey = orig_press
            ca._route_available = orig_route
        self.assertTrue(result.get("ok"))
        self.assertEqual(result.get("rung"), "shortcut")
        self.assertEqual(pressed, ["ctrl+t"])
        # The press went out on Linux with no readable screen, so
        # the effect is honestly unobserved, not claimed.
        self.assertFalse(result.get("verified"))


class PrefetchWireTests(unittest.TestCase):
    def test_prefetch_helper_calls_the_injected_fn(self):
        calls = []
        orig = plangoal._PREFETCH_LAYOUT_FN
        try:
            plangoal._PREFETCH_LAYOUT_FN = lambda: calls.append(1)
            plangoal._prefetch_layout_for_pick()
        finally:
            plangoal._PREFETCH_LAYOUT_FN = orig
        self.assertEqual(calls, [1])

    def test_prefetch_helper_swallows_a_raising_fn(self):
        orig = plangoal._PREFETCH_LAYOUT_FN
        try:
            def _boom():
                raise RuntimeError("warm failed")

            plangoal._PREFETCH_LAYOUT_FN = _boom
            plangoal._prefetch_layout_for_pick()  # must not raise
        finally:
            plangoal._PREFETCH_LAYOUT_FN = orig

    def test_pick_action_prefetches_during_model_generation(self):
        """Drive the real _pick_action through the mixin's run_goal
        with a fake model that answers done at once: the prefetch
        must run while the model generates, before any tool runs."""
        calls = []
        orig = plangoal._PREFETCH_LAYOUT_FN

        class _Session(plangoal.LocalLiveSessionPlanGoalMixin):
            def __init__(self):
                self.on_transcript = None
                self._backend = "builtin"

            async def _lite_plan_gate(self, emit):
                return None

            def _llama_chat(self, messages):
                return '{"done": "finished"}'

        try:
            plangoal._PREFETCH_LAYOUT_FN = lambda: calls.append(1)
            session = _Session()
            result = asyncio.run(session.run_goal("test goal"))
        finally:
            plangoal._PREFETCH_LAYOUT_FN = orig
        self.assertEqual(calls, [1])
        self.assertIn("finished", str(result))


class BuiltinTurnTimingTests(unittest.TestCase):
    def setUp(self):
        tms.reset_turn_tracking()

    def tearDown(self):
        tms.reset_turn_tracking()

    def test_turn_timed_decorator_opens_and_closes(self):
        seen = {}

        class _Dummy:
            @builtin._turn_timed
            async def turn(self):
                seen["inside"] = tms.current_turn_id()
                tms.record_turn_stage("planner")
                return "ok"

        result = asyncio.run(_Dummy().turn())
        self.assertEqual(result, "ok")
        self.assertIsNotNone(seen["inside"])
        self.assertIsNone(tms.current_turn_id())
        summary = tms.summarize_turn_timings()
        self.assertEqual(summary["turn_id"], seen["inside"])
        self.assertEqual(
            [s["stage"] for s in summary["stages"]], ["planner"])

    def test_note_stage_marks_both_timers(self):
        tms.begin_turn()
        builtin._note_stage(object(), "dispatch")
        summary = tms.summarize_turn_timings()
        self.assertEqual(
            [s["stage"] for s in summary["stages"]], ["dispatch"])
        tms.end_turn()

    def test_brain_turn_is_wrapped(self):
        fn = builtin.LocalLiveSessionBuiltinMixin._brain_turn_builtin
        self.assertTrue(hasattr(fn, "__wrapped__"))


class TurnTimingsToolTests(unittest.TestCase):
    def setUp(self):
        tms.reset_turn_tracking()

    def tearDown(self):
        tms.reset_turn_tracking()

    def test_tool_reports_no_turn_yet(self):
        text = p17.turn_timings_handler()
        self.assertIn("No voice turn has been timed yet", text)

    def test_tool_reports_last_turn_stages(self):
        tms.begin_turn()
        tms.record_turn_stage("planner")
        tms.record_turn_stage("dispatch")
        tms.record_turn_stage("tts")
        tms.end_turn()
        text = p17.turn_timings_handler()
        self.assertIn("Last voice turn", text)
        self.assertIn("planner", text)
        self.assertIn("dispatch", text)
        self.assertIn("tts", text)
        self.assertIn("ms in total", text)
        self.assertIn("Re-read violations: none.", text)

    def test_tool_reports_violations(self):
        tms.begin_turn()
        tms.note_screen_read("same-frame")
        tms.note_screen_read("same-frame")
        tms.end_turn()
        text = p17.turn_timings_handler()
        self.assertIn("Re-read violations: 1", text)


if __name__ == "__main__":
    unittest.main()
