"""Phase 10, Item 10g — speed/efficiency fixes: headless pins.

Covers F1 (deferred audit fsync + turn-end durability), the
turn-timing instrumentation (TurnStageTimer), F2 (BILINEAR
vision resize), F3 (lazy pack handlers), F4 (one grab per
click — pinning test), F5 (region-first adapter capture), F6
(downscaled frame diff), F8 (Whisper warm-up helper) and F9
(the 120-calls-per-minute safety budget, behaviour pinned,
unchanged).

F7 is an audit with no code change (see the item report) and
F10 is test-only (the serve_forever poll interval in
test_click_anywhere.py) — neither has a test here.
"""

import io
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

from core import audit_chain
from core import eyes
from core.capture import resize_for_model
from core.click_anywhere_tool import (
    capture_grounding_shot,
    vision_ground_pick,
)
from core.desktop.perception_adapter import _DefaultBackend
from core.voice.live_latency import (
    TurnStageTimer,
    finish_turn_timer,
    format_turn_summary,
)

ROOT = Path(__file__).resolve().parent.parent


# ---------------------------------------------------------------------------
# F1 — audit fsync off the hot path
# ---------------------------------------------------------------------------


class TestF1AuditDeferredFsync(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        audit_chain.configure(data_dir=self._tmp.name)

    def tearDown(self):
        audit_chain.reset_configuration()
        self._tmp.cleanup()

    def test_append_writes_and_verifies(self):
        ids = [audit_chain.append("test", {"n": i}) for i in range(3)]
        self.assertTrue(all(ids))
        # Reads see records immediately — no fsync needed for that.
        lines = audit_chain.store_path().read_text(
            encoding="utf-8").strip().splitlines()
        self.assertEqual(len(lines), 3)
        self.assertTrue(audit_chain.verify_chain())

    def test_append_does_not_fsync_but_flush_does(self):
        with mock.patch("os.fsync") as fsync_mock:
            audit_chain.append("test", {"n": 1})
            self.assertEqual(fsync_mock.call_count, 0,
                             "append must not fsync (10g F1)")
            audit_chain.flush()
            self.assertEqual(fsync_mock.call_count, 1)
            audit_chain.flush()
            self.assertEqual(fsync_mock.call_count, 1,
                             "second flush with nothing pending "
                             "must not fsync again")

    def test_flush_return_values(self):
        audit_chain.append("test", {"n": 1})
        self.assertTrue(audit_chain.flush(),
                        "flush with pending appends fsyncs")
        self.assertFalse(audit_chain.flush(),
                         "flush with nothing pending does nothing")
        self.assertTrue(audit_chain.flush(force=True),
                        "force flush fsyncs even when clean")

    def test_background_thread_flushes(self):
        audit_chain.append("test", {"n": 1})
        thread = audit_chain._fsync_thread
        self.assertIsNotNone(thread)
        self.assertTrue(thread.is_alive())
        self.assertTrue(thread.daemon)
        self.assertEqual(thread.name, "vyuk-audit-fsync")
        # The loop wakes on its own 5 s grid, so an append lands
        # at most _FSYNC_INTERVAL_S after it was written — poll
        # with margin for a grid cycle already in progress.
        deadline = time.monotonic() + 7.0
        while (audit_chain._pending_fsync
               and time.monotonic() < deadline):
            time.sleep(0.05)
        self.assertFalse(audit_chain._pending_fsync,
                         "background thread did not flush")
        self.assertTrue(audit_chain.verify_chain())

    def test_rotation_keeps_chain_valid(self):
        audit_chain.configure(max_bytes=512)
        for i in range(6):
            audit_chain.append("test", {"n": i, "pad": "x" * 200})
        self.assertTrue(audit_chain.verify_chain())
        archived = list(audit_chain.archive_dir().glob("*"))
        self.assertTrue(archived,
                        "expected at least one archived segment")

    def test_configure_flushes_old_store(self):
        audit_chain.append("test", {"n": 1})
        self.assertTrue(audit_chain._pending_fsync)
        audit_chain.configure(data_dir=self._tmp.name)
        self.assertFalse(audit_chain._pending_fsync,
                         "redirect must not strand pending fsync")


# ---------------------------------------------------------------------------
# Turn-timing instrumentation
# ---------------------------------------------------------------------------


class TestTurnStageTimer(unittest.TestCase):
    def _timer(self):
        now = [1000.0]
        timer = TurnStageTimer(clock=lambda: now[0])
        return timer, now

    def test_marks_are_ms_since_start_first_wins(self):
        timer, now = self._timer()
        timer.mark("a")
        now[0] += 0.05
        timer.mark("b")
        now[0] += 0.05
        timer.mark("a")  # second stamp of the same name is ignored
        summary = timer.summary()
        self.assertAlmostEqual(summary["marks"]["a"], 0.0)
        self.assertAlmostEqual(summary["marks"]["b"], 50.0)

    def test_reply_ready_sets_total_and_completed(self):
        timer, now = self._timer()
        timer.add("stt_ms", 120.0)
        now[0] += 1.5
        timer.mark("reply_ready")
        now[0] += 10.0  # TTS playback time must NOT count
        summary = timer.finish()
        self.assertAlmostEqual(summary["total_ms"], 1500.0)
        self.assertAlmostEqual(summary["reply_ready_ms"], 1500.0)
        self.assertTrue(summary["completed"])
        self.assertAlmostEqual(summary["durations"]["stt_ms"], 120.0)

    def test_total_without_reply_ready_runs_to_finish(self):
        timer, now = self._timer()
        now[0] += 0.25
        summary = timer.finish()
        self.assertAlmostEqual(summary["total_ms"], 250.0)
        self.assertIsNone(summary["reply_ready_ms"])
        self.assertFalse(summary["completed"])

    def test_finish_is_idempotent_and_freezes(self):
        timer, now = self._timer()
        timer.add("chat_ms", 10.0)
        first = timer.finish()
        now[0] += 5.0
        timer.add("chat_ms", 99.0)  # ignored after finish
        timer.mark("reply_ready")  # ignored after finish
        second = timer.finish()
        self.assertEqual(first, second)
        self.assertTrue(timer.finished)
        self.assertAlmostEqual(second["durations"]["chat_ms"], 10.0)

    def test_add_accumulates_and_count_counts(self):
        timer, _now = self._timer()
        timer.add("tools_ms", 10.0)
        timer.add("tools_ms", 5.0)
        timer.count("tool_calls")
        timer.count("tool_calls", 2)
        timer.count("chat_rounds")
        summary = timer.summary()
        self.assertAlmostEqual(summary["durations"]["tools_ms"], 15.0)
        self.assertEqual(summary["counts"]["tool_calls"], 3)
        self.assertEqual(summary["counts"]["chat_rounds"], 1)

    def test_format_turn_summary(self):
        timer, now = self._timer()
        timer.add("stt_ms", 100.0)
        timer.add("tools_ms", 40.0)
        timer.count("tool_calls", 2)
        now[0] += 0.5
        timer.mark("reply_ready")
        line = format_turn_summary(timer.finish(), "cloud-text")
        self.assertIn("cloud-text total 500 ms", line)
        self.assertIn("stt 100 ms", line)
        self.assertIn("tools 40 ms", line)
        self.assertIn("tool_calls 2", line)
        self.assertIn("reply_ready 500 ms", line)
        self.assertNotIn("did not reach reply_ready", line)

    def test_format_marks_incomplete_turn(self):
        timer, _now = self._timer()
        line = format_turn_summary(timer.finish(), "local")
        self.assertIn("(turn did not reach reply_ready)", line)
        self.assertIn("reply_ready n/a", line)

    def test_finish_turn_timer_stashes_clears_and_flushes(self):
        timer, now = self._timer()
        session = mock.Mock()
        session._turn_timer = timer
        now[0] += 0.2
        timer.mark("reply_ready")
        with mock.patch.object(audit_chain, "flush") as flush_mock:
            summary = finish_turn_timer(session, timer, "lite")
        self.assertIsNotNone(summary)
        self.assertAlmostEqual(summary["total_ms"], 200.0)
        self.assertEqual(session._last_turn_timings, summary)
        self.assertIsNone(session._turn_timer)
        flush_mock.assert_called_once_with(force=True)

    def test_finish_turn_timer_leaves_a_foreign_timer_alone(self):
        timer, _now = self._timer()
        other = TurnStageTimer()
        session = mock.Mock()
        session._turn_timer = other
        with mock.patch.object(audit_chain, "flush"):
            finish_turn_timer(session, timer, "lite")
        self.assertIs(session._turn_timer, other)

    def test_finish_turn_timer_never_raises(self):
        timer, _now = self._timer()

        class _BadSession:
            _turn_timer = timer

            @property
            def _last_turn_timings(self):
                raise RuntimeError("unreadable")

            @_last_turn_timings.setter
            def _last_turn_timings(self, _value):
                raise RuntimeError("unwritable")

        with mock.patch.object(audit_chain, "flush"):
            summary = finish_turn_timer(_BadSession(), timer, "local")
        self.assertIsNotNone(summary)

    def test_finalize_stray_closes_unfinished_timer(self):
        from core.voice.live_latency import finalize_stray_turn_timer

        timer, _now = self._timer()
        session = mock.Mock()
        session._turn_timer = timer
        with mock.patch.object(audit_chain, "flush"):
            finalize_stray_turn_timer(session, "local")
        self.assertTrue(timer.finished)
        self.assertIsNone(session._turn_timer)
        self.assertIsNotNone(session._last_turn_timings)

    def test_finalize_stray_noops_when_finished_or_absent(self):
        from core.voice.live_latency import finalize_stray_turn_timer

        timer, _now = self._timer()
        timer.finish()
        session = mock.Mock()
        session._turn_timer = timer
        with mock.patch.object(audit_chain, "flush") as flush_mock:
            finalize_stray_turn_timer(session, "local")
        flush_mock.assert_not_called()
        session2 = mock.Mock()
        session2._turn_timer = None
        with mock.patch.object(audit_chain, "flush") as flush_mock:
            finalize_stray_turn_timer(session2, "local")
        flush_mock.assert_not_called()


# ---------------------------------------------------------------------------
# F2 — BILINEAR vision resize
# ---------------------------------------------------------------------------


def _recording_resize(orig):
    seen = []

    def _resize(self, size, resample=None, box=None, reducing_gap=None):
        seen.append(resample)
        return orig(self, size, resample, box, reducing_gap)

    return seen, _resize


def _recording_thumbnail(orig):
    seen = []

    def _thumbnail(self, size, resample=Image.BICUBIC,
                   reducing_gap=None):
        seen.append(resample)
        return orig(self, size, resample, reducing_gap)

    return seen, _thumbnail


class TestF2BilinearResize(unittest.TestCase):
    def test_resize_for_model_uses_bilinear(self):
        img = Image.new("RGB", (100, 50), (10, 20, 30))
        seen, wrapper = _recording_resize(Image.Image.resize)
        with mock.patch.object(Image.Image, "resize", wrapper):
            out = resize_for_model(img, "qwen3-vl-2b")
        self.assertEqual(seen, [Image.BILINEAR])
        # Factor grid preserved: longest side 100 -> 96 (32 * 3).
        self.assertEqual(out.size, (96, 48))

    def test_grounding_shot_thumbnail_uses_bilinear(self):
        from core.desktop import screen_capture as _sc

        big = Image.new("RGB", (2000, 1200), (200, 200, 200))
        seen, wrapper = _recording_thumbnail(Image.Image.thumbnail)
        with mock.patch.object(_sc, "grab_virtual",
                               return_value={"ok": True}), \
                mock.patch.object(_sc, "frame_to_pil",
                                  return_value=big), \
                mock.patch.object(Image.Image, "thumbnail", wrapper):
            shot = capture_grounding_shot()
        self.assertEqual(seen, [Image.BILINEAR])
        self.assertIsNotNone(shot[0])
        sent = Image.open(io.BytesIO(shot[0]))
        self.assertLessEqual(max(sent.size), 1024)

    def test_vision_manager_screen_thumbnail_uses_bilinear(self):
        from core.desktop.vision_manager import vision_manager

        big = Image.new("RGB", (1920, 1080), (30, 34, 40))
        meta = {"screen_width": 1920, "screen_height": 1080,
                "native_width": 1920, "native_height": 1080,
                "cropped": False, "crop_left": 0, "crop_top": 0,
                "crop_width": 1920, "crop_height": 1080}
        seen, wrapper = _recording_thumbnail(Image.Image.thumbnail)
        with mock.patch.object(
                vision_manager, "capture_native_image",
                return_value=(big, meta)), \
                mock.patch.object(Image.Image, "thumbnail", wrapper):
            data, _fmt = vision_manager.capture_screen()
        self.assertEqual(seen, [Image.BILINEAR])
        sent = Image.open(io.BytesIO(data))
        self.assertLessEqual(max(sent.size), 1024)


# ---------------------------------------------------------------------------
# F3 — lazy pack handlers
# ---------------------------------------------------------------------------


class TestF3LazyHandler(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from core.funnel.tools_registry import ToolRegistry

        cls.reg = ToolRegistry()
        cls._tmp = tempfile.TemporaryDirectory()
        cls._mod_path = Path(cls._tmp.name) / "probe_10g_mod.py"
        cls._mod_path.write_text(
            "CALLS = []\n"
            "\n"
            "def probe_handler(x, cancel_token=None):\n"
            "    CALLS.append(x)\n"
            "    return {'echo': x}\n"
            "\n"
            "def probe_no_token(x):\n"
            "    return {'echo': x}\n",
            encoding="utf-8")
        sys.path.insert(0, cls._tmp.name)

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(cls._tmp.name)
        cls._tmp.cleanup()
        sys.modules.pop("probe_10g_mod", None)

    def _register_probe(self, name, attr="probe_handler"):
        self.reg.register_lazy(
            name, "10g probe tool",
            {"type": "object",
             "properties": {"x": {"type": "string"}},
             "required": ["x"]},
            module="probe_10g_mod", attr=attr)
        return self.reg._tools[name]["handler"]

    def _fresh_probe(self, name, suffix, attr="probe_handler"):
        """A pristine probe module (unique name, never imported).

        unittest runs methods alphabetically, so the
        import-state tests must not share one module with the
        tests that resolve the proxy first (signature /
        dispatch-args) — each gets its own never-imported module.
        """
        mod_name = f"probe_10g_{suffix}"
        path = Path(self._tmp.name) / f"{mod_name}.py"
        path.write_text(
            "CALLS = []\n"
            "\n"
            "def probe_handler(x, cancel_token=None):\n"
            "    CALLS.append(x)\n"
            "    return {'echo': x}\n",
            encoding="utf-8")
        sys.modules.pop(mod_name, None)
        self.addCleanup(lambda: sys.modules.pop(mod_name, None))
        self.reg.register_lazy(
            name, "10g probe tool",
            {"type": "object",
             "properties": {"x": {"type": "string"}},
             "required": ["x"]},
            module=mod_name, attr=attr)
        return self.reg._tools[name]["handler"], mod_name

    def test_registration_does_not_import_module(self):
        _handler, mod_name = self._fresh_probe(
            "probe_10g_lazy_reg", "reg")
        self.assertNotIn(mod_name, sys.modules)

    def test_first_call_imports_and_returns_result(self):
        from core.funnel.tools_registry_core import (
            _funnel_dispatch_scope,
        )

        handler, mod_name = self._fresh_probe(
            "probe_10g_lazy_first", "first")
        self.assertNotIn(mod_name, sys.modules)
        with _funnel_dispatch_scope():
            result = handler(x="hi")
        self.assertEqual(result, {"echo": "hi"})
        self.assertIn(mod_name, sys.modules)
        self.assertEqual(sys.modules[mod_name].CALLS, ["hi"])

    def test_second_call_reuses_cached_handler(self):
        from core.funnel.tools_registry_core import (
            _funnel_dispatch_scope,
        )

        handler, mod_name = self._fresh_probe(
            "probe_10g_lazy_second", "second")
        with _funnel_dispatch_scope():
            handler(x="one")
            handler(x="two")
        mod = sys.modules[mod_name]
        self.assertEqual(mod.CALLS, ["one", "two"])
        self.assertIsNotNone(handler._resolved)

    def test_signature_inspection_sees_real_handler(self):
        import inspect

        handler = self._register_probe("probe_10g_lazy_d")
        params = inspect.signature(handler).parameters
        self.assertIn("x", params)
        self.assertIn("cancel_token", params)

    def test_dispatch_args_drops_undeclared_keys(self):
        # TOOL-02: the drop list comes from the REAL signature,
        # not the permissive fallback (which would pass everything).
        handler = self._register_probe("probe_10g_lazy_e")
        self.reg._log_activity = lambda name, status: None
        filtered, dropped = self.reg._dispatch_args(
            "probe_10g_lazy_e", handler,
            {"x": "v", "bogus": 1})
        self.assertEqual(filtered, {"x": "v"})
        self.assertEqual(dropped, ["bogus"])

    def test_direct_call_outside_funnel_refuses(self):
        handler = self._register_probe("probe_10g_lazy_f")
        with self.assertRaises(RuntimeError):
            handler(x="hi")

    def test_reregistration_noops(self):
        self._register_probe("probe_10g_lazy_g")
        # Same address -> the identical cached proxy -> REG-01 no-op.
        self._register_probe("probe_10g_lazy_g")

    def test_execute_end_to_end(self):
        from core import confirm_gate
        from core.funnel.tools_handlers import reset_tool_budget

        reset_tool_budget()
        # The probe is a mutating tool, so the funnel asks for
        # confirmation — approve it, exactly as the A2 suites do.
        confirm_gate.register_handler(lambda *a, **k: True)
        try:
            handler = self._register_probe("probe_10g_lazy_exec")
            result = self.reg.execute("probe_10g_lazy_exec",
                                      {"x": "hello"})
            self.assertEqual(result.get("status"), "success")
            self.assertEqual(result.get("result"), {"echo": "hello"})
            self.assertIsNotNone(handler._resolved)
        finally:
            confirm_gate.clear_handler()
            reset_tool_budget()


class TestF3SkillsAdminLazyIntegration(unittest.TestCase):
    def test_skills_admin_modules_not_imported_but_tools_present(self):
        lazy = ["bookings", "security_scan", "ip_camera", "game_server",
                "ebook_library", "lodging", "stage_lighting",
                "solar_yield", "wardrobe", "billing", "mcp_registry",
                "agent_call", "prompt_tune", "voice_agent"]
        direct = ["document_vault", "warranty_log", "expiry_radar",
                  "contact_card", "service_schedule", "maintenance_due",
                  "emergency_card", "gift_log", "borrow_log",
                  "asset_inventory", "home_inventory", "warehouse_stock"]
        script = (
            "import sys\n"
            "sys.path.insert(0, '.')\n"
            "from core.funnel.tools_registry import tools\n"
            "from core.funnel.tools_registry_core import _LazyHandler\n"
            "lazy = %r\n"
            "direct = %r\n"
            "missing = [n for n in lazy + direct "
            "if n not in tools._tools]\n"
            "# prompt_tune is imported by audio_localise/media_chat\n"
            "# during registry import, so it is excluded from the\n"
            "# unimported set; its registration is still lazy\n"
            "# (checked below via the stored handler type).\n"
            "unimported = [m for m in lazy if m != 'prompt_tune']\n"
            "imported = [m for m in unimported "
            "if ('core.' + m) in sys.modules]\n"
            "not_lazy = [n for n in lazy if not isinstance(\n"
            "    tools._tools[n]['handler'], _LazyHandler)]\n"
            "print('MISSING:', missing)\n"
            "print('IMPORTED:', imported)\n"
            "print('NOT_LAZY:', not_lazy)\n"
            "sys.exit(1 if (missing or imported or not_lazy) else 0)\n"
            % (lazy, direct)
        )
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(ROOT), capture_output=True, text=True, timeout=180)
        self.assertEqual(proc.returncode, 0,
                         "registry import must leave 13 handler "
                         "modules unimported (prompt_tune excepted — "
                         "imported by audio_localise/media_chat) "
                         "with all 26 tools present and all 14 lazy "
                         f"handlers stored as proxies:\n{proc.stdout}"
                         f"\n{proc.stderr}")


# ---------------------------------------------------------------------------
# F4 — one grab per click (pinning test)
# ---------------------------------------------------------------------------


class TestF4OneGroundingShot(unittest.TestCase):
    def test_one_vision_pick_takes_exactly_one_shot(self):
        calls = []

        def _fake_capture():
            calls.append(1)
            return (b"fake-jpeg", 800, 600, (0, 0, 800, 600))

        def _fake_call(image_bytes, target):
            return ({"x": 500, "y": 500}, None)

        result = vision_ground_pick(
            "Settings",
            capture_fn=_fake_capture,
            call_fn=_fake_call,
            signed_in_fn=lambda: True)
        self.assertEqual(len(calls), 1,
                         "one vision pick must take exactly one "
                         "grounding shot (10g F4)")
        self.assertEqual(result.get("status"), "pick")
        self.assertEqual(result.get("rung"), "vision")


# ---------------------------------------------------------------------------
# F5 — region-first screen reads
# ---------------------------------------------------------------------------


class TestF5AdapterRegionCapture(unittest.TestCase):
    def _backend_with_stubs(self, rect):
        from core.desktop import uia as _uia
        from core.desktop import vision as _vision

        seen_rect = []
        seen_meta = []
        fake_img = Image.new("RGB", (400, 400), (9, 9, 9))

        def _fake_screen(monitor_rect=None):
            seen_rect.append(monitor_rect)
            return fake_img

        def _fake_ocr(image, meta):
            seen_meta.append(dict(meta))
            return [{"text": "hi", "x": 10, "y": 20,
                     "w": 30, "h": 10}]

        patches = [
            mock.patch.object(_vision, "foreground_window_rect",
                              return_value=rect),
            mock.patch.object(_uia, "_screen_image", _fake_screen),
            mock.patch.object(_vision, "_ocr_words_for_image",
                              _fake_ocr),
        ]
        for p in patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in patches])
        return _DefaultBackend(), seen_rect, seen_meta, fake_img

    def test_capture_uses_window_rect_and_ocr_offsets_boxes(self):
        be, seen_rect, seen_meta, fake_img = \
            self._backend_with_stubs((100, 200, 500, 600))
        cap = be.capture()
        self.assertIs(cap, fake_img)
        self.assertEqual(seen_rect, [(100, 200, 500, 600)])
        self.assertEqual(be._capture_origin, (100, 200))
        words, note = be.ocr_words(cap)
        self.assertEqual(len(words), 1)
        self.assertEqual(seen_meta, [{"crop_left": 100,
                                      "crop_top": 200}])

    def test_no_focus_falls_back_to_full_screen(self):
        be, seen_rect, seen_meta, fake_img = \
            self._backend_with_stubs(None)
        cap = be.capture()
        self.assertEqual(seen_rect, [None])
        self.assertEqual(be._capture_origin, (0, 0))
        be.ocr_words(cap)
        self.assertEqual(seen_meta, [{"crop_left": 0,
                                      "crop_top": 0}])


# ---------------------------------------------------------------------------
# F6 — frame diff on downscaled/grayscale frames
# ---------------------------------------------------------------------------


def _png_bytes(img):
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestF6DownscaledDiff(unittest.TestCase):
    def test_identical_frames_zero(self):
        frame = _png_bytes(Image.new("RGB", (1920, 1080),
                                     (30, 34, 40)))
        self.assertEqual(eyes.diff_pct(frame, frame), 0.0)

    def test_half_changed_frame_near_fifty_percent(self):
        a = Image.new("RGB", (1920, 1080), (30, 34, 40))
        b = a.copy()
        from PIL import ImageDraw

        ImageDraw.Draw(b).rectangle(
            [0, 0, 959, 1079], fill=(220, 220, 220))
        pct = eyes.diff_pct(_png_bytes(a), _png_bytes(b))
        self.assertGreater(pct, 45.0)
        self.assertLess(pct, 55.0)

    def test_small_change_stays_small(self):
        a = Image.new("RGB", (1920, 1080), (30, 34, 40))
        b = a.copy()
        from PIL import ImageDraw

        ImageDraw.Draw(b).rectangle(
            [100, 100, 199, 199], fill=(220, 220, 220))
        pct = eyes.diff_pct(_png_bytes(a), _png_bytes(b))
        self.assertGreater(pct, 0.2)
        self.assertLess(pct, 1.0)

    def test_undecodable_raises_value_error(self):
        frame = _png_bytes(Image.new("RGB", (64, 64), (0, 0, 0)))
        with self.assertRaises(ValueError):
            eyes.diff_pct(b"not an image", frame)


# ---------------------------------------------------------------------------
# F8 — Whisper warm-up helper
# ---------------------------------------------------------------------------


class TestF8WarmWhisper(unittest.TestCase):
    def test_unavailable_without_engine_never_raises(self):
        from core.voice import asr

        if asr.faster_whisper_available():
            self.skipTest("faster-whisper is installed here")
        first = asr.warm_whisper_model()
        self.assertEqual(first.get("status"), "unavailable")
        # A second call must not re-attempt a load or raise.
        second = asr.warm_whisper_model()
        self.assertEqual(second.get("status"), "unavailable")

    def test_already_loaded_status(self):
        from core.voice import asr

        model_arg = asr.resolve_model_arg()
        sentinel = object()
        asr._SHARED_MODELS[model_arg] = sentinel
        try:
            status = asr.warm_whisper_model()
        finally:
            del asr._SHARED_MODELS[model_arg]
        self.assertEqual(status.get("status"), "already_loaded")
        self.assertEqual(status.get("model"), model_arg)


# ---------------------------------------------------------------------------
# F9 — the 120-calls-per-minute safety budget (behaviour pinned)
# ---------------------------------------------------------------------------


def _patch_budget_clock(clock):
    """Patch the injectable budget clock on every loaded facade."""
    from core.funnel import tools_handlers as _facade

    targets = []
    for name in ("core.funnel.tools_handlers",
                 "voice_assistant.core.funnel.tools_handlers"):
        mod = sys.modules.get(name)
        if mod is not None:
            targets.append(mod)
    if not targets:
        targets = [_facade]
    patches = [mock.patch.object(mod, "_budget_now",
                                 lambda: clock[0])
               for mod in targets]
    for p in patches:
        p.start()
    return patches


class TestF9BudgetWindow(unittest.TestCase):
    def setUp(self):
        from core.funnel.tools_handlers_limits import (
            _budget_timestamps,
            reset_tool_budget,
        )

        reset_tool_budget()
        self._clock = [0.0]
        self._patches = _patch_budget_clock(self._clock)
        self.addCleanup(lambda: [p.stop() for p in self._patches])
        self.addCleanup(reset_tool_budget)
        self._timestamps = _budget_timestamps

    def test_120_dispatches_then_121st_refused(self):
        from core.funnel.tools_handlers_limits import (
            _budget_check,
            _tool_call_budget,
        )

        self.assertEqual(_tool_call_budget(), 120)
        for _ in range(120):
            self.assertIsNone(_budget_check("probe", is_read=False))
        refused = _budget_check("probe", is_read=False)
        self.assertIsNotNone(refused)
        self.assertIn("120", refused)

    def test_window_drains_after_60_seconds(self):
        from core.funnel.tools_handlers_limits import _budget_check

        for _ in range(120):
            self.assertIsNone(_budget_check("probe", is_read=False))
        self.assertIsNotNone(_budget_check("probe", is_read=False))
        self._clock[0] = 61.0
        self.assertIsNone(_budget_check("probe", is_read=False))

    def test_refused_call_does_not_extend_lockout(self):
        from core.funnel.tools_handlers_limits import _budget_check

        for _ in range(120):
            self.assertIsNone(_budget_check("probe", is_read=False))
        self.assertEqual(len(self._timestamps), 120)
        self.assertIsNotNone(_budget_check("probe", is_read=False))
        self.assertEqual(len(self._timestamps), 120,
                         "a refused call must not record a timestamp")
        self._clock[0] = 61.0
        self.assertIsNone(_budget_check("probe", is_read=False))
        self.assertEqual(len(self._timestamps), 1)


class TestF9BudgetThroughExecute(unittest.TestCase):
    def test_validation_refusal_does_not_consume_budget(self):
        from core.funnel.tools_handlers import reset_tool_budget
        from core.funnel.tools_handlers_limits import _tool_call_budget
        from core.funnel.tools_registry import tools

        self.assertEqual(_tool_call_budget(), 120)
        reset_tool_budget()
        clock = [0.0]
        patches = _patch_budget_clock(clock)
        try:
            for _ in range(119):
                result = tools.execute("get_current_time_date", {})
                self.assertEqual(result.get("status"), "success")
            # Unknown tool: validation refuses BEFORE the budget
            # stage, so it must not consume one of the 120.
            unknown = tools.execute("no_such_tool_xyz", {})
            self.assertNotEqual(unknown.get("kind"), "budget")
            # 120th real dispatch still proceeds.
            result = tools.execute("get_current_time_date", {})
            self.assertEqual(result.get("status"), "success")
            # 121st real dispatch trips the brake.
            tripped = tools.execute("get_current_time_date", {})
            self.assertEqual(tripped.get("status"), "refused")
            self.assertEqual(tripped.get("kind"), "budget")
        finally:
            for p in patches:
                p.stop()
            reset_tool_budget()


if __name__ == "__main__":
    unittest.main()
