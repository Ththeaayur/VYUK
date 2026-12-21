import asyncio
import math
import queue
import threading
import unittest

import numpy as np

from core.config import config
from core.voice.live_filler import FILLER_GAP_S, FILLER_PHRASES, FILLER_TICK_S, FillerBridge
from core.voice.live_latency import (
    FIRST_SOUND_BUDGET_MS,
    VOICE_LATENCY_BUDGETS_MS,
    LatencyLedger,
    TurnLatency,
    TurnStageTimer,
    classify_attempt,
    distribution_summary,
    format_turn_summary,
)
from core.voice.local_client_speech import PLAY_HOLD_POLL_S
from core.voice.local_client_vad import (
    BARGE_IN_SUSTAIN_MS,
    MAX_UTTERANCE_S,
    POST_PLAYBACK_GUARD_MS,
    VAD_MIN_SPEECH_S,
    VAD_TRAILING_SILENCE_S,
    _SHORT_UTTERANCE_SILENCE_S,
)
from core.voice.mic_loop import run_mic_loop
from core.voice.wake_word import WAKE_POLL_S


class BudgetPinTests(unittest.TestCase):
    def test_stage_budgets_match_source_constants(self):
        budgets = VOICE_LATENCY_BUDGETS_MS
        self.assertEqual(budgets["wake_poll"], WAKE_POLL_S * 1000.0)
        self.assertEqual(
            budgets["mic_chunk"],
            config.chunk_size / config.sample_rate_in * 1000.0)
        self.assertEqual(
            budgets["endpoint_trailing_silence"],
            VAD_TRAILING_SILENCE_S * 1000.0)
        self.assertEqual(
            budgets["endpoint_short_utterance_silence"],
            _SHORT_UTTERANCE_SILENCE_S * 1000.0)
        self.assertEqual(budgets["barge_in_sustain"], BARGE_IN_SUSTAIN_MS)
        self.assertEqual(
            budgets["post_playback_guard"], POST_PLAYBACK_GUARD_MS)
        self.assertEqual(budgets["filler_gap"], FILLER_GAP_S * 1000.0)
        self.assertEqual(budgets["filler_tick"], FILLER_TICK_S * 1000.0)
        self.assertEqual(budgets["first_sound"], FIRST_SOUND_BUDGET_MS)
        self.assertEqual(budgets["play_hold_poll"], PLAY_HOLD_POLL_S * 1000.0)

    def test_derived_worst_case_floors(self):
        budgets = VOICE_LATENCY_BUDGETS_MS
        self.assertLessEqual(
            budgets["wake_poll"] + budgets["mic_chunk"], 130.0)
        self.assertLessEqual(
            budgets["filler_gap"] + budgets["filler_tick"], 700.0)
        self.assertGreater(
            budgets["filler_gap"], budgets["first_sound"])
        chunks = math.ceil(
            budgets["barge_in_sustain"] / budgets["mic_chunk"])
        self.assertEqual(chunks, 3)
        self.assertLessEqual(chunks * budgets["mic_chunk"], 200.0)
        self.assertGreater(VAD_MIN_SPEECH_S, 0)
        self.assertGreater(MAX_UTTERANCE_S, VAD_TRAILING_SILENCE_S)


class TurnLatencyHonestyTests(unittest.TestCase):
    def test_voice_after_first_audio_does_not_move_stamp(self):
        turn = TurnLatency(clock=lambda: 0.0)
        turn.note_voice(at=10.0)
        turn.note_first_audio(at=10.4)
        turn.note_voice(at=11.0)
        summary = turn.summary()
        self.assertAlmostEqual(summary["first_sound_ms"], 400.0)
        self.assertTrue(summary["within_budget"])

    def test_straggler_audio_after_finalize_opens_no_phantom(self):
        turn = TurnLatency(clock=lambda: 0.0)
        turn.note_voice(at=1.0)
        turn.note_first_audio(at=1.3)
        self.assertIsNotNone(turn.note_turn_complete(at=2.0))
        turn.note_first_audio(at=5.0)
        self.assertFalse(turn.audio_seen)
        turn.note_voice(at=6.0)
        turn.note_first_audio(at=6.45)
        self.assertAlmostEqual(turn.summary()["first_sound_ms"], 450.0)

    def test_events_after_finalize_are_ignored(self):
        turn = TurnLatency(clock=lambda: 0.0)
        turn.note_voice(at=1.0)
        turn.note_turn_complete(at=2.0)
        turn.note_tool_batch_start(at=3.0)
        turn.note_filler("On it.")
        turn.note_interrupted()
        turn.note_voice(at=4.0)
        summary = turn.summary()
        self.assertIsNone(summary["tool_wait_ms"])
        self.assertIsNone(summary["filler"])
        self.assertFalse(summary["interrupted"])

    def test_out_of_order_and_broken_stamps_read_unknown(self):
        turn = TurnLatency(clock=lambda: 0.0)
        turn.note_voice(at=10.0)
        turn.note_first_audio(at=9.0)
        summary = turn.summary()
        self.assertIsNone(summary["first_sound_ms"])
        self.assertIsNone(summary["within_budget"])
        turn2 = TurnLatency(clock=lambda: 0.0)
        turn2.note_voice(at=float("nan"))
        turn2.note_first_audio(at=float("inf"))
        self.assertFalse(turn2.audio_seen)
        self.assertIsNone(turn2.summary()["first_sound_ms"])


class StageTimerValidationTests(unittest.TestCase):
    def test_broken_durations_and_counts_refused(self):
        timer = TurnStageTimer(clock=lambda: 100.0)
        timer.add("chat_ms", float("nan"))
        timer.add("stt_ms", float("inf"))
        timer.add("tools_ms", -5.0)
        timer.add("route_ms", True)
        timer.add("memory_ms", 12.5)
        timer.count("tool_calls", -3)
        timer.count("chat_rounds", True)
        timer.count("tool_calls", 2)
        summary = timer.finish()
        self.assertEqual(summary["durations"], {"memory_ms": 12.5})
        self.assertEqual(summary["counts"], {"tool_calls": 2})
        line = format_turn_summary(summary, "x")
        self.assertNotIn("nan", line)
        self.assertNotIn("inf", line)

    def test_format_foreign_broken_summary_as_na(self):
        line = format_turn_summary(
            {"total_ms": float("nan"),
             "durations": {"stt_ms": float("inf"), "chat_ms": -1.0},
             "counts": {}, "reply_ready_ms": None,
             "completed": False}, "x")
        self.assertIn("total n/a", line)
        self.assertIn("stt n/a", line)
        self.assertIn("chat n/a", line)

    def test_clock_regression_clamps_to_zero(self):
        readings = iter([100.0, 90.0, 80.0])
        timer = TurnStageTimer(clock=lambda: next(readings))
        timer.mark("reply_ready")
        summary = timer.finish()
        self.assertEqual(summary["reply_ready_ms"], 0.0)
        self.assertEqual(summary["total_ms"], 0.0)


class DistributionValidationTests(unittest.TestCase):
    def test_non_finite_and_bool_values_filtered(self):
        out = distribution_summary(
            [1.0, float("nan"), float("inf"), True, 3.0], 2.0)
        self.assertEqual(out["n"], 2)
        self.assertEqual(out["worst"], 3.0)
        self.assertTrue(math.isfinite(out["p50"]))
        empty = distribution_summary([float("nan"), False], 1.0)
        self.assertEqual(empty["n"], 0)
        self.assertIsNone(empty["p50"])

    def test_classify_broken_reaction_is_unverified(self):
        window = {"earliest_ms": 10, "latest_ms": 100}
        self.assertEqual(
            classify_attempt(float("nan"), window, True), "unverified")
        self.assertEqual(
            classify_attempt(float("inf"), window, True), "unverified")
        self.assertEqual(
            classify_attempt(50, {"earliest_ms": float("nan")}, True),
            "hit")
        self.assertEqual(classify_attempt(5, window, True), "early")
        self.assertEqual(classify_attempt(500, window, True), "late")

    def test_ledger_worst_and_maxlen(self):
        ledger = LatencyLedger(maxlen=0)
        ledger.add({"first_sound_ms": float("nan"),
                    "within_budget": False})
        ledger.add({"first_sound_ms": 900.0, "within_budget": False})
        self.assertEqual(len(ledger.recent()), 1)
        self.assertEqual(ledger.worst_first_sound_ms(), 900.0)


class _FakeAudioManager:
    def __init__(self):
        self.is_muted = False
        self.playback_paused = False
        self.is_playing = False
        self.enqueued = []
        self.skips = 0

    def enqueue_playback(self, pcm):
        self.enqueued.append(pcm)
        return 1

    def begin_sentence(self, *args):
        pass

    def skip_current_sentence(self):
        self.skips += 1


class FillerTimingTests(unittest.TestCase):
    def _bridge(self, **kw):
        am = _FakeAudioManager()
        render = kw.pop("render", None) or (lambda text: b"\x01\x00" * 10)
        bridge = FillerBridge(am, render=render, clock=lambda: 0.0, **kw)
        return bridge, am

    def test_cough_after_filler_earns_no_second_filler(self):
        async def run():
            bridge, am = self._bridge()
            bridge.note_voice(at=0.0)
            self.assertIsNotNone(await bridge.tick(now=0.61))
            bridge.note_voice(at=1.0)
            self.assertFalse(bridge.due(now=1.61))
            self.assertIsNone(await bridge.tick(now=1.61))
            self.assertEqual(len(am.enqueued), 1)
        asyncio.run(run())

    def test_voice_during_model_audio_does_not_arm(self):
        async def run():
            bridge, am = self._bridge()
            bridge.note_voice(at=0.0)
            bridge.note_model_audio(at=0.3)
            bridge.note_voice(at=0.4)
            self.assertFalse(bridge.due(now=2.0))
            self.assertIsNone(await bridge.tick(now=2.0))
            self.assertEqual(am.enqueued, [])
        asyncio.run(run())

    def test_voice_during_tool_wait_keeps_tool_clock(self):
        bridge, _am = self._bridge()
        bridge.note_voice(at=0.0)
        bridge.arm_tools(at=0.2)
        bridge.note_voice(at=0.5)
        self.assertFalse(bridge.due(now=0.81))
        self.assertFalse(bridge.due(now=1.09))
        self.assertTrue(bridge.due(now=1.11))

    def test_broken_gap_degrades_to_default(self):
        for gap in (float("nan"), float("inf"), -5.0, 0.0, "soon"):
            bridge, _am = self._bridge(gap_s=gap)
            bridge.note_voice(at=0.0)
            self.assertFalse(bridge.due(now=0.0))
            self.assertFalse(bridge.due(now=FILLER_GAP_S - 0.01))
            self.assertTrue(bridge.due(now=FILLER_GAP_S))

    def test_rotation_cycles_all_phrases(self):
        async def run():
            bridge, _am = self._bridge()
            spoken = []
            for index in range(6):
                bridge.reset()
                bridge.note_voice(at=float(index * 10))
                spoken.append(await bridge.tick(now=index * 10 + 1.0))
            self.assertEqual(
                spoken, list(FILLER_PHRASES) + list(FILLER_PHRASES))
        asyncio.run(run())

    def test_render_fault_is_not_unavailable_and_retries(self):
        async def run():
            calls = []
            def flaky(text):
                calls.append(text)
                if len(calls) == 1:
                    raise RuntimeError("executor hiccup")
                return b"\x01\x00" * 10
            bridge, am = self._bridge(render=flaky)
            bridge.note_voice(at=0.0)
            self.assertIsNone(await bridge.tick(now=0.61))
            self.assertIsNone(bridge.status()["available"])
            bridge.reset()
            bridge.note_voice(at=2.0)
            self.assertIsNotNone(await bridge.tick(now=2.61))
            self.assertEqual(len(am.enqueued), 1)
        asyncio.run(run())

    def test_state_change_during_render_suppresses_filler(self):
        async def scenario(action):
            gate = threading.Event()
            def render(text):
                gate.wait(5)
                return b"\x01\x00" * 10
            bridge, am = self._bridge(render=render)
            bridge.note_voice(at=0.0)
            task = asyncio.create_task(bridge.tick(now=1.0))
            await asyncio.sleep(0.1)
            action(bridge, am)
            gate.set()
            self.assertIsNone(await task)
            self.assertEqual(am.enqueued, [])
        async def run():
            await scenario(lambda b, am: b.cancel())
            await scenario(lambda b, am: b.note_voice(at=2.0))
            await scenario(lambda b, am: b.note_model_audio(at=2.0))
            await scenario(lambda b, am: b.note_tool_results())
            await scenario(lambda b, am: setattr(am, "is_muted", True))
            await scenario(
                lambda b, am: setattr(am, "playback_paused", True))
            await scenario(lambda b, am: setattr(am, "is_playing", True))
        asyncio.run(run())


def _chunk(rms, samples=1024):
    return np.full(samples, rms, dtype=np.int16).tobytes()


class _MicManager:
    def __init__(self, chunks):
        self.mic_queue = queue.Queue()
        for chunk in chunks:
            self.mic_queue.put(chunk)

    def set_mic_consumer_active(self, value):
        pass


class MicLoopTimingTests(unittest.TestCase):
    def setUp(self):
        self._saved = {
            name: getattr(config, name, None)
            for name in ("barge_in_sustain_ms", "barge_in_guard_ms",
                         "barge_in_factor", "vad_rms_threshold")}
        config.barge_in_sustain_ms = BARGE_IN_SUSTAIN_MS
        config.barge_in_guard_ms = POST_PLAYBACK_GUARD_MS
        config.barge_in_factor = 1.6
        config.vad_rms_threshold = 400

    def tearDown(self):
        for name, value in self._saved.items():
            if value is not None:
                setattr(config, name, value)

    def _drive(self, chunks, speaking_at, pre_roll=None):
        manager = _MicManager(chunks)
        state = {"speaking": False, "index": 0, "utterances": [],
                 "interrupts": [], "running": True}
        original_get = manager.mic_queue.get_nowait
        def get_nowait():
            item = original_get()
            state["speaking"] = speaking_at(state["index"], state)
            state["index"] += 1
            if state["index"] >= len(chunks):
                state["running"] = False
            return item
        manager.mic_queue.get_nowait = get_nowait
        async def on_utterance(pcm, trailing_silence_s=0.0):
            state["utterances"].append((pcm, trailing_silence_s))
        def interrupt():
            state["interrupts"].append(state["index"])
        asyncio.run(run_mic_loop(
            manager,
            running=lambda: state["running"],
            is_speaking=lambda: state["speaking"],
            set_speaking=lambda v: state.__setitem__("speaking", v),
            interrupt_playback=interrupt,
            on_utterance=on_utterance,
            pre_roll=pre_roll))
        return state

    def test_barge_in_cuts_on_third_loud_chunk(self):
        state = self._drive(
            [_chunk(2000)] * 3 + [_chunk(1000)] * 6 + [_chunk(10)] * 20,
            lambda i, s: i < 3 or s["speaking"] and not s["interrupts"])
        self.assertEqual(state["interrupts"], [3])

    def test_endpoint_trailing_silence_budget(self):
        state = self._drive(
            [_chunk(1000)] * 6 + [_chunk(10)] * 20,
            lambda i, s: False)
        self.assertEqual(len(state["utterances"]), 1)
        trailing = state["utterances"][0][1]
        self.assertGreaterEqual(trailing, VAD_TRAILING_SILENCE_S)
        self.assertLess(trailing, VAD_TRAILING_SILENCE_S + 0.064)

    def test_short_word_trailing_silence_budget(self):
        state = self._drive(
            [_chunk(1000, 512)] * 2 + [_chunk(10)] * 40,
            lambda i, s: False)
        self.assertEqual(len(state["utterances"]), 1)
        trailing = state["utterances"][0][1]
        self.assertGreaterEqual(trailing, _SHORT_UTTERANCE_SILENCE_S)
        self.assertLess(trailing, _SHORT_UTTERANCE_SILENCE_S + 0.064)

    def test_pre_roll_after_reply_is_fresh_not_stale(self):
        calls = []
        def before_onset(manager, chunk):
            calls.append("before")
            return _chunk(777, 4800)
        def ring(manager):
            calls.append("ring")
            return _chunk(555, 4800)
        chunks = ([_chunk(10)] * 3 + [_chunk(10)] * 6
                  + [_chunk(1000)] * 10 + [_chunk(10)] * 20)
        state = self._drive(
            chunks, lambda i, s: 3 <= i < 9,
            pre_roll=(before_onset, ring))
        self.assertEqual(len(state["utterances"]), 1)
        pcm = state["utterances"][0][0]
        self.assertTrue(pcm.startswith(_chunk(777, 8)))
        self.assertNotIn(_chunk(555, 8), pcm)
        self.assertIn("before", calls)


if __name__ == "__main__":
    unittest.main()
