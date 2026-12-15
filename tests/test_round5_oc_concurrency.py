from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types as _types_mod
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

try:
    import sounddevice  # noqa: F401
except Exception:  # noqa: BLE001
    sys.modules["sounddevice"] = _types_mod.ModuleType("sounddevice")

if "voice_assistant" not in sys.modules:
    _pkg = _types_mod.ModuleType("voice_assistant")
    _pkg.__path__ = [str(ROOT)]
    sys.modules["voice_assistant"] = _pkg
if "voice_assistant.core" not in sys.modules:
    _core = _types_mod.ModuleType("voice_assistant.core")
    _core.__path__ = [str(ROOT / "core")]
    sys.modules["voice_assistant.core"] = _core
if "voice_assistant.gui" not in sys.modules:
    _gui = _types_mod.ModuleType("voice_assistant.gui")
    _gui.__path__ = [str(ROOT / "gui")]
    sys.modules["voice_assistant.gui"] = _gui

try:
    from PySide6.QtWidgets import QApplication as _QA

    _QT = True
except Exception:  # noqa: BLE001
    _QA = None
    _QT = False

_APP = None


def setUpModule():
    global _APP
    if not _QT:
        return
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    if _QA.instance() is None:
        _APP = _QA(sys.argv)


class WakeLifecycleTests(unittest.TestCase):
    def _detector(self):
        from core.voice.wake_word import WakeWordDetector

        det = WakeWordDetector(wake_words=["hey vyuk"])
        det._arm_custom_model = lambda: None
        return det

    def test_concurrent_starts_spawn_one_detector(self):
        det = self._detector()
        entered = []
        release = threading.Event()
        arm_entered = threading.Event()

        def slow_arm():
            arm_entered.set()
            release.wait(5)

        det._arm_custom_model = slow_arm

        def fake_loop(gen=None):
            entered.append(gen)
            while det._running and gen == det._wake_gen:
                time.sleep(0.01)

        det._detection_loop = fake_loop
        first = threading.Thread(target=det.start, args=(object(),))
        second = threading.Thread(target=det.start, args=(object(),))
        first.start()
        self.assertTrue(arm_entered.wait(5))
        second.start()
        time.sleep(0.2)
        release.set()
        first.join(5)
        second.join(5)
        try:
            self.assertEqual(len(entered), 1)
            self.assertTrue(det._thread.is_alive())
        finally:
            det.stop()
        self.assertIsNone(det._thread)

    def test_stop_start_storm_keeps_one_live_detector(self):
        det = self._detector()
        live = []
        guard = threading.Lock()

        def fake_loop(gen=None):
            with guard:
                live.append(gen)
            while det._running and gen == det._wake_gen:
                time.sleep(0.005)
            with guard:
                live.remove(gen)

        det._detection_loop = fake_loop

        def hammer():
            for _ in range(30):
                det.start(object())
                det.stop()

        threads = [threading.Thread(target=hammer) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        det.stop()
        deadline = time.time() + 5
        while live and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(live, [])
        self.assertFalse(det._running)


@unittest.skipUnless(_QT, "Qt unavailable")
class BackendWorkerTests(unittest.TestCase):
    def _module(self):
        from voice_assistant.gui import window_widgets_shell as mod

        return mod

    def _fake_session(self):
        session = SimpleNamespace(
            on_status_change="sentinel-status",
            on_transcript="sentinel-transcript",
            on_transcript_chunk="sentinel-chunk",
            on_tool_call="sentinel-tool",
            starts=0,
            stops=0,
        )

        async def start(audio_manager):
            session.starts += 1

        def stop():
            session.stops += 1

        session.start = start
        session.stop = stop
        return session

    def test_stop_before_run_never_starts_session(self):
        mod = self._module()
        session = self._fake_session()
        with mock.patch.object(mod, "live_session", session):
            worker = mod.BackendWorker(mod.BridgeSignals())
            worker.stop()
            worker.run()
        self.assertEqual(session.starts, 0)
        self.assertEqual(session.on_status_change, "sentinel-status")
        self.assertEqual(session.on_transcript, "sentinel-transcript")

    def test_second_worker_cannot_steal_callbacks_or_stop(self):
        mod = self._module()
        session = self._fake_session()
        release = threading.Event()
        started = threading.Event()

        async def blocking_start(audio_manager):
            session.starts += 1
            started.set()
            while not release.is_set():
                await asyncio.sleep(0.01)

        session.start = blocking_start
        with mock.patch.object(mod, "live_session", session):
            first = mod.BackendWorker(mod.BridgeSignals())
            first.start()
            self.assertTrue(started.wait(5))
            owned = session.on_status_change
            second = mod.BackendWorker(mod.BridgeSignals())
            second.start()
            second.join(5)
            self.assertFalse(second.is_alive())
            self.assertIs(session.on_status_change, owned)
            self.assertEqual(session.starts, 1)
            second.stop()
            self.assertEqual(session.stops, 0)
            release.set()
            first.join(5)
            self.assertFalse(first.is_alive())
            self.assertIsNone(session.on_status_change)


class VlmStatusTests(unittest.TestCase):
    def test_status_snapshot_is_consistent_under_writer(self):
        from core.voice import local_assets_vlm as vlm

        with vlm._vlm_download_lock:
            vlm._vlm_download_state["qwen3"] = {
                "status": "downloading", "error": ""}
        stop = threading.Event()

        def writer():
            flip = False
            while not stop.is_set():
                flip = not flip
                with vlm._vlm_download_lock:
                    state = vlm._vlm_download_state["qwen3"]
                    if flip:
                        state["status"] = "failed"
                        state["error"] = "boom"
                    else:
                        state["status"] = "downloading"
                        state["error"] = ""

        thread = threading.Thread(target=writer)
        thread.start()
        try:
            for _ in range(2000):
                snap = vlm.vlm_download_status("qwen3")
                self.assertIn(
                    (snap["status"], snap["error"]),
                    (("downloading", ""), ("failed", "boom")))
        finally:
            stop.set()
            thread.join(5)
            with vlm._vlm_download_lock:
                vlm._vlm_download_state.pop("qwen3", None)


@unittest.skipUnless(_QT, "Qt unavailable")
class VoiceProbeTests(unittest.TestCase):
    def test_probe_verdict_applies_on_gui_thread_only(self):
        from voice_assistant.gui.window_shell_boot import (
            _make_deferred_voice_check,
        )

        applied = []
        holder = {"sequence": object()}

        def fake_apply(shell, holder_arg, result):
            applied.append(
                (threading.current_thread().name, result["verdict"]))

        with mock.patch(
                "voice_assistant.gui.window_shell_boot."
                "_apply_deferred_voice_result", fake_apply):
            check = _make_deferred_voice_check(
                object(), holder,
                lambda: {"verdict": "ready", "reason": "",
                         "checked": True})
            verdict = check()
            self.assertEqual(verdict["verdict"], "unchecked")
            deadline = time.time() + 5
            while not applied and time.time() < deadline:
                _QA.instance().processEvents()
                time.sleep(0.01)
        self.assertEqual(applied, [("MainThread", "ready")])

    def test_failed_emit_drops_verdict_never_inline(self):
        from voice_assistant.gui import window_shell_boot as boot

        applied = []
        holder = {"sequence": object()}

        class BrokenEmitter:
            class _Done:
                def connect(self, slot, connection):
                    pass

                def emit(self, outcome):
                    raise RuntimeError("emitter gone")

            done = _Done()

        with mock.patch.object(boot, "_VoiceProbeDone", BrokenEmitter), \
                mock.patch.object(
                    boot, "_apply_deferred_voice_result",
                    lambda *args: applied.append(args)):
            check = boot._make_deferred_voice_check(
                object(), holder,
                lambda: {"verdict": "ready", "reason": "",
                         "checked": True})
            check()
            time.sleep(0.5)
        self.assertEqual(applied, [])


class BrainSessionFlagTests(unittest.TestCase):
    def _session(self):
        from core.brain.brain import BrainSession
        from core.provider_identity import Engine

        session = BrainSession()
        session._engine = Engine.GEMINI
        session._quota_state_path = None
        session.on_status_change = lambda status: None
        return session

    def test_concurrent_quota_status_latches_once(self):
        session = self._session()
        backoffs = []
        session.record_cloud_backoff = (
            lambda provider=None: backoffs.append(provider))
        barrier = threading.Barrier(8)

        def fire():
            barrier.wait(5)
            session._forward_status("ERROR: quota 429 resource_exhausted")

        with mock.patch(
                "core.brain.brain_session_core."
                "_write_quota_blocked_day", return_value=True) as write:
            threads = [threading.Thread(target=fire) for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
        self.assertTrue(session._quota_exhausted)
        self.assertEqual(len(backoffs), 1)
        self.assertEqual(write.call_count, 1)

    def test_stop_latch_survives_concurrent_status(self):
        session = self._session()
        session._inner = SimpleNamespace(
            is_connected=True, stop=lambda: None)
        barrier = threading.Barrier(2)

        def fire():
            barrier.wait(5)
            session._forward_status("LISTENING")

        thread = threading.Thread(target=fire)
        thread.start()
        barrier.wait(5)
        session.stop()
        thread.join(5)
        self.assertTrue(session._stop_requested)


class SigninCommitGuardTests(unittest.TestCase):
    def _run_connect(self, guard):
        from core import google_signin as gsi

        saved = []
        creds = SimpleNamespace(granted_scopes=list(gsi.VYUK_SCOPES))
        with mock.patch.object(gsi, "client_config", return_value={}), \
                mock.patch.object(
                    gsi._token, "_run_flow", return_value=creds), \
                mock.patch.object(
                    gsi, "_snapshot_token_stores", return_value={}), \
                mock.patch.object(
                    gsi._token, "_save_credentials",
                    side_effect=lambda c, name: saved.append(name)), \
                mock.patch.object(
                    gsi._token, "is_connected", return_value=True), \
                mock.patch.object(
                    gsi, "current_account_email", return_value=None), \
                mock.patch(
                    "core.google_release.note_signin"):
            message = gsi.connect_all(commit_guard=guard)
        return message, saved

    def test_cancelled_guard_stores_no_token(self):
        @contextlib.contextmanager
        def guard():
            yield {"allowed": False, "committed": False}

        message, saved = self._run_connect(guard)
        self.assertEqual(saved, [])
        self.assertIn("cancelled", message)
        self.assertIn("nothing was connected", message)

    def test_allowed_guard_commits_and_marks(self):
        verdict = {"allowed": True, "committed": False}

        @contextlib.contextmanager
        def guard():
            yield verdict

        message, saved = self._run_connect(guard)
        self.assertEqual(len(saved), 2)
        self.assertTrue(verdict["committed"])
        self.assertIn("Connected to Google", message)


@unittest.skipUnless(_QT, "Qt unavailable")
class WizardSigninGenerationTests(unittest.TestCase):
    def _host(self):
        from voice_assistant.gui.onboarding_pages import PagesMixin
        from PySide6.QtWidgets import QWidget

        class Host(PagesMixin, QWidget):
            pass

        return Host()

    def test_decline_during_flow_blocks_commit(self):
        host = self._host()
        gen = host._begin_signin_attempt()
        host._ob_signin_running = True
        committed = host._cancel_pending_signin()
        self.assertFalse(committed)
        with host._signin_commit_guard(gen)() as verdict:
            self.assertFalse(verdict["allowed"])
        self.assertTrue(host._signin_attempt_cancelled(gen))

    def test_commit_winning_race_reports_committed(self):
        host = self._host()
        gen = host._begin_signin_attempt()
        host._ob_signin_running = True
        entered = threading.Event()
        release = threading.Event()
        outcome = {}

        def worker():
            with host._signin_commit_guard(gen)() as verdict:
                outcome["allowed"] = verdict["allowed"]
                entered.set()
                release.wait(5)
                verdict["committed"] = True

        thread = threading.Thread(target=worker)
        thread.start()
        self.assertTrue(entered.wait(5))
        timer = threading.Timer(0.2, release.set)
        timer.start()
        committed = host._cancel_pending_signin()
        thread.join(5)
        self.assertTrue(outcome["allowed"])
        self.assertTrue(committed)


@unittest.skipUnless(_QT, "Qt unavailable")
class SingleInstanceLockTests(unittest.TestCase):
    def _write_lock(self, path, pid, hostname=None):
        host = hostname or socket.gethostname()
        Path(path).write_text(
            f"{pid}\n{host}\nVYUK AI Assistant\n", encoding="utf-8")

    def test_dead_holder_lock_recovers(self):
        from core import presence

        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Nova_instance.lock"
            self._write_lock(path, dead.pid)
            lock = presence.acquire_single_instance(path)
            self.assertIsNotNone(lock)
            lock.unlock()

    def test_reused_pid_unrelated_process_recovers(self):
        from core import presence

        live = subprocess.Popen(["sleep", "30"])
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "Nova_instance.lock"
                self._write_lock(path, live.pid)
                lock = presence.acquire_single_instance(path)
                self.assertIsNotNone(lock)
                lock.unlock()
        finally:
            live.kill()
            live.wait()

    def test_live_holder_never_stolen(self):
        from core import presence
        from PySide6.QtCore import QLockFile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Nova_instance.lock"
            holder = QLockFile(str(path))
            holder.setStaleLockTime(0)
            self.assertTrue(holder.tryLock(1000))
            try:
                self.assertIsNone(
                    presence.acquire_single_instance(path))
            finally:
                holder.unlock()

    def test_other_host_lock_never_recovered(self):
        from core import presence

        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Nova_instance.lock"
            self._write_lock(path, dead.pid, hostname="other-host-xyz")
            self.assertIsNone(presence.acquire_single_instance(path))
            self.assertTrue(path.exists())

    def test_own_pid_orphan_recovers_but_held_lock_does_not(self):
        from core import presence
        from PySide6.QtCore import QLockFile

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Nova_instance.lock"
            self._write_lock(path, os.getpid())
            lock = presence.acquire_single_instance(path)
            self.assertIsNotNone(lock)
            second = presence.acquire_single_instance(path)
            self.assertIsNone(second)
            lock.unlock()
            holder = QLockFile(str(path))
            holder.setStaleLockTime(0)
            self.assertTrue(holder.tryLock(1000))
            try:
                self.assertIsNone(
                    presence.acquire_single_instance(path))
            finally:
                holder.unlock()


if __name__ == "__main__":
    unittest.main()
