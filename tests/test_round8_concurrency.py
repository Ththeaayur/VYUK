import datetime
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from core import abuse_guard, config_env, store_base
from core.browser import denylist, site_grants


def _run_threads(targets):
    threads = [threading.Thread(target=t) for t in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return threads


class StoreRaceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_abuse_guard_concurrent_records_all_counted(self):
        path = self.dir / "abuse.json"
        barrier = threading.Barrier(16)
        errors = []

        def record(i):
            try:
                barrier.wait(timeout=10)
                for _ in range(25):
                    abuse_guard.record_outbound(
                        "message", "user%d@example.com" % i, "hello",
                        path=path)
            except Exception as exc:
                errors.append(repr(exc))

        _run_threads([lambda i=i: record(i) for i in range(16)])
        self.assertEqual(errors, [])
        data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(data["sends"]), 400)

    def test_denylist_concurrent_adds_all_kept(self):
        path = self.dir / "denylist.json"
        barrier = threading.Barrier(16)
        errors = []
        with mock.patch.object(denylist, "denylist_path",
                               return_value=path):
            def add(i):
                try:
                    barrier.wait(timeout=10)
                    denylist.add_domain("site%d.example.com" % i)
                except Exception as exc:
                    errors.append(repr(exc))

            _run_threads([lambda i=i: add(i) for i in range(16)])
            self.assertEqual(errors, [])
            self.assertEqual(len(denylist.load_denylist()), 16)

    def test_site_grants_concurrent_grants_all_kept(self):
        path = self.dir / "grants.json"
        barrier = threading.Barrier(16)
        errors = []
        with mock.patch.object(site_grants, "grants_path",
                               return_value=path):
            def grant(i):
                try:
                    barrier.wait(timeout=10)
                    site_grants.grant_site("site%d.example.com" % i)
                except Exception as exc:
                    errors.append(repr(exc))

            _run_threads([lambda i=i: grant(i) for i in range(16)])
            self.assertEqual(errors, [])
            self.assertEqual(len(site_grants.list_grants()), 16)

    def test_config_env_concurrent_writes_all_kept(self):
        envdir = self.dir / "envproj"
        envdir.mkdir()
        barrier = threading.Barrier(16)
        errors = []
        with mock.patch.object(config_env, "_project_root",
                               return_value=envdir):
            def write(i):
                try:
                    barrier.wait(timeout=10)
                    config_env._write_env({"KEY_%d" % i: "value%d" % i})
                except Exception as exc:
                    errors.append(repr(exc))

            _run_threads([lambda i=i: write(i) for i in range(16)])
        self.assertEqual(errors, [])
        text = (envdir / ".env").read_text(encoding="utf-8")
        for i in range(16):
            self.assertIn("KEY_%d=value%d" % (i, i), text)

    def test_append_line_concurrent_large_lines_intact(self):
        path = self.dir / "log.jsonl"
        barrier = threading.Barrier(16)
        errors = []

        def append(i):
            try:
                barrier.wait(timeout=10)
                for j in range(50):
                    store_base.append_line(
                        path, json.dumps({"t": i, "j": j,
                                          "pad": "x" * 20000}))
            except Exception as exc:
                errors.append(repr(exc))

        _run_threads([lambda i=i: append(i) for i in range(16)])
        self.assertEqual(errors, [])
        lines = path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 800)
        seen = set()
        for line in lines:
            record = json.loads(line)
            seen.add((record["t"], record["j"]))
        self.assertEqual(len(seen), 800)


class EffectLedgerClaimTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        from core.resilience.resilience_durability import EffectLedger
        self.ledger = EffectLedger(
            os.path.join(self._tmp.name, "effects.sqlite3"))

    def test_concurrent_claim_one_winner(self):
        barrier = threading.Barrier(16)
        results = []

        def claim():
            barrier.wait(timeout=10)
            results.append(self.ledger.claim_effect("k")["claimed"])

        _run_threads([claim for _ in range(16)])
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 15)

    def test_release_allows_reclaim_but_record_stands(self):
        self.assertTrue(self.ledger.claim_effect("k")["claimed"])
        self.assertFalse(self.ledger.claim_effect("k")["claimed"])
        self.assertTrue(self.ledger.release_effect_claim("k"))
        self.assertTrue(self.ledger.claim_effect("k")["claimed"])
        self.ledger.record_effect("k", {"ok": True})
        self.assertFalse(self.ledger.release_effect_claim("k"))
        self.assertFalse(self.ledger.claim_effect("k")["claimed"])

    def test_stale_claim_stolen_once_fresh_claim_held(self):
        import sqlite3
        import time
        self.assertTrue(self.ledger.claim_effect("k")["claimed"])
        self.assertFalse(
            self.ledger.claim_effect("k", stale_after=3600)["claimed"])
        con = sqlite3.connect(self.ledger.db_path)
        con.execute("UPDATE effect_claims SET claimed_at = ? "
                    "WHERE key = 'k'", (time.time() - 7200,))
        con.commit()
        con.close()
        barrier = threading.Barrier(8)
        results = []

        def claim():
            barrier.wait(timeout=10)
            results.append(
                self.ledger.claim_effect("k", stale_after=3600)["claimed"])

        _run_threads([claim for _ in range(8)])
        self.assertEqual(results.count(True), 1)


class AlarmStoreRaceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.path = os.path.join(self._tmp.name, "daily.json")

    def test_concurrent_adds_all_kept_across_instances(self):
        from core.daily_alarms import AlarmStore
        barrier = threading.Barrier(16)
        errors = []
        when = datetime.datetime(2030, 1, 1, 7, 0)

        def add(i):
            try:
                barrier.wait(timeout=10)
                AlarmStore(self.path).add("alarm%d" % i, when)
            except Exception as exc:
                errors.append(repr(exc))

        _run_threads([lambda i=i: add(i) for i in range(16)])
        self.assertEqual(errors, [])
        self.assertEqual(len(AlarmStore(self.path).list()), 16)

    def test_concurrent_tick_fires_once_and_add_survives(self):
        from core.daily_alarms import AlarmStore
        store = AlarmStore(self.path)
        due_at = datetime.datetime(2030, 1, 1, 7, 0)
        store.add("due", due_at)
        barrier = threading.Barrier(9)
        fired = []
        lock = threading.Lock()

        def tick():
            barrier.wait(timeout=10)
            got = AlarmStore(self.path).tick(due_at)
            with lock:
                fired.extend(a.label for a in got)

        def add():
            barrier.wait(timeout=10)
            AlarmStore(self.path).add(
                "later", due_at + datetime.timedelta(days=1))

        _run_threads([tick for _ in range(8)] + [add])
        self.assertEqual(fired, ["due"])
        labels = sorted(a.label for a in AlarmStore(self.path).list())
        self.assertEqual(labels, ["due", "later"])

    def test_quiet_window_and_alarm_writes_do_not_clobber(self):
        from core.daily_alarms import AlarmStore
        from core.daily_quiet import QuietHours
        barrier = threading.Barrier(2)
        when = datetime.datetime(2030, 1, 1, 7, 0)

        def add_alarm():
            barrier.wait(timeout=10)
            for i in range(30):
                AlarmStore(self.path).add("a%d" % i, when)

        def set_quiet():
            barrier.wait(timeout=10)
            for _ in range(30):
                QuietHours(self.path).set_window("22:00", "07:00")

        _run_threads([add_alarm, set_quiet])
        self.assertEqual(len(AlarmStore(self.path).list()), 30)
        self.assertEqual(QuietHours(self.path).window(),
                         {"start": "22:00", "end": "07:00"})


class CompanionPairRaceTests(unittest.TestCase):
    def _session(self):
        from core import companion as comp
        session = comp._CompanionSession()
        session.server = object()
        session.pin = "123456"
        import time
        session.pin_minted_at = time.time()
        session.url = "http://127.0.0.1/"
        return session

    def test_wrong_pin_burst_bounded_by_lockout(self):
        session = self._session()
        barrier = threading.Barrier(50)
        outcomes = []
        lock = threading.Lock()

        def attempt():
            barrier.wait(timeout=10)
            outcome, _token, _snap = session.attempt_pair(
                "10.0.0.9", "000000")
            with lock:
                outcomes.append(outcome)

        _run_threads([attempt for _ in range(50)])
        evaluated = outcomes.count("wrong") + outcomes.count("rotated")
        self.assertLessEqual(evaluated, 5)
        self.assertEqual(outcomes.count("locked"), 50 - evaluated)

    def test_correct_pin_after_restart_state_mints_nothing(self):
        session = self._session()
        outcome, token, _snap = session.attempt_pair("10.0.0.9", "123456")
        self.assertEqual(outcome, "paired")
        self.assertTrue(session.valid_token(token, "10.0.0.9"))
        with session._lock:
            session.tokens = {}
            session.pin = "654321"
        self.assertFalse(session.valid_token(token, "10.0.0.9"))
        outcome, token2, _snap = session.attempt_pair(
            "10.0.0.9", "123456")
        self.assertEqual(outcome, "wrong")
        self.assertIsNone(token2)


class JobSchedulerRaceTests(unittest.TestCase):
    def test_default_engine_single_instance_under_race(self):
        from core.desktop import job_scheduler as js
        js.reset_backend()
        self.addCleanup(js.reset_backend)
        barrier = threading.Barrier(16)
        engines = []

        def grab():
            barrier.wait(timeout=10)
            engines.append(js._default_engine())

        _run_threads([grab for _ in range(16)])
        self.assertEqual(len({id(e) for e in engines}), 1)


class UpdaterRunLockTests(unittest.TestCase):
    def test_second_stage_refused_while_run_lock_held(self):
        from core.health import updater_rollback, updater_stage
        from core.health.updater_paths import _RUN_LOCK
        self.assertTrue(_RUN_LOCK.acquire(blocking=False))
        try:
            staged = updater_stage._download_and_stage({"version": "9.9.9"})
            self.assertEqual(staged["state"], "error")
            self.assertIn("already in progress", staged["message"])
            discarded = updater_rollback.discard_staged_update()
            self.assertEqual(discarded["state"], "error")
            rolled = updater_rollback.rollback_to_previous()
            self.assertEqual(rolled["state"], "error")
        finally:
            _RUN_LOCK.release()


class LoopResurrectionTests(unittest.TestCase):
    def test_routine_scheduler_stop_start_no_double_loop(self):
        from core.brain.routine_scheduler import RoutineScheduler
        entered = threading.Event()
        release = threading.Event()
        ticks = []
        lock = threading.Lock()

        def on_fire(_routine):
            pass

        scheduler = RoutineScheduler(on_fire, interval_seconds=60)
        real_tick = scheduler.tick

        def gated_tick():
            with lock:
                ticks.append(threading.current_thread().name)
            entered.set()
            release.wait(timeout=10)
            return []

        scheduler.tick = gated_tick
        scheduler.start()
        self.assertTrue(entered.wait(timeout=10))
        scheduler.stop()
        entered.clear()
        scheduler.start()
        self.assertTrue(entered.wait(timeout=10))
        release.set()
        scheduler.stop()
        with lock:
            self.assertEqual(len(ticks), 2)

    def test_device_watcher_restart_and_no_callback_after_stop(self):
        from core.device_watch import DefaultDeviceWatcher
        calls = []
        watcher = DefaultDeviceWatcher(
            lambda kind, role, device: calls.append(kind),
            coalesce_seconds=0.05)
        watcher._stop_event.set()
        watcher.stop()
        watcher._note("default_changed", 0, "dev")
        self.assertIsNone(watcher._pending)
        with mock.patch.object(sys, "platform", "win32"):
            with mock.patch.object(
                    DefaultDeviceWatcher, "_run_com",
                    lambda self, stop_event=None, ready=None,
                    generation=None: stop_event.wait(timeout=10)):
                self.assertFalse(watcher.start())
                watcher.stop()
                self.assertFalse(watcher.start())
                watcher.stop()
        self.assertEqual(calls, [])


class EmbedderRaceTests(unittest.TestCase):
    def test_concurrent_get_embedder_constructs_once(self):
        from core.funnel import toolbox_embeddings as emb
        barrier = threading.Barrier(8)
        made = []
        lock = threading.Lock()

        class FakeEmbedder:
            def __init__(self, model, vocab):
                with lock:
                    made.append(1)

        emb.set_embedder(None)
        self.addCleanup(emb.set_embedder, None)
        with mock.patch.object(emb, "embedding_model_ready",
                               return_value=True), \
                mock.patch.object(
                    emb, "embedding_paths",
                    return_value={"model": Path("m"), "vocab": Path("v")}), \
                mock.patch.object(emb, "OnnxEmbedder", FakeEmbedder):
            results = []

            def grab():
                barrier.wait(timeout=10)
                results.append(emb.get_embedder())

            _run_threads([grab for _ in range(8)])
        self.assertEqual(len(made), 1)
        self.assertEqual(len({id(r) for r in results}), 1)


class ShellJobRaceTests(unittest.TestCase):
    def test_job_limit_holds_under_concurrent_starts(self):
        from core.desktop import control_shell as shell
        barrier = threading.Barrier(16)
        spawn_gate = threading.Event()
        real_spawn = shell._spawn_shell

        class FakeProc:
            pid = 999999

            def poll(self):
                return None

        def gated_spawn(command, cwd=None, merge_stderr=False,
                        stdin_pipe=False):
            spawn_gate.wait(timeout=10)
            return FakeProc()

        results = []
        reader_gate = threading.Event()
        with mock.patch.object(shell, "_spawn_shell", gated_spawn), \
                mock.patch.object(shell, "_trust_decision",
                                  return_value=("run", "")), \
                mock.patch.object(
                    shell, "_job_reader",
                    lambda job: reader_gate.wait(timeout=30)):
            def start(i):
                barrier.wait(timeout=10)
                results.append(
                    shell.start_background_command("cmd%d" % i))

            threads = [threading.Thread(target=start, args=(i,))
                       for i in range(16)]
            for thread in threads:
                thread.start()
            spawn_gate.set()
            for thread in threads:
                thread.join(timeout=30)
        started = [r for r in results if r.startswith("Started")]
        refused = [r for r in results if r.startswith("Too many")]
        self.assertEqual(len(started), shell._JOB_LIMIT)
        self.assertEqual(len(refused), 16 - shell._JOB_LIMIT)
        reader_gate.set()
        with shell._jobs_lock:
            shell._jobs.clear()
            shell._jobs_order.clear()



class ConcurrentDuplicateSendTests(unittest.TestCase):
    def test_concurrent_identical_send_sends_once(self):
        from core import audit as audit_mod
        from core import audit_chain as chain_mod
        from core import confirm_gate
        from core import failsafe as failsafe_mod
        from core import google_services_gmail as gmail_mod
        from core import undo_completion as undo7
        from core import undo_producers_p1 as prod
        from core.funnel.tools_registry import tools
        from core.resilience import resilience_gate as gate

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        gate.reset_for_tests()
        prod.reset_producers_for_tests()
        self.addCleanup(gate.reset_for_tests)
        self.addCleanup(prod.reset_producers_for_tests)
        try:
            failsafe_mod.reset()
        except Exception:
            pass
        gate.configure_undo(os.path.join(tmp.name, "undo.json"))
        gate.configure_resilience(tmp.name)
        undo7.ensure_undo_completion_registered()
        chain_mod.configure(data_dir=tmp.name)
        self.addCleanup(chain_mod.reset_configuration)
        audit_mod.configure(path=os.path.join(tmp.name, "audit.jsonl"))
        self.addCleanup(audit_mod.reset_configuration)
        confirm_gate.register_handler(lambda name, summary: True)
        self.addCleanup(confirm_gate.register_handler, None)
        counters = abuse_guard.counters_path
        abuse_guard.counters_path = (
            lambda: Path(tmp.name) / "abuse_counters.json")
        self.addCleanup(
            setattr, abuse_guard, "counters_path", counters)

        entered = threading.Event()
        release = threading.Event()
        svc = mock.MagicMock()
        send = svc.users.return_value.messages.return_value.send

        def gated_execute():
            entered.set()
            release.wait(timeout=30)
            return {"id": "fake-mid-race"}

        send.return_value.execute.side_effect = gated_execute
        args = {"to": "priya@example.com", "subject": "Race",
                "body": "hello"}
        results = {}
        with mock.patch.object(
                gmail_mod, "_write_service_or_failure",
                return_value=(svc, "")):
            first = threading.Thread(
                target=lambda: results.__setitem__(
                    "first", tools.execute("send_email", args)))
            first.start()
            self.assertTrue(entered.wait(timeout=30))
            second = threading.Thread(
                target=lambda: results.__setitem__(
                    "second", tools.execute("send_email", args)))
            second.start()
            second.join(timeout=30)
            self.assertFalse(second.is_alive())
            release.set()
            first.join(timeout=30)
            third = tools.execute("send_email", args)
        self.assertEqual(send.call_count, 1)
        self.assertEqual(results["first"]["status"], "success",
                         results["first"])
        self.assertEqual(results["second"]["status"], "refused",
                         results["second"])
        self.assertEqual(third["status"], "success", third)
        self.assertIn("Already sent", third["result"])

if __name__ == "__main__":
    unittest.main()


class FolderWatchRaceTests(unittest.TestCase):
    def test_concurrent_register_same_folder_one_backend(self):
        from core.desktop import folder_watch as fw

        started = []
        gate = threading.Barrier(8)

        class Backend:
            def start(self, folder, on_raw, recursive=True):
                started.append(folder)
                time.sleep(0.01)

            def stop(self):
                pass

            def is_alive(self):
                return True

        with tempfile.TemporaryDirectory() as tmp:
            watch = fw.FolderWatch(backend_factory=Backend)
            results = []

            def register():
                gate.wait(timeout=10)
                results.append(watch.register(tmp))

            threads = [threading.Thread(target=register)
                       for _ in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)
            oks = [r for r in results if r.get("ok")]
            self.assertEqual(len(oks), 1, results)
            self.assertEqual(len(started), 1)
            watch.close()

    def test_raw_event_after_unregister_is_dropped(self):
        from core.desktop import folder_watch as fw

        class Backend:
            def start(self, folder, on_raw, recursive=True):
                self.on_raw = on_raw

            def stop(self):
                pass

            def is_alive(self):
                return True

        backend = Backend()
        with tempfile.TemporaryDirectory() as tmp:
            watch = fw.FolderWatch(backend_factory=lambda: backend)
            self.assertTrue(watch.register(tmp)["ok"])
            self.assertTrue(watch.unregister(tmp)["ok"])
            backend.on_raw("created", os.path.join(tmp, "late.txt"),
                           None, False)
            self.assertEqual(watch.pending_count(), 0)
            watch.close()


class DownloadBoundaryTests(unittest.TestCase):
    def test_cancel_then_start_queues_restart(self):
        from core.voice import local_assets_ensure as lae

        entered = threading.Event()
        release = threading.Event()
        calls = []

        def fake_ensure(progress_cb, cancel_event=None):
            calls.append(cancel_event)
            if len(calls) == 1:
                entered.set()
                release.wait(timeout=10)
                return ["paused"]
            return ["done"]

        manager = lae.DownloadManager()
        with mock.patch.object(lae, "ensure_local_assets", fake_ensure):
            self.assertTrue(manager.start(lambda line: None))
            self.assertTrue(entered.wait(timeout=10))
            manager.cancel()
            self.assertTrue(manager.start(lambda line: None))
            release.set()
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and len(calls) < 2:
                time.sleep(0.01)
            self.assertEqual(len(calls), 2)
            self.assertFalse(calls[1].is_set())


class VlmEnsureSerialisationTests(unittest.TestCase):
    def test_concurrent_ensure_runs_do_not_overlap(self):
        from core.voice import local_assets_vlm as vlm

        inside = []
        overlap = []
        gate = threading.Barrier(4)

        def fake_impl(progress_cb, cancel_event=None, consented=False):
            if inside:
                overlap.append(True)
            inside.append(True)
            time.sleep(0.02)
            inside.pop()
            return []

        def run():
            gate.wait(timeout=10)
            vlm.ensure_qwen3_vlm_assets(lambda line: None)

        with mock.patch.object(vlm, "_ensure_qwen3_vlm_assets_impl",
                               fake_impl):
            threads = [threading.Thread(target=run) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)
        self.assertEqual(overlap, [])


class LocalSessionResurrectionTests(unittest.TestCase):
    def test_stop_during_prepare_prevents_session_start(self):
        import asyncio

        from core.voice.local_client_lifecycle import (
            LocalLiveSessionLifecycleMixin)

        class Session(LocalLiveSessionLifecycleMixin):
            def __init__(self):
                self._llama = None
                self._session_tasks = []
                self._turn_tasks = set()
                self._brain_load_task = None
                self.started = False

            def _notify_status(self, status):
                pass

            def _close_kokoro_child(self):
                pass

            async def _prepare_builtin(self):
                self.stop()
                return True

            async def _run_session(self, audio_manager):
                self.started = True

        session = Session()
        with mock.patch(
                "core.voice.local_client_lifecycle.config") as cfg:
            cfg.local_backend = "builtin"
            asyncio.run(session.start(object()))
        self.assertFalse(session.started)



