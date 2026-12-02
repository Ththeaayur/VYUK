"""Wave 3 Resilience wiring tests (stdlib unittest, no GUI, no network).

Covers: trip latching + human-only re-arm, zero dispatches when
tripped (including mid-replay), exactly-once ledger, sleep never
feeding crash counting, owed-read ledger (nothing cleared),
and the GUI status renderer (pure text, no Qt).
"""

import os
import sqlite3
import tempfile
import threading
import time
import unittest

from core.resilience import resilience_wiring as wiring  # INTENTIONAL (Phase 3 R1): moved to core/resilience/
from core.resilience.resilience_outbox import (
    CLAIM_LEASE_SECONDS,
    Outbox,
    deliver_due,
)
from gui import resilience_status as status_gui


class TripTests(unittest.TestCase):
    def test_trip_latches_and_human_only_rearm(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        self.assertFalse(w.is_tripped())
        w.trip("test trip")
        self.assertTrue(w.is_tripped())
        self.assertFalse(w.rearm(human=False)["rearmed"])
        self.assertTrue(w.is_tripped())
        self.assertTrue(w.rearm(human=True)["rearmed"])
        self.assertFalse(w.is_tripped())

    def test_tripped_means_zero_dispatches(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        w.enqueue_outbox({"kind": "note", "body": "hi"})
        w.trip("test trip")
        seen = []
        result = w.deliver_outbox(seen.append)
        self.assertEqual(result["dispatched"], 0)
        self.assertEqual(seen, [])

    def test_mid_replay_trip_stops_delivery(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        for i in range(3):
            w.enqueue_outbox({"kind": "note", "n": i})

        def funnel(entry):
            if len(seen) == 1:
                w.trip("mid-replay trip")
            seen.append(entry)
            return True

        seen = []
        result = w.deliver_outbox(funnel)
        # First dispatch happened, then the trip stopped the pass:
        # the third entry must never have been dispatched.
        self.assertEqual(result["reason"], "failsafe-tripped-mid-replay")
        self.assertEqual(len(seen), 2)

    def test_clean_delivery_acks(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        w.enqueue_outbox({"kind": "note", "body": "hi"})
        seen = []
        result = w.deliver_outbox(lambda e: seen.append(e) or True)
        self.assertEqual(result["acked"], 1)
        self.assertEqual(len(seen), 1)


class LedgerTests(unittest.TestCase):
    def test_exactly_once_replay_returns_original(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        first = w.effect_once("k1", {"done": True})
        second = w.effect_once("k1", {"done": False})
        self.assertTrue(first["recorded"])
        self.assertFalse(second["recorded"])
        self.assertEqual(second["outcome"], {"done": True})

    def test_sleep_never_feeds_crash_counting(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        last = {"session_id": "s1", "wall": 1000.0, "monotonic": 100.0}
        now = {"session_id": "s1", "wall": 2000.0, "monotonic": 100.0}
        verdict = w.classify_wake(last, now)["verdict"]
        self.assertEqual(verdict, "sleep")
        self.assertFalse(w.record_crash(verdict=verdict)["recorded"])

    def test_crash_verdict_records(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        last = {"session_id": "s1", "wall": 1000.0, "monotonic": 100.0}
        now = {"session_id": "s2", "wall": 1001.0, "monotonic": 101.0}
        verdict = w.classify_wake(last, now)["verdict"]
        self.assertEqual(verdict, "crash")
        self.assertTrue(w.record_crash(verdict=verdict)["recorded"])


class OwedReadTests(unittest.TestCase):
    def test_nothing_cleared(self):
        # Sweep Build 6 supersedes the old blanket assertion for five
        # items: their primary licence reads were filed (sdist = wheel)
        # and three were wired as OPTIONAL imports, two were read and
        # deliberately NOT wired. The remaining items are unchanged:
        # still parked / pilot-only, still not cleared.
        clearance = wiring.owed_read_clearance()
        for name in ("DiskCache", "whenever", "aiohappyeyeballs"):
            self.assertEqual(clearance[name]["ship_state"], "wired_optional")
        for name in ("exactly-once", "agent-saga"):
            self.assertEqual(clearance[name]["ship_state"], "not_wired")
        for name in ("APSW", "Litestream", "pycaw"):
            self.assertIn(name, clearance)
            self.assertIn(clearance[name]["ship_state"],
                          ("parked", "pilot-only"))

    def test_status_payload_lists_libraries_and_fences(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        status = w.status()
        self.assertEqual(len(status["libraries"]), 7)
        # INTENTIONAL (Phase 2 B3 rename): status payload lists current module names (was "rl_outbox_v575").
        self.assertIn("resilience_outbox", status["libraries"])
        self.assertTrue(any("zero dispatches" in f for f in status["fences"]))
        lines = status_gui.render_resilience_status(status)
        self.assertTrue(any("Resilience wiring" in line for line in lines))

    def test_lab_kill_drill_never_counts_as_field_proof(self):
        w = wiring.ResilienceWiring(tempfile.mkdtemp())
        entry = w.record_kill_drill(passed=True, steps=["trip", "replay"],
                                    run_by="lab")
        self.assertFalse(entry["counts_as_field_proof"])
        text = status_gui.render_kill_drill(entry)
        self.assertIn("does NOT count as field proof", text)


class OutboxConcurrencyTests(unittest.TestCase):
    def test_concurrent_delivery_claims_an_entry_once(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "outbox.sqlite3")
            first = Outbox(path)
            second = Outbox(path)
            first.enqueue({"kind": "note"})

            entered = threading.Event()
            release = threading.Event()
            seen = []
            results = [None, None]
            failures = []

            def funnel(entry):
                seen.append(entry["id"])
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("test did not release the first delivery")
                return True

            def deliver(index, outbox):
                try:
                    results[index] = deliver_due(outbox, funnel, lambda: False)
                except Exception as exc:
                    failures.append(exc)

            first_thread = threading.Thread(target=deliver, args=(0, first))
            second_thread = threading.Thread(target=deliver, args=(1, second))
            first_thread.start()
            self.assertTrue(entered.wait(2))
            second_thread.start()
            try:
                second_thread.join(0.5)
                self.assertFalse(second_thread.is_alive())
            finally:
                release.set()
                first_thread.join(5)
                second_thread.join(5)

            self.assertFalse(first_thread.is_alive())
            self.assertFalse(second_thread.is_alive())
            self.assertEqual(failures, [])
            self.assertEqual(seen, [1])
            self.assertEqual(results[0]["acked"], 1)
            self.assertEqual(results[1]["dispatched"], 0)

    def test_expired_lease_is_reclaimed_and_stale_ack_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "outbox.sqlite3")
            first = Outbox(path)
            second = Outbox(path)
            entry_id = first.enqueue({"kind": "note"})
            stamp = time.time() + 1

            first_claim = first.claim_due(now=stamp)[0]
            self.assertEqual(first_claim["status"], "claimed")
            self.assertEqual(second.claim_due(now=stamp), [])

            second_claim = second.claim_due(
                now=stamp + CLAIM_LEASE_SECONDS + 1)[0]
            self.assertEqual(second_claim["id"], entry_id)
            self.assertNotEqual(
                first_claim["_claim_token"], second_claim["_claim_token"])
            self.assertFalse(first.ack(entry_id, first_claim["_claim_token"]))
            self.assertTrue(second.ack(entry_id, second_claim["_claim_token"]))
            self.assertEqual(first.get(entry_id)["status"], "acked")

    def test_existing_outbox_schema_is_migrated(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "outbox.sqlite3")
            connection = sqlite3.connect(path)
            try:
                connection.execute(
                    "CREATE TABLE outbox ("
                    "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                    "payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', "
                    "attempts INTEGER NOT NULL DEFAULT 0, "
                    "max_attempts INTEGER NOT NULL DEFAULT 5, "
                    "available_at REAL NOT NULL, created_at REAL NOT NULL, "
                    "expire_after_s REAL NOT NULL DEFAULT 86400.0)")
                now = time.time()
                connection.execute(
                    "INSERT INTO outbox (payload, status, attempts, "
                    "max_attempts, available_at, created_at, expire_after_s) "
                    "VALUES (?, 'pending', 0, 5, ?, ?, 86400)",
                    ('{"kind":"note"}', now, now))
                connection.commit()
            finally:
                connection.close()

            upgraded = Outbox(path)
            claimed = upgraded.claim_due()[0]

            self.assertEqual(claimed["payload"], {"kind": "note"})
            self.assertEqual(claimed["status"], "claimed")

    def test_failed_delivery_nacks_and_dead_letters_at_limit(self):
        with tempfile.TemporaryDirectory() as directory:
            outbox = Outbox(os.path.join(directory, "outbox.sqlite3"))
            entry_id = outbox.enqueue({"kind": "note"}, max_attempts=1)

            result = deliver_due(outbox, lambda _entry: False, lambda: False)

            self.assertEqual(result["nacked"], 1)
            self.assertEqual(outbox.get(entry_id)["status"], "dead")
            self.assertEqual(outbox.get(entry_id)["attempts"], 1)

    def test_expiry_sweeps_only_after_an_active_claim_lease_ends(self):
        with tempfile.TemporaryDirectory() as directory:
            outbox = Outbox(os.path.join(directory, "outbox.sqlite3"))
            entry_id = outbox.enqueue(
                {"kind": "note"}, expire_after_s=1)
            created_at = outbox.get(entry_id)["created_at"]
            claim_time = created_at + 0.1
            outbox.claim_due(now=claim_time)

            self.assertEqual(
                outbox.sweep_expired(now=created_at + 2), 0)
            self.assertEqual(
                outbox.sweep_expired(
                    now=claim_time + CLAIM_LEASE_SECONDS + 1), 1)
            self.assertEqual(outbox.get(entry_id)["status"], "expired")


if __name__ == "__main__":
    unittest.main()
