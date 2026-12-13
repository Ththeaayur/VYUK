from __future__ import annotations

import asyncio
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.brain import brain_session_core as bsc
from core.brain.brain import BrainSession
from core.brain.cloud_failure import cap_hit_message
from core.cost_ledger import POOL_CALLERS, CostLedger
from core.provider_identity import Engine


class CapGateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = pathlib.Path(self._tmp.name) / "ledger.sqlite3"

    def ledger(self, budget=50):
        return CostLedger(db_path=self.path,
                          daily_cloud_request_budget=budget)

    def test_byok_rows_do_not_count_and_pool_rows_do(self):
        ledger = self.ledger()
        for _ in range(3):
            ledger.record_turn("cloud_text", "gpt-6-luna", 10, 5)
            ledger.record_turn("cloud_text", "llama-3.1-8b-instant",
                               10, 5)
        self.assertEqual(ledger.cloud_requests_day(), 0)
        ledger.record_turn("live", "gemini-3.8-live", 10, 5)
        ledger.record_turn("cloud_text", "gemini-3.8-live", 10, 5)
        self.assertEqual(ledger.cloud_requests_day(), 2)

    def test_every_discrete_pool_caller_is_counted_with_attribution(self):
        ledger = self.ledger()
        discrete = [c for c in POOL_CALLERS
                    if c not in ("live", "cloud_text")]
        self.assertEqual(
            discrete,
            ["prompt_tune", "audio_localise", "media_chat",
             "translations", "sip_transcription", "vision",
             "session_summary"])
        for caller in discrete:
            verdict = ledger.pool_call_gate(caller)
            self.assertTrue(verdict["allowed"], caller)
        self.assertEqual(ledger.cloud_requests_day(), len(discrete))
        breakdown = ledger.pool_calls_day()
        for caller in discrete:
            self.assertEqual(breakdown["gemini:" + caller], 1)

    def test_gate_refuses_at_cap_with_next_step(self):
        ledger = self.ledger(budget=1)
        self.assertTrue(ledger.pool_call_gate("vision")["allowed"])
        verdict = ledger.pool_call_gate("prompt_tune")
        self.assertFalse(verdict["allowed"])
        self.assertIn("1 of your 1 cloud turns", verdict["warning"])
        self.assertIn("on-device brain keeps working",
                      verdict["warning"])
        self.assertIn("own provider key", verdict["warning"])
        self.assertIn("midnight Pacific", verdict["warning"])
        self.assertEqual(ledger.cloud_requests_day(), 1)

    def test_private_live_turn_counts_aggregate_only(self):
        ledger = self.ledger()
        with mock.patch("core.private_mode.private_mode_on",
                        return_value=True):
            row = ledger.record_turn("live", "gemini-3.8-live", 10, 5)
            byok_row = ledger.record_turn(
                "cloud_text", "gpt-6-luna", 10, 5)
            pool_row = ledger.record_turn(
                "cloud_text", "gemini-3.5-flash-lite", 10, 5)
            local_row = ledger.record_turn(
                "local", "gemma-4-e4b", 10, 5)
        self.assertEqual(row, 0)
        self.assertEqual(byok_row, 0)
        self.assertEqual(pool_row, 0)
        self.assertEqual(local_row, 0)
        self.assertEqual(ledger.recent_turns(), [])
        self.assertEqual(ledger.cloud_requests_day(), 2)
        self.assertEqual(ledger.pool_calls_day(),
                         {"gemini:live": 1, "gemini:cloud_text": 1})

    def test_env_is_developer_only_and_persisted_setting_wins(self):
        with mock.patch.dict(
                os.environ,
                {"VYUK_DAILY_CLOUD_REQUEST_BUDGET": "9"}):
            self.assertEqual(
                CostLedger(db_path=self.path)
                .daily_cloud_request_budget, 9)
            ledger = CostLedger(db_path=self.path)
            self.assertEqual(
                ledger.set_daily_cloud_request_budget(7), 7)
            self.assertEqual(
                CostLedger(db_path=self.path)
                .daily_cloud_request_budget, 7)

    def test_cap_message_is_ascii_with_next_step(self):
        message = cap_hit_message(50, 50)
        message.encode("ascii")
        self.assertIn("50 of your 50", message)
        self.assertIn("Settings > Advanced", message)

    def test_pool_call_sites_route_through_gate(self):
        sites = {
            "core/prompt_tune.py": "pool_call_gate(caller)",
            "core/voice_agent.py": 'pool_call_gate("sip_transcription")',
            "core/click_anywhere_tool.py": 'pool_call_gate("vision")',
            "core/brain/brain_session_core.py":
                'pool_call_gate("session_summary")',
            "core/memory/session_summary.py":
                'pool_call_gate("session_summary")',
            "core/audio_localise.py": 'caller="audio_localise"',
            "core/media_chat.py": 'caller="media_chat"',
            "core/translations.py": 'caller="translations"',
        }
        for rel, needle in sites.items():
            self.assertIn(needle, (ROOT / rel).read_text(), rel)

    def test_byok_card_discloses_exemption(self):
        text = (ROOT / "gui/window_settings_advbrain.py").read_text()
        self.assertIn("another provider below is not", text)
        self.assertIn("counted against the shared free Gemini", text)
        self.assertIn("50 cloud turns a day", text)
        self.assertIn("own limits", text)
        self.assertIn("Gemini itself runs on your Google", text)
        self.assertIn("its turns do count", text)


class _FakeInner:
    is_connected = True
    engine = Engine.LOCAL
    connected_model = None

    def __init__(self):
        self.started = False

    def stop(self):
        pass

    def release_model(self):
        pass

    async def send_text(self, text):
        pass

    async def start(self, audio_manager):
        self.started = True


class BrainStartTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = pathlib.Path(self._tmp.name) / "ledger.sqlite3"
        self.emitted = []

    def run_start(self, provider, can_serve, budget=10, seed=0):
        from core.config import config
        ledger = CostLedger(db_path=self.path,
                            daily_cloud_request_budget=budget)
        for _ in range(seed):
            ledger.record_turn("live", "gemini-3.8-live", 10, 5)
        local = _FakeInner()
        proxy = BrainSession()
        proxy._cost_ledger_factory = lambda: ledger
        proxy._quota_state_path = (
            pathlib.Path(self._tmp.name) / "quota.json")
        proxy.on_status_change = self.emitted.append
        proxy._start_companion = lambda: None
        proxy._build_local_inner = lambda: local
        attempts = []

        async def fake_cloud(inner, audio_manager):
            attempts.append(inner)

        proxy._start_cloud = fake_cloud
        saved = (config.brain_engine, config.cloud_provider)
        try:
            config.brain_engine = "gemini"
            config.cloud_provider = provider
            with mock.patch.object(
                    bsc, "can_serve_configured",
                    lambda eng: {"ok": can_serve, "reason": "x"}):
                asyncio.run(proxy.start(None))
        finally:
            config.brain_engine, config.cloud_provider = saved
        return proxy, local, attempts

    def test_byok_start_not_refused_by_shared_cap(self):
        proxy, local, attempts = self.run_start(
            "groq", True, budget=2, seed=2)
        self.assertEqual(len(attempts), 1)
        self.assertFalse(local.started)
        self.assertFalse(any(s.startswith("FALLBACK:")
                             for s in self.emitted))

    def test_no_key_forced_local_is_announced_plainly(self):
        proxy, local, attempts = self.run_start("openai", False)
        self.assertTrue(local.started)
        fallbacks = [s for s in self.emitted
                     if s.startswith("FALLBACK:")]
        self.assertEqual(len(fallbacks), 1)
        self.assertIn("No openai key is saved yet", fallbacks[0])
        self.assertIn("on-device brain is serving", fallbacks[0])
        self.assertIn("Your own model keys", fallbacks[0])


class PickWarningTests(unittest.TestCase):
    def test_pick_without_key_warns_at_pick_time(self):
        facade = types.ModuleType("voice_assistant.core.gui_facade")
        facade._provider_key_source = lambda provider: "missing"
        facade.save_env_setting = lambda *args: None
        facade.config = types.SimpleNamespace(cloud_provider="gemini")
        saved = {name: sys.modules.get(name) for name in (
            "voice_assistant", "voice_assistant.core",
            "voice_assistant.core.gui_facade",
            "gui.window_brain_cloud")}
        pkg = types.ModuleType("voice_assistant")
        core_pkg = types.ModuleType("voice_assistant.core")
        sys.modules["voice_assistant"] = pkg
        sys.modules["voice_assistant.core"] = core_pkg
        sys.modules["voice_assistant.core.gui_facade"] = facade
        sys.modules.pop("gui.window_brain_cloud", None)
        try:
            from gui.window_brain_cloud import BrainCloudMixin
            mixin = BrainCloudMixin.__new__(BrainCloudMixin)
            notes = []
            mixin._cloud_provider = lambda: "openai"
            mixin._byok_display = lambda provider: "OpenAI"
            mixin._notify = notes.append
            mixin._sync_cloud_provider = lambda: None
            mixin._refresh_settings_summary = lambda: None
            mixin._refresh_brain_truth = lambda: None
            mixin._apply_idle_listening_text = lambda: None
            BrainCloudMixin._on_cloud_provider_changed(mixin)
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module
        self.assertEqual(len(notes), 1)
        self.assertIn("No OpenAI key is saved yet", notes[0])
        self.assertIn("on-device brain", notes[0])
        self.assertIn("not counted against the shared", notes[0])


if __name__ == "__main__":
    unittest.main()
