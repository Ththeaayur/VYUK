"""Phase 10a — fast vision (D1-D9).

Headless tests for every change: UIA-first evidence (D1),
backend cache (D2), snapshot re-use (D3), changed-cells-only
parse + vectorised classifier (D4/D5), region calibration
hint (D4), verify-by-predicted-rect (D6), region OCR + OCR
cache + diff-before-OCR + settled scroll (D7), per-stage
timings (D9). No new files, no new dependency, no network.
"""

import io
import os
import sys
import unittest
from unittest import mock

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(
    os.path.abspath(__file__))))

from core import eyes as _eyes  # noqa: E402
from core import screen_qa  # noqa: E402
from core import skills_games  # noqa: E402
from core.desktop import control_system as _cs  # noqa: E402
from core.desktop import perception_adapter as _pa  # noqa: E402
from core.desktop import screen_capture as _sc  # noqa: E402
from core import skills_hands3_capture_scroll as _scroll  # noqa: E402
from core import click_anywhere_tool as _ca  # noqa: E402
from tests.test_game_chain import (  # noqa: E402
    TEST_COLOURS, make_frame, _all_covered_board,
    _fake_chain_state, _fake_turn_providers)
from tests.test_s7_perception_adapter import FakeBackend  # noqa: E402


def _jpeg_bytes(image):
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="JPEG", quality=80)
    return buf.getvalue()


def _fake_jpeg():
    return _jpeg_bytes(Image.new("RGB", (64, 48), (255, 255, 255)))


# ---------------------------------------------------------------------------
# D1 — UIA-first evidence
# ---------------------------------------------------------------------------

class TestCollectEvidenceUiaFirst(unittest.TestCase):
    def _evidence(self, question, **overrides):
        order = []
        calls = {"ocr": 0}

        def capture():
            order.append("capture")
            return _fake_jpeg()

        def ocr(data):
            order.append("ocr")
            calls["ocr"] += 1
            return "hello world", ""

        def window():
            order.append("window")
            return "Active window: Notes"

        def controls():
            order.append("controls")
            return ["Save (Button)", "Close (Button)"]

        fakes = {"capture": capture, "ocr": ocr, "window": window,
                 "controls": controls}
        fakes.update(overrides)
        ev = screen_qa.collect_screen_evidence(question=question,
                                               **fakes)
        return ev, order, calls

    def test_controls_run_before_ocr(self):
        ev, order, _calls = self._evidence("hello world")
        self.assertEqual(order, ["capture", "window", "controls",
                                 "ocr"])
        self.assertIn("capture_ms", ev["timings"])
        self.assertIn("window_ms", ev["timings"])
        self.assertIn("controls_ms", ev["timings"])
        self.assertIn("ocr_ms", ev["timings"])

    def test_ocr_skipped_when_controls_answer_the_question(self):
        ev, _order, calls = self._evidence("save button")
        self.assertEqual(calls["ocr"], 0)
        self.assertTrue(ev["ocr_skipped"])
        self.assertEqual(ev["timings"]["ocr_ms"], 0.0)
        self.assertEqual(ev["ocr_text"], "")
        self.assertEqual(ev["controls"], ["Save (Button)",
                                          "Close (Button)"])

    def test_ocr_runs_when_a_token_is_missing_from_controls(self):
        ev, _order, calls = self._evidence("error message")
        self.assertEqual(calls["ocr"], 1)
        self.assertFalse(ev["ocr_skipped"])
        self.assertEqual(ev["ocr_text"], "hello world")

    def test_describe_mode_still_runs_ocr(self):
        ev, _order, calls = self._evidence("")
        self.assertEqual(calls["ocr"], 1)
        self.assertFalse(ev["ocr_skipped"])

    def test_answer_uses_controls_without_ocr(self):
        answer = screen_qa.answer_screen_question(
            "save button",
            capture=lambda: _fake_jpeg(),
            ocr=lambda d: (_ for _ in ()).throw(
                AssertionError("OCR must not run")),
            window=lambda: "Active window: Notes",
            controls=lambda: ["Save (Button)"])
        self.assertIn("Save (Button)", answer)


# ---------------------------------------------------------------------------
# D2 — backend cache
# ---------------------------------------------------------------------------

class TestBackendCache(unittest.TestCase):
    def tearDown(self):
        _sc.invalidate_backend_cache()

    def test_same_instance_returned_twice(self):
        _sc.invalidate_backend_cache()
        first = _sc._select_backend(None)
        second = _sc._select_backend(None)
        self.assertIs(first, second)

    def test_injected_backend_is_never_cached(self):
        _sc.invalidate_backend_cache()
        injected = mock.Mock()
        injected.backend_name = "injected"
        self.assertIs(_sc._select_backend(injected), injected)
        # The auto-selected backend is still selected fresh.
        auto = _sc._select_backend(None)
        self.assertIsNot(auto, injected)
        self.assertIs(_sc._select_backend(None), auto)

    def test_patching_a_probe_busts_the_cache(self):
        _sc.invalidate_backend_cache()
        first = _sc._select_backend(None)
        with mock.patch.object(
                _sc, "_real_backend",
                side_effect=_sc._EngineUnavailable("gone")):
            second = _sc._select_backend(None)
        self.assertIsNot(first, second)
        self.assertEqual(getattr(second, "backend_name", None),
                         "imagegrab")


# ---------------------------------------------------------------------------
# D3 — snapshot re-use
# ---------------------------------------------------------------------------

class TestObserveReuse(unittest.TestCase):
    def test_fresh_snapshot_is_reused_without_a_new_capture(self):
        be = FakeBackend()
        snap = _pa.observe(backend=be)
        self.assertFalse(snap["reused"])
        self.assertIn("capture_ms", snap["timings"])
        calls_before = dict(be.calls)
        reused = _pa.observe(backend=be, previous=snap)
        self.assertTrue(reused["reused"])
        self.assertEqual(reused["stamp"], snap["stamp"])
        self.assertEqual(reused["marks"], snap["marks"])
        self.assertEqual(be.calls["capture"], calls_before["capture"])
        self.assertEqual(be.calls["ocr_words"],
                         calls_before["ocr_words"])
        self.assertEqual(reused["timings"]["capture_ms"], 0.0)
        self.assertEqual(reused["timings"]["ocr_ms"], 0.0)

    def test_stale_snapshot_reobserves_and_names_the_reason(self):
        be = FakeBackend()
        snap = _pa.observe(backend=be)
        be.fg = dict(be.fg, hwnd=999)
        fresh = _pa.observe(backend=be, previous=snap)
        self.assertFalse(fresh["reused"])
        self.assertNotEqual(fresh["stamp"], snap["stamp"])
        self.assertIn("hwnd", fresh["reuse_refused"])
        self.assertEqual(be.calls["capture"], 2)

    def test_denylisted_foreground_refuses_reuse(self):
        be = FakeBackend()
        snap = _pa.observe(backend=be)
        be.block = "1Password is in front"
        refused = _pa.observe(backend=be, previous=snap)
        self.assertEqual(refused["capture_status"], "denied")
        self.assertEqual(refused["marks"], [])
        self.assertEqual(be.calls["capture"], 1)


# ---------------------------------------------------------------------------
# D4/D5 — changed-cells parse + vectorised classifier
# ---------------------------------------------------------------------------

class TestChangedCellsParse(unittest.TestCase):
    def setUp(self):
        self.geo = {"origin": (0, 0), "cell_size": 32,
                    "rows": 9, "cols": 9}
        self.before = _all_covered_board()
        self.after = _all_covered_board()
        self.after[0][0] = "revealed 1"
        self.after[4][4] = "flagged"
        self.after[8][8] = "revealed 3"
        self.f_before = make_frame(self.before)
        self.f_after = make_frame(self.after)
        self.parsed_before = screen_qa.read_cell_grid(
            self.f_before, self.geo, TEST_COLOURS)
        self.assertTrue(self.parsed_before["ok"], self.parsed_before)

    def test_changed_cells_detects_exactly_the_changed_cells(self):
        changed = screen_qa.changed_cells(
            self.f_after, self.f_before, self.geo)
        self.assertEqual(sorted(changed),
                         [(0, 0), (4, 4), (8, 8)])

    def test_identical_frames_change_nothing(self):
        self.assertEqual(
            screen_qa.changed_cells(
                self.f_before, self.f_before, self.geo), [])

    def test_untrustworthy_diff_returns_none(self):
        self.assertIsNone(screen_qa.changed_cells(
            self.f_after, np.zeros((10, 10, 3), dtype=np.uint8),
            self.geo))

    def test_changed_only_parse_matches_full_parse(self):
        changed = screen_qa.changed_cells(
            self.f_after, self.f_before, self.geo)
        parsed = screen_qa.read_cell_grid(
            self.f_after, self.geo, TEST_COLOURS,
            previous_board=self.parsed_before["board"],
            changed=changed)
        self.assertTrue(parsed["ok"], parsed)
        self.assertEqual(parsed["board"], self.after)
        self.assertEqual(parsed["parse_mode"], "changed-only")
        self.assertEqual(parsed["classified"], 3)

    def test_no_changes_returns_the_carried_board(self):
        parsed = screen_qa.read_cell_grid(
            self.f_before, self.geo, TEST_COLOURS,
            previous_board=self.parsed_before["board"], changed=[])
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["parse_mode"], "unchanged")
        self.assertEqual(parsed["classified"], 0)
        self.assertEqual(parsed["board"], self.before)

    def test_untrusted_previous_board_falls_back_to_full_parse(self):
        for bad_board in ([["covered"] * 9] * 8,  # wrong shape
                          [["covered"] * 9 for _ in range(8)]
                          + [["covered"] * 8 + ["bogus"]]):
            parsed = screen_qa.read_cell_grid(
                self.f_after, self.geo, TEST_COLOURS,
                previous_board=bad_board, changed=[(0, 0)])
            self.assertTrue(parsed["ok"], parsed)
            self.assertEqual(parsed["parse_mode"], "full")
            self.assertEqual(parsed["board"], self.after)

    def test_out_of_range_changed_cells_fall_back_to_full_parse(self):
        parsed = screen_qa.read_cell_grid(
            self.f_after, self.geo, TEST_COLOURS,
            previous_board=self.parsed_before["board"],
            changed=[(99, 99)])
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["parse_mode"], "full")

    def test_unknown_changed_cell_still_halts_the_board(self):
        # A cell painted a colour the map does not know.
        frame = make_frame(self.after)
        frame[0:32, 0:32] = (7, 77, 177)
        parsed = screen_qa.read_cell_grid(
            frame, self.geo, TEST_COLOURS,
            previous_board=self.parsed_before["board"],
            changed=[(0, 0)])
        self.assertFalse(parsed["ok"])
        self.assertIn((0, 0), parsed["unknown_cells"])

    def test_vectorised_classifier_matches_python_loop(self):
        values = (["covered", "flagged"]
                  + ["revealed %d" % n for n in range(9)]
                  + ["mine-hit"])
        geo = {"origin": (0, 0), "cell_size": 32,
               "rows": 1, "cols": len(values)}
        frame = make_frame([values])
        arr = screen_qa._frame_to_rgb_array(frame)
        for i, value in enumerate(values):
            got = screen_qa._classify_cell(
                arr, i * 32, 0, 32, TEST_COLOURS, 20.0)
            want = screen_qa._classify_cell_python(
                arr, i * 32, 0, 32, TEST_COLOURS, 20.0)
            self.assertEqual(got, value, value)
            self.assertEqual(got, want, value)

    def test_classifier_agrees_on_noise_cells(self):
        # A stray glyph pixel is noise; two glyphs is unknown —
        # in both implementations.
        frame = make_frame([["covered"] * 3])
        arr = screen_qa._frame_to_rgb_array(frame)
        arr[16, 16] = (255, 0, 0)  # one stray flag-red pixel
        self.assertEqual(
            screen_qa._classify_cell(arr, 64, 0, 32, TEST_COLOURS,
                                     20.0),
            screen_qa._classify_cell_python(arr, 64, 0, 32,
                                            TEST_COLOURS, 20.0))


class TestCalibrateHint(unittest.TestCase):
    def test_hint_covering_the_board_is_used(self):
        frame = make_frame(_all_covered_board())
        anchors = {"covered": TEST_COLOURS["covered"][0],
                   "rows": 9, "cols": 9}
        found = screen_qa.calibrate_grid(
            frame, anchors, colour_map=TEST_COLOURS,
            hint_rect=(0, 0, 288, 288))
        self.assertTrue(found["ok"], found)
        self.assertTrue(found["hint_used"])

    def test_hint_missing_the_board_falls_back_to_full_scan(self):
        frame = make_frame(_all_covered_board())
        anchors = {"covered": TEST_COLOURS["covered"][0],
                   "rows": 9, "cols": 9}
        found = screen_qa.calibrate_grid(
            frame, anchors, colour_map=TEST_COLOURS,
            hint_rect=(2000, 2000, 2100, 2100))
        self.assertTrue(found["ok"], found)
        self.assertFalse(found["hint_used"])
        self.assertEqual(found["geometry"]["origin"], (0, 0))

    def test_malformed_hint_is_ignored(self):
        frame = make_frame(_all_covered_board())
        anchors = {"covered": TEST_COLOURS["covered"][0],
                   "rows": 9, "cols": 9}
        found = screen_qa.calibrate_grid(
            frame, anchors, colour_map=TEST_COLOURS,
            hint_rect="not a rect")
        self.assertTrue(found["ok"], found)


# ---------------------------------------------------------------------------
# D4 driver wiring — observe is diff-first, moved board recalibrates
# ---------------------------------------------------------------------------

class TestDriverChangedCells(unittest.TestCase):
    def test_second_observe_is_changed_only(self):
        first = _all_covered_board()
        second = _all_covered_board()
        second[0][0] = "revealed 1"
        providers = _fake_turn_providers(
            [make_frame(first), make_frame(second)])
        state = _fake_chain_state()
        first_read = skills_games._read_observe_board(
            {}, state=state, providers=providers)
        self.assertTrue(first_read["ok"], first_read)
        self.assertEqual(first_read["parse_mode"], "full")
        second_read = skills_games._read_observe_board(
            {}, state=state, providers=providers)
        self.assertTrue(second_read["ok"], second_read)
        self.assertEqual(second_read["board"], second)
        self.assertEqual(second_read["parse_mode"], "changed-only")
        self.assertEqual(second_read["changed_cells"], 1)
        self.assertIn("diff_ms", second_read)

    def test_unchanged_observe_carries_the_board(self):
        board = _all_covered_board()
        providers = _fake_turn_providers(
            [make_frame(board), make_frame(board)])
        state = _fake_chain_state()
        skills_games._read_observe_board({}, state=state,
                                         providers=providers)
        second_read = skills_games._read_observe_board(
            {}, state=state, providers=providers)
        self.assertTrue(second_read["ok"], second_read)
        self.assertEqual(second_read["parse_mode"], "unchanged")
        self.assertEqual(second_read["changed_cells"], 0)
        self.assertEqual(second_read["board"], board)

    def test_moved_board_recalibrates_from_the_hint(self):
        # 400x400 frames: the board sits at (0,0), then at
        # (16,16) — half a cell, so the cached geometry cannot
        # read it and the driver must recalibrate.
        first = make_frame(_all_covered_board(), offset=(0, 0))
        big_first = np.zeros((400, 400, 3), dtype=np.uint8)
        big_first[:, :] = (10, 10, 10)
        big_first[0:288, 0:288] = first
        second = make_frame(_all_covered_board(), offset=(0, 0))
        big_second = np.zeros((400, 400, 3), dtype=np.uint8)
        big_second[:, :] = (10, 10, 10)
        big_second[16:304, 16:304] = second
        providers = _fake_turn_providers([big_first, big_second])
        state = _fake_chain_state()
        first_read = skills_games._read_observe_board(
            {}, state=state, providers=providers)
        self.assertTrue(first_read["ok"], first_read)
        second_read = skills_games._read_observe_board(
            {}, state=state, providers=providers)
        self.assertTrue(second_read["ok"], second_read)
        self.assertEqual(second_read["board"], _all_covered_board())
        self.assertEqual(state["geometry"]["origin"], (16, 16))


# ---------------------------------------------------------------------------
# D6 — settled wait + pixel verify
# ---------------------------------------------------------------------------

class TestWaitForSettled(unittest.TestCase):
    def _frames(self):
        # Non-uniform frames: an 8x8 average-hash cannot tell two
        # UNIFORM frames apart (every pixel equals the mean, so
        # all bits are 1), so the "changing" frame carries its
        # black block in the opposite corner.
        first = Image.new("RGB", (32, 32), (255, 255, 255))
        first.paste(Image.new("RGB", (8, 8), (0, 0, 0)), (0, 0))
        second = Image.new("RGB", (32, 32), (255, 255, 255))
        second.paste(Image.new("RGB", (8, 8), (0, 0, 0)), (24, 24))
        return _jpeg_bytes(first), _jpeg_bytes(second)

    def test_stable_frames_settle(self):
        white, _black = self._frames()
        result = _eyes.wait_for_settled(
            lambda: white, budget_s=0.5, poll_s=0.01)
        self.assertTrue(result["settled"])
        self.assertEqual(result["polls"], 2)
        self.assertEqual(result["reason"], "")

    def test_changing_frames_hit_the_budget(self):
        import itertools

        white, black = self._frames()
        alternating = itertools.cycle([white, black])
        result = _eyes.wait_for_settled(
            lambda: next(alternating),
            budget_s=0.05, poll_s=0.01)
        self.assertFalse(result["settled"])
        self.assertEqual(result["reason"], "settle budget expired")

    def test_capture_failure_ends_the_wait_at_once(self):
        def _boom():
            raise RuntimeError("no display")

        result = _eyes.wait_for_settled(_boom, budget_s=0.6)
        self.assertFalse(result["settled"])
        self.assertEqual(result["polls"], 0)
        self.assertIn("capture failed", result["reason"])

    def test_undecodable_bytes_end_the_wait_at_once(self):
        result = _eyes.wait_for_settled(lambda: b"not an image",
                                        budget_s=0.6)
        self.assertFalse(result["settled"])
        self.assertIn("frame hash failed", result["reason"])


class TestVisibleClickPixelVerify(unittest.TestCase):
    def _run(self, titles, hashes):
        with mock.patch.object(
                _ca, "visible_click",
                return_value=(True, {"point": (100, 100)})) as vc, \
                mock.patch.object(_ca, "_foreground_title",
                                  side_effect=titles), \
                mock.patch.object(_ca, "_verify_region_hash",
                                  side_effect=hashes):
            result = _ca._visible_click_with_verify(
                100, 100, route="desktop", target="Save")
        return result, vc

    def test_pixel_change_is_effect_without_a_retry_click(self):
        result, vc = self._run(["Notepad", "Notepad"],
                               ["hash-a", "hash-b"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["effect_seen"], True)
        self.assertIn("area around the click changed",
                      result["report"])
        vc.assert_called_once()

    def test_pixel_unchanged_retries_once_then_reports_false(self):
        result, vc = self._run(["Notepad", "Notepad", "Notepad"],
                               ["hash-a", "hash-a", "hash-a"])
        self.assertTrue(result["ok"])
        self.assertEqual(result["effect_seen"], False)
        self.assertIn("nothing visibly changed after two tries",
                      result["report"])
        self.assertEqual(vc.call_count, 2)

    def test_unreadable_title_with_pixel_change_is_effect(self):
        result, vc = self._run([None, None], ["hash-a", "hash-b"])
        self.assertEqual(result["effect_seen"], True)
        vc.assert_called_once()

    def test_unavailable_hash_keeps_todays_behaviour(self):
        result, vc = self._run(["Notepad", "Notepad", "Notepad"],
                               [None, None, None])
        self.assertEqual(result["effect_seen"], False)
        self.assertEqual(vc.call_count, 2)


# ---------------------------------------------------------------------------
# D7 — OCR cache, narrowed E7, scroll settle + diff gate
# ---------------------------------------------------------------------------

class _FakeOutput:
    DICT = "dict"


class _FakePytesseract:
    def __init__(self, words_by_call):
        self.words_by_call = words_by_call
        self.calls = 0

    def image_to_data(self, prepared, lang=None, config=None,
                      output_type=None):
        self.calls += 1
        words = self.words_by_call[min(
            self.calls - 1, len(self.words_by_call) - 1)]
        return {
            "text": [w["text"] for w in words],
            "conf": [90] * len(words),
            "left": [w["left"] for w in words],
            "top": [w["top"] for w in words],
            "width": [w["width"] for w in words],
            "height": [w["height"] for w in words],
        }

    def image_to_string(self, prepared, lang=None, config=None):
        return "hello world"


def _word_data(words):
    return words


class TestOcrCache(unittest.TestCase):
    def setUp(self):
        _cs._OCR_WORDS_CACHE.clear()
        _cs._OCR_TEXT_CACHE.clear()
        self._lang = mock.patch.object(
            _cs, "_ocr_lang_config",
            return_value=("--psm 6", "eng", ""))
        self._lang.start()

    def tearDown(self):
        self._lang.stop()
        _cs._OCR_WORDS_CACHE.clear()
        _cs._OCR_TEXT_CACHE.clear()

    def test_identical_read_is_cached(self):
        image = Image.new("RGB", (200, 100), (255, 255, 255))
        meta = {"crop_left": 0, "crop_top": 0}
        words = [{"text": "hello", "left": 10, "top": 10,
                  "width": 40, "height": 20}]
        fake = _FakePytesseract([words])
        first, _note, cached = _cs._ocr_image_words(
            image, meta, fake, _FakeOutput)
        self.assertFalse(cached)
        second, _note2, cached2 = _cs._ocr_image_words(
            image, meta, fake, _FakeOutput)
        self.assertTrue(cached2)
        self.assertEqual(second, first)
        self.assertEqual(fake.calls, 1)

    def test_different_image_is_not_cached(self):
        meta = {"crop_left": 0, "crop_top": 0}
        words = [{"text": "hello", "left": 10, "top": 10,
                  "width": 40, "height": 20}]
        fake = _FakePytesseract([words, words])
        white = Image.new("RGB", (200, 100), (255, 255, 255))
        black = Image.new("RGB", (200, 100), (0, 0, 0))
        _cs._ocr_image_words(white, meta, fake, _FakeOutput)
        _words, _note, cached = _cs._ocr_image_words(
            black, meta, fake, _FakeOutput)
        self.assertFalse(cached)
        self.assertEqual(fake.calls, 2)

    def test_text_cache(self):
        image = Image.new("RGB", (200, 100), (255, 255, 255))
        fake = _FakePytesseract([[]])
        text, _note, cached = _cs._ocr_image_string(image, fake)
        self.assertFalse(cached)
        self.assertEqual(text, "hello world")
        text2, _note2, cached2 = _cs._ocr_image_string(image, fake)
        self.assertTrue(cached2)
        self.assertEqual(text2, "hello world")


class TestShouldFallback(unittest.TestCase):
    def test_same_known_title_suppresses_the_fallback(self):
        self.assertFalse(_cs._should_fallback(
            "Active window: Notes", "Active window: Notes"))

    def test_changed_title_falls_back(self):
        self.assertTrue(_cs._should_fallback(
            "Active window: Notes", "Active window: Settings"))

    def test_unknown_title_falls_back(self):
        self.assertTrue(_cs._should_fallback(None, None))
        self.assertTrue(_cs._should_fallback(
            "Active window: Notes", None))
        self.assertTrue(_cs._should_fallback(
            "Active window: Notes",
            "Active-window detection is only available on Windows"))


class TestOcrWordsNativeTimings(unittest.TestCase):
    def setUp(self):
        _cs._OCR_WORDS_CACHE.clear()
        _cs._OCR_TEXT_CACHE.clear()

    def tearDown(self):
        _cs._OCR_WORDS_CACHE.clear()
        _cs._OCR_TEXT_CACHE.clear()

    def _run(self, titles, crop_words, full_words):
        white = Image.new("RGB", (200, 100), (255, 255, 255))
        black = Image.new("RGB", (200, 100), (0, 0, 0))
        fake = _FakePytesseract([crop_words, full_words])

        def capture(full_screen=False, allow_one_task_ask=False):
            # NG-2 (audit 5): the real _capture_native_image seam gained
            # allow_one_task_ask; the fake mirrors it (the OCR first
            # attempt passes True). The flag is unused here — no display.
            if full_screen:
                return black, {"cropped": False, "crop_left": 0,
                               "crop_top": 0}
            return white, {"cropped": True, "crop_left": 0,
                           "crop_top": 0}

        module = sys.modules.setdefault("pytesseract", mock.Mock())
        with mock.patch.object(_cs, "_capture_native_image",
                               side_effect=capture), \
                mock.patch.object(_cs, "get_active_window",
                                  side_effect=titles), \
                mock.patch.object(_cs, "_ocr_lang_config",
                                  return_value=("--psm 6", "eng", "")), \
                mock.patch.dict(sys.modules,
                                {"pytesseract": mock.Mock(
                                    Output=_FakeOutput,
                                    image_to_data=fake.image_to_data)}), \
                mock.patch("core.voice.local_assets.configure_pytesseract",
                           return_value=True):
            words, error, meta = _cs.ocr_words_native()
        return words, error, meta, fake

    def test_empty_crop_with_same_window_skips_the_fallback(self):
        words, error, meta, fake = self._run(
            ["Active window: Notes", "Active window: Notes"],
            [], [{"text": "full", "left": 1, "top": 1, "width": 5,
                  "height": 5}])
        self.assertIsNone(error)
        self.assertEqual(words, [])
        self.assertEqual(meta["timings"]["attempts"], 1)
        self.assertFalse(meta["timings"]["fell_back"])
        self.assertIn("capture_ms", meta["timings"])
        self.assertIn("ocr_ms", meta["timings"])
        self.assertEqual(fake.calls, 1)

    def test_empty_crop_with_changed_window_falls_back(self):
        words, error, meta, fake = self._run(
            ["Active window: Notes", "Active window: Settings"],
            [], [{"text": "full", "left": 1, "top": 1, "width": 5,
                  "height": 5}])
        self.assertIsNone(error)
        self.assertEqual([w["text"] for w in words], ["full"])
        self.assertEqual(meta["timings"]["attempts"], 2)
        self.assertTrue(meta["timings"]["fell_back"])
        self.assertEqual(fake.calls, 2)


class TestScrollSettleAndDiff(unittest.TestCase):
    def _run(self, grab_images, max_attempts=3):
        words = [{"text": "hello", "left": 10, "top": 10,
                  "right": 50, "bottom": 30}]
        ocr_calls = {"n": 0}

        def fake_ocr():
            ocr_calls["n"] += 1
            return (list(words), None)

        queue = list(grab_images)

        def fake_grab():
            pil = queue.pop(0) if queue else grab_images[-1]
            return _jpeg_bytes(pil), pil

        with mock.patch.object(_scroll, "_ocr_words", fake_ocr), \
                mock.patch.object(_scroll, "_input_blocked",
                                  lambda: None), \
                mock.patch.object(_scroll, "_grab_screen_bytes",
                                  fake_grab), \
                mock.patch("core.desktop.cursor.scroll_cursor",
                           lambda amount, **kw: "Scrolled by 5 step(s)."):
            timings = {}
            result = _scroll.scroll_until_found(
                "warranty", max_attempts=max_attempts, timings=timings)
        return result, ocr_calls["n"], timings

    def test_frozen_page_stops_without_a_second_ocr(self):
        frozen = Image.new("RGB", (200, 100), (255, 255, 255))
        result, ocr_calls, timings = self._run([frozen])
        self.assertIn("stopped moving", result)
        self.assertEqual(ocr_calls, 1)
        self.assertEqual(timings["rounds"][0]["diff_fraction"], 0.0)
        self.assertIn("settle_ms", timings["rounds"][0])

    def test_moving_page_runs_the_next_ocr_round(self):
        white = Image.new("RGB", (200, 100), (255, 255, 255))
        black = Image.new("RGB", (200, 100), (0, 0, 0))
        result, ocr_calls, timings = self._run(
            [white, black, black], max_attempts=1)
        self.assertIn("stopped moving", result)
        self.assertEqual(ocr_calls, 2)
        self.assertEqual(timings["rounds"][0]["diff_fraction"], 1.0)

    def test_pil_change_fraction(self):
        white = Image.new("RGB", (200, 100), (255, 255, 255))
        black = Image.new("RGB", (200, 100), (0, 0, 0))
        self.assertEqual(
            _scroll._pil_change_fraction(white, white), 0.0)
        self.assertGreater(
            _scroll._pil_change_fraction(white, black), 0.9)
        self.assertIsNone(_scroll._pil_change_fraction(None, white))


if __name__ == "__main__":
    unittest.main()
