import asyncio
import sys
import types as _types_mod
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TREE_ROOT = Path(__file__).resolve().parent.parent
if str(TREE_ROOT) not in sys.path:
    sys.path.insert(0, str(TREE_ROOT))

import numpy as np

try:
    import sounddevice
except Exception:
    sys.modules["sounddevice"] = _types_mod.ModuleType("sounddevice")

from core.aec import REFERENCE_TAIL_SECONDS, RenderReferenceAEC
from core.brain.brain import BrainSession
from core.memory.memory import memory_store
from core.voice import local_assets_whisper as whisper_mod
from core.voice.audio import AudioManager
from core.voice.cloud_text_client import GroqSession
from core.voice.lite_client_session import LiteLiveSession
from core.voice.live_client import GeminiLiveSession


def _pcm16(samples):
    return np.clip(np.asarray(samples, dtype=np.float32) * 32768.0,
                   -32768.0, 32767.0).astype(np.int16).tobytes()


class TestWhisperAutoTier(unittest.TestCase):
    def _effective(self, ram_gb, snapshot, tier_pick="auto", explicit=None):
        def fake_snapshot(model_name=None):
            return snapshot.get(model_name or "small")

        with mock.patch.object(whisper_mod, "total_ram_gb",
                               return_value=ram_gb), \
                mock.patch.object(whisper_mod, "explicit_whisper_model",
                                  return_value=explicit), \
                mock.patch.object(whisper_mod, "whisper_snapshot_path",
                                  side_effect=fake_snapshot), \
                mock.patch.object(whisper_mod.config, "whisper_tier",
                                  tier_pick):
            return whisper_mod.effective_whisper_model()

    def test_auto_16gb_without_local_turbo_selects_bundled_small(self):
        result = self._effective(
            32.0, {"small": Path("assets/whisper"), "large-v3-turbo": None})
        self.assertEqual(result["model"], "small")
        self.assertEqual(result["tier"], "small")
        self.assertEqual(result["source"], "auto")

    def test_auto_16gb_with_local_turbo_selects_turbo(self):
        result = self._effective(
            32.0, {"small": Path("assets/whisper"),
                   "large-v3-turbo": Path("cache/whisper-turbo")})
        self.assertEqual(result["model"], "large-v3-turbo")
        self.assertEqual(result["tier"], "turbo")
        self.assertEqual(result["source"], "auto")

    def test_explicit_turbo_tier_pick_unchanged_without_local_turbo(self):
        result = self._effective(
            32.0, {"small": Path("assets/whisper"), "large-v3-turbo": None},
            tier_pick="turbo")
        self.assertEqual(result["model"], "large-v3-turbo")
        self.assertEqual(result["source"], "your pick")

    def test_explicit_turbo_model_pick_unchanged_without_local_turbo(self):
        result = self._effective(
            8.0, {"small": Path("assets/whisper"), "large-v3-turbo": None},
            explicit="large-v3-turbo")
        self.assertEqual(result["model"], "large-v3-turbo")
        self.assertEqual(result["source"], "your pick")

    def test_auto_below_16gb_stays_small_even_with_local_turbo(self):
        result = self._effective(
            8.0, {"small": Path("assets/whisper"),
                  "large-v3-turbo": Path("cache/whisper-turbo")})
        self.assertEqual(result["model"], "small")

    def test_first_run_ears_ready_offline_on_16gb(self):
        def fake_snapshot(model_name=None):
            if model_name == "large-v3-turbo":
                return None
            return Path("assets/whisper")

        with mock.patch.object(whisper_mod, "total_ram_gb",
                               return_value=32.0), \
                mock.patch.object(whisper_mod, "explicit_whisper_model",
                                  return_value=None), \
                mock.patch.object(whisper_mod, "whisper_snapshot_path",
                                  side_effect=fake_snapshot), \
                mock.patch.object(whisper_mod.config, "whisper_tier",
                                  "auto"):
            self.assertEqual(
                whisper_mod.effective_whisper_model_name(), "small")
            self.assertTrue(whisper_mod.whisper_ready())


class TestAecReferenceAgeing(unittest.TestCase):
    def _fed_aec(self):
        clock = [100.0]
        aec = RenderReferenceAEC(clock=lambda: clock[0])
        t = np.arange(24000) / 24000.0
        render = (0.4 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        self.assertTrue(aec.feed_render(_pcm16(render)))
        mic = _pcm16((0.3 * np.sin(
            2 * np.pi * 440 * np.arange(1024) / 16000.0)).astype(np.float32))
        return aec, clock, mic

    def test_cleans_while_playback_reference_is_fresh(self):
        aec, clock, mic = self._fed_aec()
        self.assertTrue(aec.has_reference())
        clean, report = aec.process_mic(mic)
        self.assertTrue(report["reference_fresh"])
        self.assertEqual(clean.size, 1024)
        clock[0] += 0.5
        self.assertTrue(aec.has_reference())

    def test_passes_through_untouched_when_reference_is_stale(self):
        aec, clock, mic = self._fed_aec()
        clock[0] += 1.0 + REFERENCE_TAIL_SECONDS + 60.0
        self.assertFalse(aec.has_reference())
        clean, report = aec.process_mic(mic)
        self.assertFalse(report["reference_fresh"])
        expected = (np.frombuffer(mic, dtype=np.int16).astype(np.float32)
                    / 32768.0)
        self.assertTrue(np.array_equal(clean, expected))
        self.assertEqual(aec.status()["reference_ring_samples"], 0)
        self.assertFalse(aec.status()["reference_fresh"])

    def test_expire_reference_passes_through_immediately(self):
        aec, clock, mic = self._fed_aec()
        aec.expire_reference()
        self.assertFalse(aec.has_reference())
        clean, report = aec.process_mic(mic)
        self.assertFalse(report["reference_fresh"])
        expected = (np.frombuffer(mic, dtype=np.int16).astype(np.float32)
                    / 32768.0)
        self.assertTrue(np.array_equal(clean, expected))

    def test_feed_after_stale_starts_a_fresh_reference(self):
        aec, clock, mic = self._fed_aec()
        clock[0] += 120.0
        t = np.arange(24000) / 24000.0
        render = (0.4 * np.sin(2 * np.pi * 330 * t)).astype(np.float32)
        self.assertTrue(aec.feed_render(_pcm16(render)))
        self.assertTrue(aec.has_reference())
        self.assertEqual(aec.status()["reference_ring_samples"], 16000)

    def test_audio_manager_interrupt_expires_reference(self):
        manager = AudioManager()
        t = np.arange(24000) / 24000.0
        render = (0.4 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        accepted, _engine = manager.tap_render_reference(_pcm16(render))
        self.assertTrue(accepted)
        self.assertTrue(manager._aec.has_reference())
        manager.interrupt_playback()
        self.assertFalse(manager._aec.has_reference())
        chunk = _pcm16(np.full(1024, 0.2, dtype=np.float32))
        self.assertEqual(manager.clean_mic_chunk(chunk), chunk)

    def test_pause_and_skip_expire_reference(self):
        manager = AudioManager()
        t = np.arange(24000) / 24000.0
        render = (0.4 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
        manager.tap_render_reference(_pcm16(render))
        self.assertTrue(manager._aec.has_reference())
        manager.set_playback_paused(True)
        self.assertFalse(manager._aec.has_reference())
        manager.set_playback_paused(False)
        manager.tap_render_reference(_pcm16(render))
        self.assertTrue(manager._aec.has_reference())
        manager.enqueue_playback(_pcm16(render))
        manager.begin_sentence(1, 0, 1, "hello")
        self.assertTrue(manager.skip_current_sentence())
        self.assertFalse(manager._aec.has_reference())


class _FakeManager:
    def __init__(self):
        self.interrupts = 0

    def interrupt_playback(self):
        self.interrupts += 1


class TestTypedStopEverywhere(unittest.TestCase):
    def setUp(self):
        self._log_patch = mock.patch.object(
            memory_store, "log_message", return_value=None)
        self._log_patch.start()
        self.addCleanup(self._log_patch.stop)

    def test_typed_stop_on_live_never_reaches_the_model(self):
        async def run():
            inner = GeminiLiveSession()
            inner.is_connected = True
            sent = []

            async def send_client_content(turns=None, turn_complete=None):
                sent.append(turns)

            inner._session = SimpleNamespace(
                send_client_content=send_client_content)
            manager = _FakeManager()
            inner._filler_bridge = SimpleNamespace(audio_manager=manager)
            statuses = []
            inner.on_status_change = statuses.append
            proxy = BrainSession()
            proxy._inner = inner
            transcript = []
            proxy.on_transcript = (
                lambda role, text: transcript.append((role, text)))
            result = await proxy.send_text("stop")
            return result, sent, manager, statuses, transcript, inner

        result, sent, manager, statuses, transcript, inner = asyncio.run(run())
        self.assertEqual(result, {"status": "accepted"})
        self.assertEqual(sent, [])
        self.assertTrue(inner._reply_stop_requested)
        self.assertEqual(manager.interrupts, 1)
        self.assertEqual(transcript,
                         [("user", "stop"), ("assistant", "Stopped.")])
        self.assertEqual(statuses, ["LISTENING"])

    def test_typed_stop_on_cloud_text_never_reaches_the_model(self):
        async def run():
            inner = GroqSession()
            inner.is_connected = True
            inner._running = True
            manager = _FakeManager()
            inner._audio_manager = manager
            brain_turns = []

            async def fake_brain_turn(text):
                brain_turns.append(text)

            inner._brain_turn = fake_brain_turn
            spoken = []

            async def fake_speak(text):
                spoken.append(text)

            inner._speak = fake_speak
            statuses = []
            inner.on_status_change = statuses.append
            proxy = BrainSession()
            proxy._inner = inner
            transcript = []
            proxy.on_transcript = (
                lambda role, text: transcript.append((role, text)))
            inner.on_transcript = proxy.on_transcript

            async def sleeper():
                await asyncio.sleep(60)

            turn_task = asyncio.create_task(sleeper())
            inner._turn_tasks.add(turn_task)
            result = await proxy.send_text("vyuk, stop")
            await asyncio.sleep(0.05)
            return (result, brain_turns, spoken, manager, statuses,
                    transcript, turn_task)

        (result, brain_turns, spoken, manager, statuses,
         transcript, turn_task) = asyncio.run(run())
        self.assertEqual(result, {"status": "accepted"})
        self.assertEqual(brain_turns, [])
        self.assertTrue(turn_task.cancelled())
        self.assertEqual(manager.interrupts, 1)
        self.assertEqual(spoken, ["Stopped."])
        self.assertEqual(transcript,
                         [("user", "vyuk, stop"),
                          ("assistant", "Stopped.")])
        self.assertEqual(statuses, ["LISTENING"])

    def test_non_cancel_text_still_delegates_to_the_inner(self):
        async def run():
            sent = []

            class FakeInner:
                is_connected = True

                async def send_text(self, text):
                    sent.append(text)
                    return {"status": "accepted"}

            proxy = BrainSession()
            proxy._inner = FakeInner()
            result = await proxy.send_text("stop the music")
            return result, sent

        result, sent = asyncio.run(run())
        self.assertEqual(result, {"status": "accepted"})
        self.assertEqual(sent, ["stop the music"])


class TestLiteStop(unittest.TestCase):
    def test_stop_cancels_turn_tasks_and_stops_playback(self):
        async def run():
            session = LiteLiveSession()
            manager = _FakeManager()
            session._audio_manager = manager
            helper = SimpleNamespace(
                _running=True, _speaking=True, interrupts=0)

            def interrupt():
                helper.interrupts += 1

            helper._interrupt_playback = interrupt
            session._speech_helper = helper
            session._speaking = True
            session._loop = asyncio.get_running_loop()
            session._stop_event = asyncio.Event()

            async def sleeper():
                await asyncio.sleep(60)

            turn_task = asyncio.create_task(sleeper())
            session._turn_tasks.add(turn_task)
            session._watcher_task = asyncio.create_task(sleeper())
            session._mic_task = asyncio.create_task(sleeper())
            session.stop()
            await asyncio.sleep(0.05)
            return session, manager, helper, turn_task

        session, manager, helper, turn_task = asyncio.run(run())
        self.assertTrue(turn_task.cancelled())
        self.assertTrue(session._watcher_task.cancelled())
        self.assertTrue(session._mic_task.cancelled())
        self.assertEqual(helper.interrupts, 1)
        self.assertEqual(manager.interrupts, 1)
        self.assertFalse(session._speaking)
        self.assertFalse(helper._running)
        self.assertFalse(helper._speaking)
        self.assertTrue(session._stop_event.is_set())


class TestWhisperSnapshotLoadSites(unittest.TestCase):
    def _fake_faster_whisper(self, seen):
        fake = _types_mod.ModuleType("faster_whisper")

        class _Model:
            def __init__(self, arg, device=None, compute_type=None):
                seen.append(arg)

            def transcribe(self, audio, **kwargs):
                seg = SimpleNamespace(start=0.0, end=1.0, text="hi")
                return [seg], None

        fake.WhisperModel = _Model
        return fake

    def test_audio_localise_loads_snapshot_not_bare_name(self):
        import core.audio_localise as localise
        from core.voice import local_assets

        seen = []
        fake = self._fake_faster_whisper(seen)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(
                    local_assets, "whisper_model_arg",
                    return_value="/assets/whisper") as resolve:
            segments, err = localise._stt_transcribe(
                np.zeros(16000, dtype=np.float32), "en")
        self.assertIsNone(err)
        self.assertEqual(seen, ["/assets/whisper"])
        resolve.assert_called_once_with("small")
        self.assertEqual(segments[0]["text"], "hi")

    def test_senses_check_never_downloads(self):
        import core.skills_senses_checks as checks
        from core.voice import local_assets

        seen = []
        fake = self._fake_faster_whisper(seen)
        samples = np.zeros(16000, dtype=np.int16)
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(local_assets, "whisper_ready",
                                  return_value=True), \
                mock.patch.object(local_assets,
                                  "whisper_snapshot_path",
                                  return_value=None):
            self.assertIsNone(checks._transcribe(samples, 16000))
        self.assertEqual(seen, [])
        with mock.patch.dict(sys.modules, {"faster_whisper": fake}), \
                mock.patch.object(local_assets, "whisper_ready",
                                  return_value=True), \
                mock.patch.object(local_assets,
                                  "whisper_snapshot_path",
                                  return_value=Path("/assets/whisper")):
            self.assertEqual(
                checks._transcribe(samples, 16000), "hi")
        self.assertEqual(seen, ["/assets/whisper"])


if __name__ == "__main__":
    unittest.main()
