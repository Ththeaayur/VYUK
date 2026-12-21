"""Session design fixes (2026-12-08 plan): the session must survive
a dead brain, the API-key path must never touch the local brain,
the brain download must ask first, errors must name the broken
piece, and the provider must say what it does.

Fix A tests live here (lazy brain + plain spoken reply); Fixes B–E
add their classes below as they land.
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import threading
import unittest
from datetime import date, timedelta
from pathlib import Path as _Path
from unittest import mock

from core.voice.local_client_lifecycle import (
    _brain_failure_line,
    _cloud_brain_available,
)


class TestBrainFailureLine(unittest.TestCase):
    """Fix A/D: the brain-failure sentence names the broken piece."""

    def test_missing_engine_files(self):
        # The exact failure the owner hit on his PC: the frozen
        # app had no llama_cpp/lib (WinError 3).
        line = _brain_failure_line(
            "[WinError 3] The system cannot find the path specified: "
            "'C:\\Users\\phoen\\AppData\\Local\\Programs\\VYUK\\"
            "_internal\\llama_cpp\\lib'")
        self.assertIn("engine files are missing", line)
        self.assertIn("on-PC brain", line)

    def test_missing_llama_module(self):
        line = _brain_failure_line("No module named 'llama_cpp'")
        self.assertIn("engine files are missing", line)

    def test_missing_model_file(self):
        line = _brain_failure_line(
            "model file not found: data/models/Qwen3-1.7B-Q4_K_M.gguf")
        self.assertIn("model file is not downloaded yet", line)

    def test_unknown_error_stays_honest(self):
        line = _brain_failure_line("CUDA out of memory")
        self.assertTrue(line.startswith("My on-PC brain could not start"))
        self.assertNotIn("Something went wrong", line)

    def test_empty_error(self):
        line = _brain_failure_line("")
        self.assertEqual(line, "My on-PC brain could not start. "
                         "Press Connect to try again, or switch "
                         "to the cloud brain in Settings.")


class TestBrainUnavailableReply(unittest.TestCase):
    """Fix A: the spoken reply names the failure and offers a way out."""

    def _session(self):
        from core.voice.local_client import LocalLiveSession
        session = LocalLiveSession.__new__(LocalLiveSession)
        session._brain_error = (
            "[WinError 3] The system cannot find the path specified: "
            "'...\\_internal\\llama_cpp\\lib'")
        session.on_status_change = None
        return session

    def test_offers_cloud_when_available(self):
        session = self._session()
        with mock.patch(
                "core.voice.local_client_lifecycle._cloud_brain_available",
                return_value=True):
            reply = session._brain_unavailable_reply()
        self.assertIn("engine files are missing", reply)
        self.assertIn("cloud brain", reply)
        self.assertIn("Connect", reply)

    def test_offers_retry_without_cloud(self):
        session = self._session()
        with mock.patch(
                "core.voice.local_client_lifecycle._cloud_brain_available",
                return_value=False):
            reply = session._brain_unavailable_reply()
        self.assertIn("engine files are missing", reply)
        self.assertIn("Connect to try again", reply)
        self.assertNotIn("switch to a cloud brain", reply)


class TestPrepareBuiltinSurvivesBrainFailure(unittest.TestCase):
    """Fix A: _prepare_builtin returns True when the brain load
    fails — the session starts on ears + voice instead of dying."""

    def _session(self):
        from core.voice.local_client import LocalLiveSession
        session = LocalLiveSession.__new__(LocalLiveSession)
        session._llama = None
        session._brain_error = None
        session._brain_load_task = None
        session._setup_cancel = threading.Event()
        session._whisper = object()  # ears already loaded
        session.on_status_change = None
        session.connected_model = None
        return session

    def test_brain_load_failure_does_not_kill_prep(self):
        from core.voice import local_client_lifecycle as _lc

        session = self._session()
        statuses: list[str] = []
        session.on_status_change = statuses.append

        async def _run():
            with mock.patch.object(
                    _lc.local_assets, "ensure_local_assets",
                    return_value=[]):
                with mock.patch.object(
                        session, "_ensure_whisper", return_value=True):
                    with mock.patch.object(
                            session, "_ensure_llama",
                            side_effect=RuntimeError(
                                "[WinError 3] The system cannot find the "
                                "path specified: '...\\llama_cpp\\lib'")):
                        ok = await session._prepare_builtin()
                        # Let the background load task run to its
                        # (failing) end so _brain_error is recorded.
                        task = session._brain_load_task
                        self.assertIsNotNone(task)
                        await asyncio.wait_for(
                            asyncio.shield(task), timeout=5)
                        return ok

        ok = asyncio.run(_run())
        self.assertTrue(ok)
        self.assertIsNotNone(session._brain_error)
        self.assertIn("WinError 3", session._brain_error)
        # The failure is a plain SETUP line, never an ERROR that
        # kills the session.
        self.assertFalse(any(s.startswith("ERROR:") for s in statuses))
        self.assertTrue(any("engine files are missing" in s
                            for s in statuses))

    def test_brain_load_success_clears_error(self):
        from core.voice import local_client_lifecycle as _lc

        session = self._session()
        session._brain_error = "stale failure from last connect"

        async def _run():
            with mock.patch.object(
                    _lc.local_assets, "ensure_local_assets",
                    return_value=[]):
                with mock.patch.object(
                        session, "_ensure_whisper", return_value=True):
                    with mock.patch.object(
                            session, "_ensure_llama",
                            side_effect=lambda: setattr(
                                session, "_llama", object())):
                        with mock.patch.object(
                                _lc.local_assets, "model_path",
                                return_value="/tmp/fake.gguf"):
                            ok = await session._prepare_builtin()
                            task = session._brain_load_task
                            await asyncio.wait_for(
                                asyncio.shield(task), timeout=5)
                            return ok

        ok = asyncio.run(_run())
        self.assertTrue(ok)
        self.assertIsNone(session._brain_error)
        self.assertIsNotNone(session._llama)


class TestTurnSpeaksPlainReplyWhenBrainDown(unittest.TestCase):
    """Fix A: a turn that needs a dead brain speaks a plain reply
    instead of dying silent on an ERROR status."""

    def test_turn_replies_in_plain_words(self):
        from core.voice.local_client import LocalLiveSession
        from core.voice import local_client_builtin as _bt
        from core.voice import local_client_mic as _mic

        session = LocalLiveSession.__new__(LocalLiveSession)
        session._llama = None
        session._llama_unloaded = False
        session._brain_load_task = None
        session._brain_error = (
            "[WinError 3] The system cannot find the path specified: "
            "'...\\llama_cpp\\lib'")
        session._history = []
        session._turn_action_trace = []
        session._ambient_packet = ""
        session._ambient_context_pending = ""
        session._turn_tasks = set()
        session.on_status_change = None
        session.on_transcript = None
        spoken: list[str] = []
        statuses: list[str] = []

        async def _speak(text):
            spoken.append(text)

        session._speak = _speak
        session.on_status_change = statuses.append
        with mock.patch.object(
                session, "_ensure_llama",
                side_effect=RuntimeError(session._brain_error)):
            with mock.patch.object(
                    _mic.memory_store, "log_message",
                    return_value=None):
                with mock.patch(
                        "core.voice.local_client_lifecycle"
                        "._cloud_brain_available", return_value=False):
                    asyncio.run(
                        session._brain_turn_builtin("hello"))
        self.assertEqual(len(spoken), 1)
        self.assertIn("engine files are missing", spoken[0])
        self.assertIn("Connect to try again", spoken[0])
        # The failed turn leaves a spoken assistant message in
        # history (the user hears what happened); the session is
        # still listening afterwards.
        self.assertEqual(session._history[-1]["role"], "assistant")
        self.assertFalse(any(s.startswith("ERROR:") for s in statuses))


class TestCloudTextHelperNeverLoadsBrain(unittest.TestCase):
    """Fix B: the cloud-text (API-key) speech helper is ears/voice
    only — it can never trigger a llama load."""

    def test_helper_has_brain_disabled(self):
        from core.voice.cloud_text_client import GroqSession

        session = GroqSession()
        helper = session._ensure_speech_helper()
        self.assertIs(helper, session._speech_helper)
        self.assertIs(helper._brain_required, False)

    def test_brain_disabled_session_refuses_llama_load(self):
        from core.voice.local_client import LocalLiveSession

        session = LocalLiveSession()
        session._brain_required = False
        with self.assertRaises(RuntimeError) as caught:
            session._ensure_llama()
        self.assertIn("disabled", str(caught.exception))

    def test_brain_disabled_session_skips_background_load(self):
        import threading

        from core.voice import local_client_lifecycle as _lc
        from core.voice.local_client import LocalLiveSession

        session = LocalLiveSession.__new__(LocalLiveSession)
        session._llama = None
        session._brain_error = None
        session._brain_load_task = None
        session._brain_required = False
        session._setup_cancel = threading.Event()
        session._whisper = object()
        session.on_status_change = None
        session.connected_model = None

        async def _run():
            with mock.patch.object(
                    _lc.local_assets, "ensure_local_assets",
                    return_value=[]):
                with mock.patch.object(
                        session, "_ensure_whisper", return_value=True):
                    return await session._prepare_builtin()

        self.assertTrue(asyncio.run(_run()))
        # No background brain load was even started.
        self.assertIsNone(session._brain_load_task)
        self.assertIsNone(session._brain_error)

    def test_brain_required_by_default(self):
        from core.voice.local_client import LocalLiveSession

        self.assertIs(LocalLiveSession()._brain_required, True)


# ----------------------------------------------------------------------
# Fix C — the brain download asks first (2026-12-08)
# ----------------------------------------------------------------------
class TestBrainConsentStore(unittest.TestCase):
    """The consent record: data/brain_download_consent.json,
    {"decision": "accepted" | "declined", "date": "YYYY-MM-DD"}.
    Accepted is permanent until the pack is removed; declined is
    re-offered the next day — never every launch."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        from core.voice import local_assets_progress as prog
        self._prog = prog
        self._patch = mock.patch.object(
            prog, "DATA_DIR", _Path(self._tmp.name))
        self._patch.start()
        self.addCleanup(self._patch.stop)

    def test_no_record_is_needed(self):
        self.assertEqual("needed", self._prog.brain_consent_status())

    def test_accepted_is_permanent(self):
        self._prog.record_brain_consent(True)
        self.assertEqual("accepted", self._prog.brain_consent_status())
        # A later day still reads accepted — the user wants the brain.
        self._prog.record_brain_consent(True)
        self.assertEqual("accepted", self._prog.brain_consent_status())

    def test_declined_today_is_declined_today(self):
        self._prog.record_brain_consent(False)
        self.assertEqual(
            "declined-today", self._prog.brain_consent_status())

    def test_declined_yesterday_is_needed_again(self):
        yesterday = (date.today() - timedelta(days=1)).isoformat()
        (_Path(self._tmp.name) / "brain_download_consent.json"
         ).write_text(json.dumps(
             {"decision": "declined", "date": yesterday}),
             encoding="utf-8")
        self.assertEqual("needed", self._prog.brain_consent_status())

    def test_corrupt_record_is_needed(self):
        (_Path(self._tmp.name) / "brain_download_consent.json"
         ).write_text("{not json", encoding="utf-8")
        self.assertEqual("needed", self._prog.brain_consent_status())

    def test_clear_forgets_the_decision(self):
        self._prog.record_brain_consent(True)
        self.assertEqual("accepted", self._prog.brain_consent_status())
        self._prog.clear_brain_consent()
        self.assertEqual("needed", self._prog.brain_consent_status())


class TestBrainDownloadGate(unittest.TestCase):
    """Step 3 of ensure_local_assets: the GGUF downloads only
    with consent. Needed emits the NEEDS-BRAIN-CONSENT marker
    (the GUI turns it into a Download / Skip prompt);
    declined-today skips with a plain line, never an ERROR;
    accepted downloads exactly as before."""

    def _run_ensure(self, consent, download_file):
        from core.voice import local_assets as assets_mod
        from core.voice import local_assets_ensure as ensure_mod
        landed = {"done": False}

        def fake_download(*args, **kwargs):
            result = download_file(*args, **kwargs)
            if result is None:
                landed["done"] = True
            return result

        with mock.patch.object(
                ensure_mod, "brain_consent_status",
                return_value=consent), \
             mock.patch.object(ensure_mod, "_brain_disk_refusal",
                               return_value=None), \
             mock.patch.object(ensure_mod, "_fetch_whisper_weights",
                               lambda emit: None), \
             mock.patch.object(ensure_mod, "kokoro_ready",
                               return_value=True), \
             mock.patch.object(ensure_mod, "_fetch_wake_model",
                               lambda emit, ce: None), \
             mock.patch.object(ensure_mod, "_fetch_piper_voice",
                               lambda emit, ce: None), \
             mock.patch.object(
                 ensure_mod, "model_ready",
                 side_effect=lambda: landed["done"]), \
             mock.patch.object(ensure_mod, "_fetch_vlm_model",
                               lambda emit, ce: None), \
             mock.patch.object(ensure_mod, "download_file",
                               side_effect=fake_download):
            lines = ensure_mod._ensure_local_assets_serialized(
                lambda line: None, None)
        tier_name, tier = assets_mod.model_tier_for(
            assets_mod.effective_model_file())
        return lines, tier

    def test_needed_emits_marker_and_never_downloads(self):
        calls = []

        def fake_download(url, dest, emit, label, cancel_event,
                          progress_asset=None):
            calls.append(url)
            return None

        lines, tier = self._run_ensure("needed", fake_download)
        self.assertEqual([], calls,
                         "no download may start before consent")
        marker = [l for l in lines
                  if l.startswith("NEEDS-BRAIN-CONSENT:")]
        self.assertEqual(1, len(marker), f"lines={lines}")
        self.assertIn(f"{tier['gb']:g} GB", marker[0],
                      "the prompt names the size so the choice is real")
        self.assertFalse(any(l.startswith("ERROR:") for l in lines),
                         "an unmade choice is not an error")

    def test_declined_today_skips_with_a_plain_line(self):
        calls = []

        def fake_download(url, dest, emit, label, cancel_event,
                          progress_asset=None):
            calls.append(url)
            return None

        lines, tier = self._run_ensure("declined-today", fake_download)
        self.assertEqual([], calls)
        self.assertTrue(any("cloud-only" in l for l in lines),
                        f"lines={lines}")
        self.assertFalse(any(l.startswith("ERROR:") for l in lines))

    def test_accepted_downloads_the_tier_gguf(self):
        calls = []

        def fake_download(url, dest, emit, label, cancel_event,
                          progress_asset=None):
            calls.append({"url": url, "dest": str(dest)})
            return None

        lines, tier = self._run_ensure("accepted", fake_download)
        gguf = [c for c in calls if c["url"] == tier["url"]]
        self.assertEqual(1, len(gguf), f"calls={calls}")
        self.assertIn(f"Brain model ready ({tier['label']}",
                      " ".join(lines))


if __name__ == "__main__":
    unittest.main()
