"""RL-1.2/1.3 durable outbox (Resilience track, wave 25, plan §5.18).

SQLite-backed outbox in its OWN file (INV-8: never ``assistant.db``).
Native, superseding the LiteQueue / persist-queue dependencies: no
LiteQueue import (its packaged-Python >=3.12 check is moot) and no
persist-queue import — pickle-default queues are EXCLUDED, this outbox
serialises JSON only, never pickle.

Semantics (documented, tested):
- enqueue: JSON payload only (non-serialisable input raises TypeError).
- ack: removes an entry from the pending set (marks it acked, never
  deletes the row — the row stays auditable).
- nack: requeues with an attempts counter and a delay. ``retry_expired``
  semantics: an entry that stays pending past ``expire_after_s`` since
  enqueue is swept to ``expired`` by :meth:`Outbox.sweep_expired` — still
  stored, never silently dropped.
- max attempts reached on nack: the entry goes to ``dead`` (dead-lettered,
  still stored and listable), never dropped.
- breaker-open means QUEUE, don't drop: :func:`deliver_due` dispatches
  nothing while the breaker is open and leaves every entry pending.
- claims are committed before dispatch, so concurrent delivery passes
  cannot dispatch the same live claim. A crashed worker's claim expires
  after a bounded lease; the effect ledger (checked before dispatch,
  recorded before the ack) makes delivery exactly-once per
  idempotency key across that boundary, not at-least-once.
- Fence 1 (INV-7): delivery goes to an injected funnel callable and the
  failsafe predicate is checked before EVERY dispatch. A tripped failsafe
  means zero dispatches, including mid-replay (delivery stops at once).
  The funnel is injected, never an engine: there is no workflow loop
  here, only a single pass over due entries.
"""

from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid

from .. import store_base
from .resilience_durability import EFFECT_LEDGER_FILENAME, EffectLedger

OUTBOX_FILENAME = "rl_outbox.sqlite3"

STATUS_PENDING = "pending"
STATUS_CLAIMED = "claimed"
STATUS_ACKED = "acked"
STATUS_DEAD = "dead"
STATUS_EXPIRED = "expired"
CLAIM_LEASE_SECONDS = 300.0
MAX_DELIVERIES_PER_PASS = 100


def _apply_pragmas(con: sqlite3.Connection) -> None:
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=FULL")


def _breaker_open(breaker) -> bool:
    """Duck-typed breaker check: ``is_open()`` wins, else ``allow()``.

    Fail closed (Tier 4 L13): a non-callable ``is_open`` attribute
    or a breaker that raises on read counts as OPEN, never as a
    green light to dispatch."""
    if breaker is None:
        return False
    try:
        if hasattr(breaker, "is_open"):
            if not callable(breaker.is_open):
                return True
            return bool(breaker.is_open())
        if hasattr(breaker, "allow"):
            if not callable(breaker.allow):
                return True
            return not bool(breaker.allow())
    except Exception:  # noqa: BLE001 — unreadable breaker is open
        return True
    return False


def _tripped(is_failsafe_tripped) -> bool:
    """Failsafe predicate, wrapped: an exception counts as tripped
    (Tier 4 L14 — a broken probe never un-trips)."""
    try:
        return bool(is_failsafe_tripped())
    except Exception:  # noqa: BLE001 — broken probe: fail closed
        return True


def _ledger_for(outbox):
    """Effect ledger stored beside the outbox file, or None when the
    outbox has no filesystem path (e.g. a test fake)."""
    db_path = getattr(outbox, "db_path", None)
    if not db_path:
        return None
    directory = os.path.dirname(os.path.abspath(str(db_path)))
    return EffectLedger(os.path.join(directory, EFFECT_LEDGER_FILENAME))


def _payload_key(entry: dict) -> str:
    """Idempotency key for an outbox entry: the payload's explicit
    key when it carries one, else the stable outbox row id — the
    same row is never two different effects."""
    payload = entry.get("payload") or {}
    if isinstance(payload, dict):
        for field in ("idempotency_key", "key", "id"):
            value = payload.get(field)
            if value is not None:
                return "payload:%s" % value
    return "outbox:%s" % entry.get("id")


class Outbox:
    """A durable JSON outbox in one SQLite file."""

    def __init__(self, db_path: str):
        store_base.refuse_assistant_db(db_path, what="outbox")
        self.db_path = str(db_path)
        directory = os.path.dirname(os.path.abspath(self.db_path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        con = store_base.connect(
            self.db_path,
            pragmas=("PRAGMA journal_mode=WAL",
                     "PRAGMA synchronous=FULL"))
        try:
            con.execute("BEGIN IMMEDIATE")
            con.execute(
                "CREATE TABLE IF NOT EXISTS outbox ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, "
                "payload TEXT NOT NULL, "
                "status TEXT NOT NULL DEFAULT 'pending', "
                "attempts INTEGER NOT NULL DEFAULT 0, "
                "max_attempts INTEGER NOT NULL DEFAULT 5, "
                "available_at REAL NOT NULL, "
                "created_at REAL NOT NULL, "
                "expire_after_s REAL NOT NULL DEFAULT 86400.0, "
                "claim_token TEXT, "
                "claim_until REAL)")
            columns = {
                row[1] for row in con.execute("PRAGMA table_info(outbox)")
            }
            if "claim_token" not in columns:
                con.execute("ALTER TABLE outbox ADD COLUMN claim_token TEXT")
            if "claim_until" not in columns:
                con.execute("ALTER TABLE outbox ADD COLUMN claim_until REAL")
            con.execute(
                "CREATE INDEX IF NOT EXISTS outbox_due_idx "
                "ON outbox (status, available_at, id)")
            con.commit()
            self._migrate_wall_clocks()
        finally:
            con.close()

    def _migrate_wall_clocks(self) -> None:
        """One-time migration for pre-fix rows (Tier 4 M6).

        Before this fix ``available_at``/``claim_until`` were wall
        clock; now they are monotonic. A wall value is ~1.7e9, far
        beyond any legitimate monotonic delay, so rows whose stamps
        sit more than a day past the monotonic clock are re-based:
        the remaining wall delay is preserved, measured from now.
        Runs on every open (idempotent: migrated rows are already
        monotonic and never match the threshold again).
        """
        wall_now = time.time()
        mono_now = time.monotonic()
        threshold = mono_now + 86400.0
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            for row in con.execute(
                    "SELECT id, available_at FROM outbox "
                    "WHERE available_at > ?", (threshold,)).fetchall():
                remaining = max(0.0, row[1] - wall_now)
                con.execute("UPDATE outbox SET available_at = ? WHERE id = ?",
                            (mono_now + remaining, row[0]))
            for row in con.execute(
                    "SELECT id, claim_until FROM outbox "
                    "WHERE status = 'claimed' AND claim_until IS NOT NULL "
                    "AND claim_until > ?", (threshold,)).fetchall():
                remaining = max(0.0, row[1] - wall_now)
                con.execute("UPDATE outbox SET claim_until = ? WHERE id = ?",
                            (mono_now + remaining, row[0]))
            con.commit()
        finally:
            con.close()

    def _connect(self) -> sqlite3.Connection:
        return store_base.connect(
            self.db_path,
            pragmas=("PRAGMA journal_mode=WAL",
                     "PRAGMA synchronous=FULL"))

    def enqueue(self, payload: dict, max_attempts: int = 5,
                delay_s: float = 0.0,
                expire_after_s: float = 86400.0) -> int:
        """Store a JSON payload as pending. Returns the entry id.

        ``available_at`` is a monotonic instant (durations are
        monotonic in this track); ``created_at`` stays wall clock
        for audit, and expiry is measured from it.
        """
        try:
            blob = json.dumps(payload)
        except (TypeError, ValueError) as exc:
            raise TypeError("outbox payloads must be JSON-serialisable") from exc
        now = time.time()
        available_at = time.monotonic() + delay_s
        con = self._connect()
        try:
            cur = con.execute(
                "INSERT INTO outbox (payload, status, attempts, "
                "max_attempts, available_at, created_at, expire_after_s) "
                "VALUES (?, 'pending', 0, ?, ?, ?, ?)",
                (blob, max_attempts, available_at, now, expire_after_s))
            con.commit()
            return int(cur.lastrowid)
        finally:
            con.close()

    def get(self, entry_id: int) -> dict | None:
        con = self._connect()
        try:
            row = con.execute(
                "SELECT id, payload, status, attempts, max_attempts, "
                "available_at, created_at, expire_after_s FROM outbox "
                "WHERE id = ?", (entry_id,)).fetchone()
        finally:
            con.close()
        if row is None:
            return None
        payload = store_base.try_load_row_json(row[1], None)
        return {"id": row[0],
                "payload": payload if payload is not None
                else store_base.unreadable_payload("outbox payload"),
                "corrupt": payload is None, "status": row[2],
                "attempts": row[3], "max_attempts": row[4],
                "available_at": row[5], "created_at": row[6],
                "expire_after_s": row[7]}

    def claim_due(self, limit: int = 100, now: float | None = None,
                  now_mono: float | None = None) -> list:
        """Atomically lease due entries, oldest first.

        A claimed entry is unavailable to other delivery passes until it is
        acked/nacked or its lease expires. Expired claims return to pending;
        the private token fences stale workers from acking a later claim.

        ``now`` is the wall-clock stamp used for the created_at-based
        expiry check; ``now_mono`` is the monotonic stamp used for
        ``available_at``/``claim_until`` lease arithmetic (durations
        are monotonic in this track). When only ``now`` is given it
        drives both, so tests can still simulate time passage with a
        single stamp; production callers pass neither and both clocks
        are read live.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("claim limit must be a positive integer")
        wall_stamp = time.time() if now is None else now
        mono_stamp = (time.monotonic() if now_mono is None and now is None
                      else (now_mono if now_mono is not None else now))
        claim_token = uuid.uuid4().hex
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            con.execute(
                "UPDATE outbox SET status = CASE "
                "WHEN created_at + expire_after_s <= ? THEN 'expired' "
                "ELSE 'pending' END, claim_token = NULL, claim_until = NULL "
                "WHERE status = 'claimed' AND "
                "(claim_until IS NULL OR claim_until <= ?)",
                (wall_stamp, mono_stamp))
            rows = con.execute(
                "SELECT id, payload, status, attempts, max_attempts, "
                "available_at, created_at, expire_after_s FROM outbox "
                "WHERE status = 'pending' AND available_at <= ? "
                "AND attempts < max_attempts ORDER BY id LIMIT ?",
                (mono_stamp, limit)).fetchall()
            ids = [row[0] for row in rows]
            if ids:
                placeholders = ",".join("?" for _ in ids)
                cur = con.execute(
                    "UPDATE outbox SET status = 'claimed', claim_token = ?, "
                    "claim_until = ? WHERE status = 'pending' "
                    f"AND id IN ({placeholders})",
                    (claim_token, mono_stamp + CLAIM_LEASE_SECONDS, *ids))
                if cur.rowcount != len(ids):
                    raise RuntimeError("outbox claim changed inside its write transaction")
                rows = con.execute(
                    "SELECT id, payload, status, attempts, max_attempts, "
                    "available_at, created_at, expire_after_s FROM outbox "
                    "WHERE claim_token = ? ORDER BY id",
                    (claim_token,)).fetchall()
            entries = []
            for row in rows:
                payload = store_base.try_load_row_json(row[1], None)
                if payload is None:
                    con.execute(
                        "UPDATE outbox SET status = 'dead', "
                        "claim_token = NULL, claim_until = NULL "
                        "WHERE id = ?", (row[0],))
                    continue
                entries.append(
                    {"id": row[0], "payload": payload,
                     "status": row[2], "attempts": row[3],
                     "max_attempts": row[4],
                     "available_at": row[5],
                     "created_at": row[6],
                     "expire_after_s": row[7],
                     "_claim_token": claim_token})
            con.commit()
        finally:
            con.close()
        return entries

    def ack(self, entry_id: int, claim_token: str | None = None) -> bool:
        con = self._connect()
        try:
            if claim_token is None:
                cur = con.execute(
                    "UPDATE outbox SET status = 'acked', claim_token = NULL, "
                    "claim_until = NULL WHERE id = ? AND status = 'pending'",
                    (entry_id,))
            else:
                cur = con.execute(
                    "UPDATE outbox SET status = 'acked', claim_token = NULL, "
                    "claim_until = NULL WHERE id = ? AND status = 'claimed' "
                    "AND claim_token = ?", (entry_id, claim_token))
            con.commit()
            return cur.rowcount == 1
        finally:
            con.close()

    def nack(self, entry_id: int, delay_s: float = 60.0,
             claim_token: str | None = None) -> str:
        """Requeue an owned entry with attempts+1; at max attempts it goes
        dead (dead-lettered, still stored). Returns the new status."""
        con = self._connect()
        try:
            con.execute("BEGIN IMMEDIATE")
            if claim_token is None:
                row = con.execute(
                    "SELECT attempts, max_attempts, available_at FROM outbox "
                    "WHERE id = ? AND status = 'pending'", (entry_id,)
                ).fetchone()
                old_status = STATUS_PENDING
            else:
                row = con.execute(
                    "SELECT attempts, max_attempts, available_at FROM outbox "
                    "WHERE id = ? AND status = 'claimed' AND claim_token = ?",
                    (entry_id, claim_token)).fetchone()
                old_status = STATUS_CLAIMED
            if row is None:
                raise ValueError("only an entry owned by this delivery can be nacked")
            attempts = row[0] + 1
            if attempts >= row[1]:
                status = STATUS_DEAD
                available_at = row[2]
            else:
                status = STATUS_PENDING
                available_at = time.monotonic() + delay_s
            if claim_token is None:
                cur = con.execute(
                    "UPDATE outbox SET status = ?, attempts = ?, "
                    "available_at = ?, claim_token = NULL, claim_until = NULL "
                    "WHERE id = ? AND status = ?",
                    (status, attempts, available_at, entry_id, old_status))
            else:
                cur = con.execute(
                    "UPDATE outbox SET status = ?, attempts = ?, "
                    "available_at = ?, claim_token = NULL, claim_until = NULL "
                    "WHERE id = ? AND status = ? AND claim_token = ?",
                    (status, attempts, available_at, entry_id, old_status,
                     claim_token))
            if cur.rowcount != 1:
                raise RuntimeError("outbox entry changed inside its write transaction")
            con.commit()
        finally:
            con.close()
        return status

    def sweep_expired(self, now: float | None = None,
                      now_mono: float | None = None) -> int:
        """Mark overdue pending entries expired. Returns how many moved.

        Expired entries stay in the file (auditable, never silently
        dropped); they are simply no longer claimed as due. ``now``
        is the wall-clock stamp for the created_at-based expiry
        check; ``now_mono`` is the monotonic stamp for the claim
        lease (same dual-stamp rule as :meth:`claim_due`).
        """
        wall_stamp = time.time() if now is None else now
        mono_stamp = (time.monotonic() if now_mono is None and now is None
                      else (now_mono if now_mono is not None else now))
        con = self._connect()
        try:
            cur = con.execute(
                "UPDATE outbox SET status = 'expired', claim_token = NULL, "
                "claim_until = NULL WHERE created_at + expire_after_s <= ? "
                "AND (status = 'pending' OR (status = 'claimed' AND "
                "(claim_until IS NULL OR claim_until <= ?)))",
                (wall_stamp, mono_stamp))
            con.commit()
            return int(cur.rowcount)
        finally:
            con.close()

    def list_by_status(self, status: str) -> list:
        con = self._connect()
        try:
            rows = con.execute(
                "SELECT id, payload, status, attempts, max_attempts, "
                "available_at, created_at, expire_after_s FROM outbox "
                "WHERE status = ? ORDER BY id", (status,)).fetchall()
        finally:
            con.close()
        out = []
        for r in rows:
            payload = store_base.try_load_row_json(r[1], None)
            out.append(
                {"id": r[0],
                 "payload": payload if payload is not None
                 else store_base.unreadable_payload(
                     "outbox payload"),
                 "corrupt": payload is None, "status": r[2],
                 "attempts": r[3], "max_attempts": r[4],
                 "available_at": r[5], "created_at": r[6],
                 "expire_after_s": r[7]})
        return out


def deliver_due(outbox: Outbox, funnel, is_failsafe_tripped,
                breaker=None, ledger=None) -> dict:
    """Deliver due entries through the injected funnel (Fence 1, INV-7).

    ``funnel(entry_dict)`` returns True on success. The failsafe
    predicate is checked before the first dispatch AND before every
    later dispatch: a trip mid-replay stops delivery at once with zero
    further dispatches. A breaker-open verdict queues everything: zero
    dispatches, every entry left pending — and the breaker is
    re-checked before EVERY dispatch, not just once per pass, so a
    breaker that opens mid-pass stops delivery at once. A funnel
    exception counts as a failure (nack), never a crash of the
    delivery pass. This is one pass over due entries, not a retry
    loop: failures requeue with a delay for a LATER pass.

    Exactly-once (Tier 4 H5): every entry is checked against the
    effect ledger (stored beside the outbox file, or the injected
    ``ledger``) by payload idempotency key before dispatch, claimed
    before dispatch, and its outcome recorded before the ack/nack.
    A funnel success whose ack then fails is therefore NOT
    re-delivered on the next pass — the ledger already holds the
    outcome, so the entry is acked without dispatching. A funnel
    failure is recorded too, so a partial effect is never retried
    without re-confirmation: the entry is nacked toward dead-letter
    instead of being dispatched again.
    """
    if _breaker_open(breaker):
        return {"dispatched": 0, "acked": 0, "nacked": 0,
                "claim_lost": 0, "deduped": 0,
                "reason": "breaker-open-queued"}
    if _tripped(is_failsafe_tripped):
        return {"dispatched": 0, "acked": 0, "nacked": 0,
                "claim_lost": 0, "deduped": 0,
                "reason": "failsafe-tripped"}
    if ledger is None:
        ledger = _ledger_for(outbox)
    dispatched = acked = nacked = claim_lost = deduped = 0
    while dispatched + deduped < MAX_DELIVERIES_PER_PASS:
        if _tripped(is_failsafe_tripped):
            return {"dispatched": dispatched, "acked": acked,
                    "nacked": nacked, "claim_lost": claim_lost,
                    "deduped": deduped,
                    "reason": "failsafe-tripped-mid-replay"}
        if _breaker_open(breaker):
            return {"dispatched": dispatched, "acked": acked,
                    "nacked": nacked, "claim_lost": claim_lost,
                    "deduped": deduped, "reason": "breaker-open-mid-replay"}
        claimed = outbox.claim_due(limit=1)
        if not claimed:
            break
        entry = claimed[0]
        claim_token = entry.pop("_claim_token")
        entry["status"] = STATUS_PENDING
        key = _payload_key(entry) if ledger is not None else None
        if ledger is not None:
            prior = ledger.get_effect(key)
            if prior is not None:
                # Already effected: never dispatch again. A recorded
                # success is acked away; a recorded failure is nacked
                # toward dead-letter, never re-dispatched blind.
                prior_ok = (prior.get("ok", True)
                            if isinstance(prior, dict) else True)
                if prior_ok:
                    if outbox.ack(entry["id"], claim_token):
                        acked += 1
                    else:
                        claim_lost += 1
                else:
                    try:
                        outbox.nack(entry["id"], claim_token=claim_token)
                    except ValueError:
                        claim_lost += 1
                    else:
                        nacked += 1
                deduped += 1
                continue
            claim = ledger.claim_effect(key)
            if not claim.get("claimed"):
                # In flight elsewhere / crashed between claim and
                # record: the effect may already have happened, so
                # do not dispatch — nack toward dead-letter for a
                # human to review instead of risking a double-act.
                try:
                    outbox.nack(entry["id"], claim_token=claim_token)
                except ValueError:
                    claim_lost += 1
                else:
                    nacked += 1
                deduped += 1
                continue
        dispatched += 1
        try:
            ok = bool(funnel(entry))
        except Exception:  # noqa: BLE001 — funnel failure is a nack
            ok = False
        if ledger is not None:
            try:
                ledger.record_effect(key, {"ok": ok})
            except Exception:  # noqa: BLE001 — claim still stands
                claim_lost += 1
                continue
        if ok:
            if outbox.ack(entry["id"], claim_token):
                acked += 1
            else:
                # Ack lost, but the outcome is already in the ledger:
                # the next pass dedupes this entry instead of
                # delivering it twice.
                claim_lost += 1
        else:
            try:
                outbox.nack(entry["id"], claim_token=claim_token)
            except ValueError:
                claim_lost += 1
            else:
                nacked += 1
    return {"dispatched": dispatched, "acked": acked, "nacked": nacked,
            "claim_lost": claim_lost, "deduped": deduped,
            "reason": "claim-lost" if claim_lost else "complete"}
