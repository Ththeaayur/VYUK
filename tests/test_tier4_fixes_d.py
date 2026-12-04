"""Tier 4 Group D fixes — regression tests (stdlib unittest, no GUI,
no network, fakes/stubs only).

Covers the HIGH fixes (fail-closed trip probe, replay idempotency,
outbox double-delivery) plus spot checks for the MED/LOW fixes in
core/resilience/*. Nothing here touches the network or Windows-only
behaviour; anything needing a live Windows run stays flagged
"verify on Windows" in TIER4_FIXES_D.md.
"""

import asyncio
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
import warnings
from unittest import mock

from core import failsafe as _failsafe
from core.resilience import resilience_gate as gate
from core.resilience import resilience_wiring as wiring
from core.resilience.resilience_clock import (
    classify_dual_clock,
    display_local,
    live_handle_alive,
)
from core.resilience.resilience_connectivity import (
    Breaker,
    LocalTierProbe,
    audit_retry_layers,
)
from core.resilience.resilience_durability import (
    CompensationRegistry,
    EffectLedger,
    replay,
)
from core.resilience.resilience_offline import (
    download_resumable,
    verify_model_file,
)
from core.resilience.resilience_outbox import (
    Outbox,
    _breaker_open,
    deliver_due,
)
from core.resilience.resilience_power import (
    CrashCounter,
    audio_reresolve,
    checkpoint_now,
    engage_safe_mode,
    ensure_log_headroom,
    preflight_free_space,
)
from core.resilience.resilience_state import (
    apply_durable_pragmas,
    create_snapshot,
    restore_snapshot,
)
from core.resilience.resilience_swaps import (
    MISSING,
    TTLCache,
    _load_optional,
    happy_eyeballs_connect,
)


class _GateBase(unittest.TestCase):
    def setUp(self):
        gate.reset_for_tests()
        try:
            _failsafe.reset()
        except Exception:  # noqa: BLE001 — untripped already
            pass
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def tearDown(self):
        gate.reset_for_tests()
        try:
            _failsafe.reset()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- HIGH: H1

class TestTripProbeFailClosed(_GateBase):
    def test_raising_failsafe_probe_reports_tripped(self):
        with mock.patch.object(_failsafe, "tripped",
                               side_effect=RuntimeError("probe broken")):
            self.assertTrue(gate._failsafe_tripped())
            self.assertTrue(gate.is_tripped())

    def test_raising_injected_predicate_reports_tripped(self):
        def _boom():
            raise RuntimeError("predicate broken")

        gate.configure_resilience(os.path.join(self._tmp.name, "res"),
                                  failsafe_tripped=_boom)
        self.assertTrue(gate._any_failsafe_tripped())
        self.assertTrue(gate.is_tripped())

    def test_configure_resilience_refuses_different_base_dir(self):
        gate.configure_resilience(os.path.join(self._tmp.name, "res-a"),
                                  failsafe_tripped=lambda: False)
        with self.assertRaises(ValueError):
            gate.configure_resilience(os.path.join(self._tmp.name, "res-b"),
                                      failsafe_tripped=lambda: False)
        # Same dir is still idempotent.
        self.assertIsNotNone(
            gate.configure_resilience(os.path.join(self._tmp.name, "res-a"),
                                      failsafe_tripped=lambda: False))

    def test_configure_undo_refuses_different_path(self):
        gate.configure_undo(os.path.join(self._tmp.name, "undo-a.json"))
        with self.assertRaises(ValueError):
            gate.configure_undo(os.path.join(self._tmp.name, "undo-b.json"))

    def test_reset_for_tests_refused_outside_a_test_environment(self):
        saved_pytest = sys.modules.pop("pytest", None)
        saved_unittest = sys.modules.pop("unittest", None)
        saved_env = os.environ.pop("PYTEST_CURRENT_TEST", None)
        saved_mode = os.environ.pop("VYUK_TEST_MODE", None)
        try:
            with self.assertRaises(RuntimeError):
                gate.reset_for_tests()
        finally:
            if saved_pytest is not None:
                sys.modules["pytest"] = saved_pytest
            if saved_unittest is not None:
                sys.modules["unittest"] = saved_unittest
            if saved_env is not None:
                os.environ["PYTEST_CURRENT_TEST"] = saved_env
            if saved_mode is not None:
                os.environ["VYUK_TEST_MODE"] = saved_mode

    def test_unconfigured_status_does_not_invent_safe_mode(self):
        status = gate.resilience_status()
        self.assertFalse(status["configured"])
        self.assertIsNone(status["safe_mode"])


# ---------------------------------------------------------------- HIGH: H3/H4

class TestReplayIdempotency(unittest.TestCase):
    def _ledger(self):
        directory = tempfile.mkdtemp()
        self.addCleanup(lambda: None)
        return EffectLedger(os.path.join(directory, "effects.sqlite3"))

    def test_replay_skips_already_recorded_effects(self):
        ledger = self._ledger()
        calls = []

        def funnel(entry):
            calls.append(entry["idempotency_key"])
            return True

        entries = [{"idempotency_key": "k1", "n": 1},
                   {"idempotency_key": "k2", "n": 2}]
        first = replay(entries, funnel, lambda: False, ledger=ledger)
        self.assertEqual(calls, ["k1", "k2"])
        self.assertEqual(first["dispatched_count"], 2)
        second = replay(entries, funnel, lambda: False, ledger=ledger)
        self.assertEqual(calls, ["k1", "k2"])  # no second dispatch
        self.assertTrue(all(d.get("skipped") for d in second["dispatched"]))
        self.assertEqual(second["dispatched"][0]["outcome"], {"ok": True})

    def test_claim_before_dispatch_blocks_crash_replay(self):
        ledger = self._ledger()
        calls = []

        def funnel(entry):
            calls.append(entry["idempotency_key"])
            return True

        # Simulate a crash between the effect and its record: the key
        # is claimed but no outcome was recorded.
        self.assertTrue(ledger.claim_effect("k-crash")["claimed"])
        self.assertFalse(ledger.claim_effect("k-crash")["claimed"])
        result = replay([{"idempotency_key": "k-crash"}],
                        funnel, lambda: False, ledger=ledger)
        self.assertEqual(calls, [])  # never dispatched
        self.assertTrue(result["dispatched"][0]["skipped"])

    def test_entry_without_a_key_is_refused_not_dispatched(self):
        ledger = self._ledger()
        calls = []
        result = replay([{"n": 1}], lambda e: calls.append(e) or True,
                        lambda: False, ledger=ledger)
        self.assertEqual(calls, [])
        self.assertEqual(result["dispatched"][0]["reason"],
                         "no-idempotency-key")

    def test_funnel_failure_is_recorded_not_redispatched(self):
        ledger = self._ledger()
        calls = []

        def funnel(entry):
            calls.append(entry["idempotency_key"])
            raise RuntimeError("partial effect, then boom")

        entries = [{"idempotency_key": "k-fail"}]
        replay(entries, funnel, lambda: False, ledger=ledger)
        replay(entries, funnel, lambda: False, ledger=ledger)
        self.assertEqual(calls, ["k-fail"])  # exactly one dispatch

    def test_raising_failsafe_predicate_stops_replay(self):
        def _boom():
            raise RuntimeError("probe broken")

        result = replay([{"idempotency_key": "k"}],
                        lambda e: True, _boom)
        self.assertTrue(result["stopped"])
        self.assertEqual(result["reason"], "failsafe-tripped")
        self.assertEqual(result["dispatched"], [])


class TestCompensationRegistry(unittest.TestCase):
    def test_re_register_refuses_without_overwrite(self):
        directory = tempfile.mkdtemp()
        registry = CompensationRegistry(os.path.join(directory, "saga.sqlite3"))
        registry.register("cls", "undo-a")
        with self.assertRaises(ValueError):
            registry.register("cls", "undo-b")
        registry.register("cls", "undo-b", overwrite=True)
        self.assertEqual(registry.get("cls")["undo_action"], "undo-b")


# ---------------------------------------------------------------- HIGH: H5

class TestOutboxDoubleDelivery(unittest.TestCase):
    def _outbox(self):
        directory = tempfile.mkdtemp()
        return Outbox(os.path.join(directory, "outbox.sqlite3")), directory

    def _expire_claim(self, directory):
        path = os.path.join(directory, "outbox.sqlite3")
        con = sqlite3.connect(path)
        try:
            con.execute("UPDATE outbox SET claim_until = 0")
            con.commit()
        finally:
            con.close()

    def test_failed_ack_is_not_redelivered(self):
        outbox, directory = self._outbox()
        outbox.enqueue({"kind": "note", "body": "pay the invoice"})
        calls = []

        def funnel(entry):
            calls.append(entry["id"])
            return True

        orig_ack = outbox.ack
        state = {"failed_once": False}

        def ack_once(entry_id, token=None):
            if not state["failed_once"]:
                state["failed_once"] = True
                return False  # funnel succeeded, ack() failed
            return orig_ack(entry_id, token)

        with mock.patch.object(outbox, "ack", side_effect=ack_once):
            first = deliver_due(outbox, funnel, lambda: False)
        self.assertEqual(first["acked"], 0)
        self.assertEqual(first["claim_lost"], 1)
        self.assertEqual(calls, [1])
        self._expire_claim(directory)
        second = deliver_due(outbox, funnel, lambda: False)
        self.assertEqual(calls, [1])  # funnel ran exactly once, ever
        self.assertEqual(second["deduped"], 1)
        self.assertEqual(second["acked"], 1)
        self.assertEqual(outbox.get(1)["status"], "acked")

    def test_partial_effect_failure_is_not_redispatched(self):
        outbox, directory = self._outbox()
        outbox.enqueue({"kind": "note"}, max_attempts=5)
        calls = []

        def funnel(entry):
            calls.append(entry["id"])
            return False  # failed after a partial effect

        first = deliver_due(outbox, funnel, lambda: False)
        self.assertEqual(first["nacked"], 1)
        self.assertEqual(calls, [1])
        # Make the nacked entry due again (nack delay is 60 s).
        path = os.path.join(directory, "outbox.sqlite3")
        con = sqlite3.connect(path)
        try:
            con.execute("UPDATE outbox SET available_at = 0")
            con.commit()
        finally:
            con.close()
        second = deliver_due(outbox, funnel, lambda: False)
        self.assertEqual(calls, [1])  # never dispatched a second time
        self.assertEqual(second["deduped"], 1)

    def test_breaker_open_mid_pass_stops_delivery(self):
        outbox, _directory = self._outbox()
        for _ in range(3):
            outbox.enqueue({"kind": "note"})
        calls = []

        class _Breaker:
            def __init__(self):
                # deliver_due checks the breaker once up front and
                # once per dispatch: open on the 3rd check, i.e.
                # after exactly one dispatch.
                self.count = 0

            def is_open(self):
                self.count += 1
                return self.count > 2

        def funnel(entry):
            calls.append(entry["id"])
            return True

        result = deliver_due(outbox, funnel, lambda: False,
                             breaker=_Breaker())
        self.assertEqual(len(calls), 1)
        self.assertEqual(result["reason"], "breaker-open-mid-replay")

    def test_unreadable_breaker_counts_as_open(self):
        class _Broken:
            is_open = "not-callable"

        self.assertTrue(_breaker_open(_Broken()))
        self.assertTrue(_breaker_open(mock.Mock(is_open=mock.Mock(
            side_effect=RuntimeError("boom")))))


# ---------------------------------------------------------------- MED/LOW

class TestClockFixes(unittest.TestCase):
    def test_malformed_record_is_unknown_not_keyerror(self):
        verdict = classify_dual_clock({"session_id": "s"},
                                      {"session_id": "s"})
        self.assertEqual(verdict["verdict"], "unknown")

    def test_display_local_refuses_naive(self):
        from datetime import datetime

        with self.assertRaises(ValueError):
            display_local(datetime(2026, 1, 1, 12, 0), "Europe/Paris")

    def test_wall_only_sleep_needs_corroboration(self):
        last = {"session_id": "s", "wall": 1000.0, "monotonic": 100.0}
        now = {"session_id": "s", "wall": 1300.0, "monotonic": 100.0}
        self.assertFalse(live_handle_alive(last, now)["alive"])
        self.assertTrue(
            live_handle_alive(last, now, suspend_confirmed=True)["alive"])
        # A monotonic-anchored expiry that has passed also kills it.
        self.assertFalse(
            live_handle_alive(last, now, suspend_confirmed=True,
                              expiry_mono=50.0)["alive"])
        self.assertTrue(
            live_handle_alive(last, now, expiry_mono=500.0)["alive"])


class TestConnectivityFixes(unittest.TestCase):
    def test_record_success_from_open_is_a_noop(self):
        breaker = Breaker(failure_threshold=1, reset_after_s=3600.0)
        breaker.record_failure()
        self.assertEqual(breaker.state, "open")
        self.assertEqual(breaker.record_success(), "open")
        self.assertTrue(breaker.is_open())

    def test_local_tier_probe_timeout_is_enforced(self):
        def _hang():
            time.sleep(5)
            return {"ok": True}

        probe = LocalTierProbe(_hang, demote_after=1, timeout_s=0.2)
        started = time.monotonic()
        self.assertEqual(probe.probe(), "lite")
        self.assertLess(time.monotonic() - started, 2.0)

    def test_audit_records_skipped_files_and_real_linenos(self):
        with tempfile.TemporaryDirectory() as directory:
            bad = os.path.join(directory, "bad.py")
            with open(bad, "w", encoding="utf-8") as handle:
                handle.write("def broken(:\n")
            good = os.path.join(directory, "good.py")
            with open(good, "w", encoding="utf-8") as handle:
                handle.write("import tenacity\n")
            report = audit_retry_layers([directory])
            self.assertEqual(report["files_scanned"], 1)
            self.assertEqual(len(report["skipped_files"]), 1)
            self.assertIn("blind_spots", report)
            self.assertTrue(report["blind_spots"])
            layer = [e for e in report["layers"]
                     if e["kind"] == "retry-library-import"][0]
            self.assertEqual(layer["line"], 1)


class TestOfflineFixes(unittest.TestCase):
    def test_no_expected_hash_never_claims_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            src = os.path.join(directory, "src.bin")
            with open(src, "wb") as handle:
                handle.write(b"hello")
            dest = os.path.join(directory, "dest.bin")
            result = download_resumable("file://" + src, dest)
            self.assertEqual(result["status"], "complete")
            self.assertIsNone(result["sha256"])
            self.assertFalse(result["sha256_ok"])

    def test_hash_mismatch_deletes_the_corrupt_file(self):
        with tempfile.TemporaryDirectory() as directory:
            src = os.path.join(directory, "src.bin")
            with open(src, "wb") as handle:
                handle.write(b"hello")
            dest = os.path.join(directory, "dest.bin")
            result = download_resumable("file://" + src, dest,
                                        expected_sha256="0" * 64)
            self.assertEqual(result["status"], "hash-mismatch")
            self.assertFalse(os.path.exists(dest))

    def test_verify_model_file_streams_and_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "model.bin")
            data = b"abc" * 100000
            with open(path, "wb") as handle:
                handle.write(data)
            digest = hashlib.sha256(data).hexdigest()
            verdict = verify_model_file(path, digest)
            self.assertEqual(verdict["verdict"], "clean")
            self.assertTrue(verdict["hash_ok"])


class TestPowerFixes(unittest.TestCase):
    def test_corrupt_counter_fails_closed_and_keeps_the_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "rl_crashes.json")
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("{not json")
            counter = CrashCounter(path)
            self.assertTrue(counter.should_enter_safe_mode())
            self.assertGreaterEqual(counter.count_recent(), 3)
            corrupt = [name for name in os.listdir(directory)
                       if name.startswith("rl_crashes.json.corrupt-")]
            self.assertEqual(len(corrupt), 1)
            # A fresh instance still fails closed: the renamed file
            # is the persistent marker.
            self.assertTrue(CrashCounter(path).should_enter_safe_mode())

    def test_log_headroom_never_deletes_the_crash_log(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("old-a.log", "old-b.log", "rl_crash_loop.log",
                         "safe_mode.flag"):
                with open(os.path.join(directory, name), "w") as handle:
                    handle.write("x")
            import core.resilience.resilience_power as power

            with mock.patch.object(power, "disk_free_bytes",
                                   return_value=0):
                result = ensure_log_headroom(directory, max_deletions=2)
            self.assertEqual(len(result["pruned"]), 2)
            self.assertTrue(os.path.exists(
                os.path.join(directory, "rl_crash_loop.log")))
            self.assertTrue(os.path.exists(
                os.path.join(directory, "safe_mode.flag")))

    def test_checkpoint_now_raises_on_first_failed_flusher(self):
        with self.assertRaises(RuntimeError):
            checkpoint_now([lambda: None,
                            lambda: (_ for _ in ()).throw(
                                RuntimeError("flush boom"))])

    def test_preflight_missing_path_is_a_verdict(self):
        result = preflight_free_space("/definitely/not/a/real/path", 10)
        self.assertFalse(result["ok"])
        self.assertIn("error", result)

    def test_audio_reresolve_refuses_unenumerated_default(self):
        result = audio_reresolve("dev-a", lambda: ["dev-a", "dev-b"],
                                 lambda: "dev-ghost")
        self.assertFalse(result["switched"])
        self.assertEqual(result["device"], "dev-a")

    def test_engage_safe_mode_appends_from_threads(self):
        with tempfile.TemporaryDirectory() as directory:
            def _engage(n):
                engage_safe_mode(directory, "reason-%d" % n, "log-%d" % n)

            threads = [threading.Thread(target=_engage, args=(n,))
                       for n in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            with open(os.path.join(directory, "rl_crash_loop.log"),
                      encoding="utf-8") as handle:
                text = handle.read()
            for n in range(4):
                self.assertIn("reason-%d" % n, text)


class TestStateFixes(unittest.TestCase):
    def _db(self, directory, value):
        path = os.path.join(directory, "state.sqlite3")
        con = sqlite3.connect(path)
        try:
            con.execute("CREATE TABLE t (v TEXT)")
            con.execute("INSERT INTO t VALUES (?)", (value,))
            con.commit()
        finally:
            con.close()
        return path

    def test_create_snapshot_clamps_keep(self):
        with tempfile.TemporaryDirectory() as directory:
            db = self._db(directory, "v1")
            snap_dir = os.path.join(directory, "snaps")
            result = create_snapshot(db, snap_dir, keep=0)
            self.assertTrue(os.path.isfile(result["snapshot"]))

    def test_restore_removes_wal_and_shm_sidecars(self):
        with tempfile.TemporaryDirectory() as directory:
            db = self._db(directory, "v1")
            snap_dir = os.path.join(directory, "snaps")
            snap = create_snapshot(db, snap_dir)["snapshot"]
            # Mutate the live db, then plant stale sidecars.
            con = sqlite3.connect(db)
            try:
                con.execute("UPDATE t SET v = 'v2'")
                con.commit()
            finally:
                con.close()
            for suffix in ("-wal", "-shm"):
                with open(db + suffix, "wb") as handle:
                    handle.write(b"stale")
            restore_snapshot(snap, db)
            self.assertFalse(os.path.exists(db + "-wal"))
            self.assertFalse(os.path.exists(db + "-shm"))
            con = sqlite3.connect(db)
            try:
                value = con.execute("SELECT v FROM t").fetchone()[0]
            finally:
                con.close()
            self.assertEqual(value, "v1")

    def test_apply_durable_pragmas_returns_ok_verdict(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "s.sqlite3")
            result = apply_durable_pragmas(path)
            self.assertTrue(result["ok"])
            self.assertEqual(result["journal_mode"], "wal")


class TestSwapsAndWiringFixes(unittest.TestCase):
    def test_cached_null_is_found_not_a_miss(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        w.cache_set("null-key", None)
        got = w.cache_get("null-key")
        self.assertTrue(got["found"])
        self.assertIsNone(got["value"])
        self.assertFalse(w.cache_get("absent-key")["found"])

    def test_ttl_cache_sentinel_default(self):
        cache = TTLCache(tempfile.mkdtemp())
        cache.set("null-key", None)
        self.assertIsNone(cache.get("null-key", MISSING))
        self.assertIs(cache.get("absent-key", MISSING), MISSING)
        self.assertIsNone(cache.get("absent-key"))

    def test_stdlib_happy_eyeballs_reports_no_usable_socket(self):
        async def _run():
            return await happy_eyeballs_connect("127.0.0.1", 9)

        with mock.patch(
                "core.resilience.resilience_swaps._load_optional",
                return_value=None):
            result = asyncio.run(_run())
        self.assertFalse(result["ok"])
        self.assertFalse(result["usable"])
        self.assertEqual(result["backend"], "stdlib")

    def test_load_optional_warns_for_broken_installed_package(self):
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "broken_pkg_xyz.py"),
                      "w", encoding="utf-8") as handle:
                handle.write("raise RuntimeError('boom on import')\n")
            sys.path.insert(0, directory)
            try:
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    self.assertIsNone(_load_optional("broken_pkg_xyz"))
                self.assertTrue(any("broken_pkg_xyz" in str(w.message)
                                    for w in caught))
                # A genuinely absent package warns nothing.
                with warnings.catch_warnings(record=True) as caught:
                    warnings.simplefilter("always")
                    self.assertIsNone(_load_optional(
                        "definitely_absent_pkg_xyz"))
                self.assertEqual(caught, [])
            finally:
                sys.path.remove(directory)
                sys.modules.pop("broken_pkg_xyz", None)

    def test_replay_fenced_tripped_shape_is_a_list(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        w.trip("test trip")
        result = w.replay_fenced([{"idempotency_key": "k"}],
                                 lambda e: True)
        self.assertEqual(result["dispatched"], [])
        self.assertTrue(result["stopped"])
        self.assertEqual(result["dispatched_count"], 0)

    def test_replay_fenced_dedupes_across_passes(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        calls = []
        entries = [{"idempotency_key": "k1"}]
        w.replay_fenced(entries, lambda e: calls.append(1) or True)
        w.replay_fenced(entries, lambda e: calls.append(1) or True)
        self.assertEqual(calls, [1])

    def test_kill_drill_owner_alone_is_not_field_proof(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        entry = w.record_kill_drill(passed=True, steps=["trip"],
                                    run_by="owner")
        self.assertFalse(entry["counts_as_field_proof"])
        verified = w.record_kill_drill(
            passed=True, steps=["trip"], run_by="owner",
            field_proof_verified=True)
        self.assertTrue(verified["counts_as_field_proof"])
        # The ledger survives as valid JSON (atomic write).
        with open(os.path.join(w.base_dir, "rl_w3_kill_drill.json"),
                  encoding="utf-8") as handle:
            self.assertEqual(len(json.load(handle)), 2)

    def test_resolve_run_at_forwards_seconds(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        result = w.resolve_run_at(2023, 11, 5, 1, 30, 45,
                                  tz="America/New_York",
                                  disambiguation="earlier")
        self.assertTrue(result["ok"])
        self.assertEqual(result["utc_iso"], "2023-11-05T05:30:45+00:00")


if __name__ == "__main__":
    unittest.main()
