import asyncio
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.brain.brain import BrainSession
from core.config import config
from core.provider_identity import Engine
from core.voice import local_assets_model as lam
from core.voice import local_client_ollama as ollama_mod
from core.voice.local_client import LocalLiveSession
from core.voice.local_client_lifecycle import _brain_failure_line


class CompanionCloudGateTests(unittest.TestCase):
    def _session(self, engine, requested=None, frozen=False):
        session = BrainSession()
        session._engine = engine
        session._requested_provider = requested
        session._frozen_override = frozen
        holder = mock.Mock()
        holder.pair = ("groq-leg", "local-leg")
        holder.missing_legs.return_value = []
        session._companion_holder = holder
        return session

    def test_local_primary_gets_no_cloud_pair(self):
        session = self._session(Engine.LOCAL, Engine.LOCAL)
        self.assertIsNone(session.companion_pair())
        self.assertIn("on-device", session.companion_missing_legs()[0])

    def test_fallback_to_local_gets_no_cloud_pair(self):
        session = self._session(Engine.LOCAL, Engine.GEMINI)
        self.assertIsNone(session.companion_pair())

    def test_frozen_brain_gets_no_cloud_pair(self):
        session = self._session(Engine.GEMINI, Engine.GEMINI, frozen=True)
        self.assertIsNone(session.companion_pair())

    def test_cloud_primary_keeps_pair(self):
        session = self._session(Engine.GEMINI, Engine.GEMINI)
        self.assertEqual(session.companion_pair(),
                         ("groq-leg", "local-leg"))

    def test_local_primary_never_starts_holder(self):
        session = BrainSession()
        session._engine = Engine.LOCAL
        session._requested_provider = Engine.LOCAL
        session._companion_holder = None
        session._start_companion()
        self.assertIsNone(session._companion_holder)

    def test_tail_gate_blocks_config_local(self):
        from core.brain import task_coordinator_tail as tail
        with mock.patch.object(config, "brain_engine", "local"):
            self.assertIsNone(tail._companion_second_opinion_brains())

    def test_tail_gate_blocks_frozen(self):
        from core.brain import task_coordinator_tail as tail
        from core.funnel import kill_chain
        with mock.patch.object(config, "brain_engine", "gemini"), \
                mock.patch.object(kill_chain, "brain_frozen",
                                  return_value=True):
            self.assertIsNone(tail._companion_second_opinion_brains())


class ByokStatusTests(unittest.TestCase):
    def test_byok_fallback_active_reported(self):
        session = BrainSession()
        session._requested_provider = Engine.OPENAI
        session._engine = Engine.LOCAL
        session._fallback_reason = "rate limit"
        status = session.provider_status()
        self.assertTrue(status["fallback_active"])
        self.assertTrue(status["differs"])

    def test_byok_readiness_is_cloud_not_on_device(self):
        session = BrainSession()
        inner = mock.Mock()
        inner.is_connected = True
        session._inner = inner
        session._engine = Engine.OPENAI
        with mock.patch.object(BrainSession, "is_connected",
                               new_callable=mock.PropertyMock,
                               return_value=True):
            ready = session.readiness()
        self.assertTrue(ready["model"]["ok"])
        self.assertIn("openai", ready["model"]["detail"])


class OllamaMissingModelTests(unittest.TestCase):
    def _session(self, names):
        session = LocalLiveSession.__new__(LocalLiveSession)
        session.on_status_change = None
        session._fetch_tags = lambda: {
            "models": [{"name": name} for name in names]}
        return session

    def test_missing_model_disclosed_not_claimed(self):
        statuses = []
        session = self._session(["other:latest"])
        session.on_status_change = statuses.append
        self.assertTrue(asyncio.run(session._check_ollama()))
        self.assertTrue(session._ollama_model_missing)
        self.assertEqual(len(statuses), 1)
        self.assertIn("not downloaded yet", statuses[0])
        self.assertIn("ollama pull", statuses[0])

    def test_present_model_not_flagged(self):
        session = self._session([config.ollama_model])
        self.assertTrue(asyncio.run(session._check_ollama()))
        self.assertFalse(session._ollama_model_missing)

    def test_latest_suffix_counts_as_present(self):
        session = self._session([f"{config.ollama_model}:latest"])
        self.assertTrue(asyncio.run(session._check_ollama()))
        self.assertFalse(session._ollama_model_missing)

    def test_readiness_names_missing_model(self):
        session = BrainSession()
        inner = type("Inner", (), {})()
        inner._backend = "ollama"
        inner._ollama_model_missing = True
        inner.voice_ready = True
        session._inner = inner
        session._engine = Engine.LOCAL
        with mock.patch.object(BrainSession, "is_connected",
                               new_callable=mock.PropertyMock,
                               return_value=True):
            ready = session.readiness()
        self.assertFalse(ready["model"]["ok"])
        self.assertIn("not downloaded", ready["model"]["detail"])

    def test_turn_failure_speaks_plain_reply(self):
        session = LocalLiveSession.__new__(LocalLiveSession)
        session._history = []
        session._ollama_model_missing = True
        session._backend = "ollama"
        spoken = []
        transcripts = []
        statuses = []
        session.on_transcript = lambda role, text: transcripts.append(
            (role, text))
        session._notify_status = statuses.append

        async def fake_speak(text):
            spoken.append(text)

        session._speak = fake_speak
        session._ollama_chat = mock.Mock(
            side_effect=RuntimeError("model not found"))
        with mock.patch.object(ollama_mod.memory_store,
                               "log_message"), \
                mock.patch.object(ollama_mod, "note_session_turn"):
            asyncio.run(session._brain_turn_ollama("hello"))
        self.assertEqual(len(spoken), 1)
        self.assertIn("not downloaded yet", spoken[0])
        self.assertIn("ollama pull", spoken[0])
        self.assertEqual(transcripts[0][0], "assistant")
        self.assertNotIn("ERROR", " ".join(statuses))


class CorruptModelTests(unittest.TestCase):
    def _sparse(self, directory, head):
        path = Path(directory) / "model.gguf"
        with open(path, "wb") as handle:
            handle.write(head)
            handle.seek(1_100_000_000)
            handle.write(b"X")
        return path

    def test_corrupt_large_file_is_not_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._sparse(directory, b"NOPE")
            with mock.patch.object(lam, "model_path",
                                   return_value=path):
                self.assertFalse(lam.model_ready())
                self.assertFalse(lam.brain_ready())

    def test_gguf_magic_file_is_ready(self):
        with tempfile.TemporaryDirectory() as directory:
            path = self._sparse(directory, b"GGUF")
            with mock.patch.object(lam, "model_path",
                                   return_value=path):
                self.assertTrue(lam.model_ready())

    def test_failure_line_names_damaged_model(self):
        for error in ("Failed to load model from file: x.gguf",
                      "llama_model_load: error loading model",
                      "GGUF data is corrupt or incomplete",
                      "model file is truncated",
                      "invalid magic number"):
            line = _brain_failure_line(error)
            self.assertIn("damaged", line, error)
            self.assertIn("download", line, error)


class PlanPickerHonestyTests(unittest.TestCase):
    def test_pick_outside_candidates_runs_nothing(self):
        from core.brain import planner
        from core.funnel import toolbox
        session = LocalLiveSession.__new__(LocalLiveSession)
        session._backend = "ollama"
        session.on_transcript = None
        session._ollama_chat = lambda messages, tools: {
            "message": {"content":
                        '{"tool": "invented_tool", "arguments": {}}'}}

        async def no_gate(emit):
            return None

        session._lite_plan_gate = no_gate
        captured = {}

        async def fake_run_plan(plan_id, pick_tool=None, emit=None,
                                verify_expect=None):
            captured["pick"] = pick_tool
            return "halted"

        with mock.patch.object(planner, "run_plan", fake_run_plan), \
                mock.patch.object(toolbox, "rank_tools",
                                  return_value=["real_tool"]):
            result = asyncio.run(session.run_plan("plan-1"))
            picked = asyncio.run(captured["pick"](
                {"text": "do the thing"}, {}))
        self.assertEqual(result, "halted")
        self.assertIsNone(picked)


class OnboardingCopyTests(unittest.TestCase):
    def test_local_card_does_not_overclaim(self):
        source = (ROOT / "gui" / "onboarding_pages.py").read_text(
            encoding="utf-8")
        self.assertNotIn("Nothing you say ever leaves this PC", source)
        self.assertIn("What you say to the brain stays on this PC",
                      source)
        self.assertIn("ones you ask to go online", source)


if __name__ == "__main__":
    unittest.main()
