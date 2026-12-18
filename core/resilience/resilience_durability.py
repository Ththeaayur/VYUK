"""RL-4.x task durability: mechanism evidence, NOT a second engine
(wave 25, plan §5.18).

Three pieces, each in its OWN file (INV-8):
- RL-4.2 in-house idempotency-key effect ledger (exactly-once by key).
  The ``exactly-once`` PyPI package's repo LICENSE read stays owed, but
  the in-house pattern is unaffected by it.
- RL-4.3 saga / compensation SPEC for reversible tool classes: a
  registry for reversible classes ONLY, plus a WAL-backed spec store.
  ``agent-saga``'s repo LICENSE read stays owed and gates any code
  pilot — this build ships the spec + registry, not the package.
- The FENCE module: a replay entry point routing every replayed step
  through an injected funnel callable with a failsafe check per step
  (Fence 1, INV-7). Steps are funnelled individually; there is no
  workflow loop, no scheduler, and no engine here.

Fence 2 (INV-5): durability lives OUTSIDE the executor. The one durable
engine in the programme is the TC-1 checkpoint build (Waves 1/8, D-27);
RL-4 is its mechanism evidence, not a second engine. Temporal /
Restate / Hatchet shipped forms are EXCLUDED (BSL / server / fit) and
appear here as spec notes only, never as code.

DBOS (RL-4.1): NO dbos import, NO dependency, NO DBOS code in this
build. The fence + ledger above are the substrate a DBOS-library pilot
would plug into. The pilot plan (documented, not built): import dbos
with its SQLite default and no server, against both fences, with
acceptance = one plan class surviving kill -9 / power-cut and resuming
without double-acting, proven by the RL-6.6 kill harness first.
DBOS-as-workflow ("agent loop = workflow") is REJECTED as a shape: it
would be a second orchestration owner (INV-13 / INV-2). RL-1.4
Huey-class schedulers are NOT built: one scheduler story is decided in
Wave 8 under BN-8 consolidation (D-27).
"""

from __future__ import annotations

import json
import os
import sqlite3
import time

from .. import store_base

EFFECT_LEDGER_FILENAME = "rl_effects.sqlite3"
SAGA_FILENAME = "rl_sagas.sqlite3"


def _apply_pragmas(con: sqlite3.Connection) -> None:
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=FULL")


def _ensure_ledger_schema(con: sqlite3.Connection) -> None:
    con.execute(
        "CREATE TABLE IF NOT EXISTS effects ("
        "key TEXT PRIMARY KEY, outcome TEXT NOT NULL)")
    # Claim-before-dispatch tombstones (Tier 4 H4): a key claimed
    # here means an effect is in flight; a crash between the effect
    # and its record still leaves a key, so a later replay skips it
    # instead of double-acting.
    con.execute(
        "CREATE TABLE IF NOT EXISTS effect_claims ("
        "key TEXT PRIMARY KEY, claimed_at REAL NOT NULL)")


class EffectLedger:
    """RL-4.2 idempotency-key effect ledger in its OWN file.

    Exactly-once semantics by key: recording an already-known key
    returns the ORIGINAL outcome and records nothing new, so a replay
    after a crash can never double-act. Outcomes are JSON only, never
    pickle.
    """

    def __init__(self, db_path: str):
        store_base.refuse_assistant_db(db_path, what="effect ledger")
        self.db_path = str(db_path)
        directory = os.path.dirname(os.path.abspath(self.db_path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        con = store_base.connect(
            self.db_path,
            pragmas=("PRAGMA journal_mode=WAL",
                     "PRAGMA synchronous=FULL"))
        try:
            _ensure_ledger_schema(con)
            con.commit()
        finally:
            con.close()

    def _connect(self) -> sqlite3.Connection:
        con = store_base.connect(
            self.db_path,
            pragmas=("PRAGMA journal_mode=WAL",
                     "PRAGMA synchronous=FULL"))
        _ensure_ledger_schema(con)
        return con

    def claim_effect(self, key: str, stale_after: float | None = None) -> dict:
        """Atomically claim a key BEFORE dispatch (Tier 4 H4).

        Returns {"claimed": True} on first claim, {"claimed": False}
        when the key was already recorded or already claimed. The
        claim is an INSERT-or-fail, so two concurrent claimants
        cannot both win, and a crash between effect and record
        still leaves a key behind. With ``stale_after`` seconds, a
        claim older than that (its owner crashed or abandoned the
        dispatch) may be stolen exactly once; without it a claim
        never expires.
        """
        con = self._connect()
        try:
            con.isolation_level = None
            con.execute("BEGIN IMMEDIATE")
            try:
                row = con.execute(
                    "SELECT 1 FROM effects WHERE key = ?",
                    (str(key),)).fetchone()
                if row is not None:
                    con.execute("COMMIT")
                    return {"claimed": False,
                            "reason": "already-recorded"}
                cur = con.execute(
                    "INSERT OR IGNORE INTO effect_claims "
                    "(key, claimed_at) VALUES (?, ?)",
                    (str(key), time.time()))
                if cur.rowcount == 1:
                    con.execute("COMMIT")
                    return {"claimed": True}
                if stale_after is not None:
                    row = con.execute(
                        "SELECT claimed_at FROM effect_claims "
                        "WHERE key = ?", (str(key),)).fetchone()
                    if row is not None and \
                            time.time() - float(row[0]) > stale_after:
                        cur = con.execute(
                            "UPDATE effect_claims SET claimed_at = ? "
                            "WHERE key = ? AND claimed_at = ?",
                            (time.time(), str(key), row[0]))
                        if cur.rowcount == 1:
                            con.execute("COMMIT")
                            return {"claimed": True,
                                    "reason": "stale-claim-stolen"}
                con.execute("COMMIT")
                return {"claimed": False, "reason": "already-claimed"}
            except BaseException:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
        finally:
            con.close()

    def release_effect_claim(self, key: str) -> bool:
        """Drop an in-flight claim whose dispatch did not land, so
        a later retry may claim and dispatch. A recorded effect is
        never touched: when an outcome stands for the key the
        claim row is already spent and this returns False."""
        con = self._connect()
        try:
            con.isolation_level = None
            con.execute("BEGIN IMMEDIATE")
            try:
                row = con.execute(
                    "SELECT 1 FROM effects WHERE key = ?",
                    (str(key),)).fetchone()
                if row is not None:
                    con.execute("COMMIT")
                    return False
                cur = con.execute(
                    "DELETE FROM effect_claims WHERE key = ?",
                    (str(key),))
                con.execute("COMMIT")
                return cur.rowcount == 1
            except BaseException:
                try:
                    con.execute("ROLLBACK")
                except Exception:
                    pass
                raise
        finally:
            con.close()

    def record_effect(self, key: str, outcome: dict) -> dict:
        """Record an effect, or return the original if the key exists.

        Returns {"recorded": True, "outcome": outcome} on first write,
        {"recorded": False, "outcome": original} on a replayed key.
        """
        try:
            blob = json.dumps(outcome)
        except (TypeError, ValueError) as exc:
            raise TypeError("effect outcomes must be JSON-serialisable"
                            ) from exc
        con = self._connect()
        try:
            cur = con.execute(
                "INSERT OR IGNORE INTO effects (key, outcome) "
                "VALUES (?, ?)", (key, blob))
            # The outcome now stands for the key; the in-flight
            # claim (if any) is spent.
            con.execute("DELETE FROM effect_claims WHERE key = ?", (key,))
            con.commit()
            if cur.rowcount == 1:
                return {"recorded": True, "outcome": outcome}
            row = con.execute(
                "SELECT outcome FROM effects WHERE key = ?",
                (key,)).fetchone()
        finally:
            con.close()
        outcome = store_base.try_load_row_json(
            row[0], None, expect=dict)
        if outcome is None:
            return {"recorded": False, "outcome": None,
                    "corrupt": True,
                    "error": "corrupt effect outcome row: the "
                             "stored JSON is unreadable"}
        return {"recorded": False, "outcome": outcome}

    def get_effect(self, key: str) -> dict | None:
        con = self._connect()
        try:
            row = con.execute(
                "SELECT outcome FROM effects WHERE key = ?",
                (key,)).fetchone()
        finally:
            con.close()
        if not row:
            return None
        outcome = store_base.try_load_row_json(
            row[0], None, expect=dict)
        if outcome is None:
            return {"corrupt": True,
                    "error": "corrupt effect outcome row: the "
                             "stored JSON is unreadable"}
        return outcome

    def list_keys(self) -> list:
        con = self._connect()
        try:
            rows = con.execute(
                "SELECT key FROM effects ORDER BY key").fetchall()
        finally:
            con.close()
        return [r[0] for r in rows]


class CompensationRegistry:
    """RL-4.3 compensation registry for REVERSIBLE classes only.

    A spec row names the undo action and its requirements; registering
    a non-reversible class raises ValueError. The spec store is WAL
    backed and lives in its OWN file (INV-8). This is a spec +
    registry, not an execution engine: nothing here runs compensations
    on its own — a compensation runs only as a funnelled step, through
    the same fence as any replay.
    """

    def __init__(self, db_path: str):
        store_base.refuse_assistant_db(db_path, what="saga spec")
        self.db_path = str(db_path)
        directory = os.path.dirname(os.path.abspath(self.db_path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        con = store_base.connect(
            self.db_path,
            pragmas=("PRAGMA journal_mode=WAL",
                     "PRAGMA synchronous=FULL"))
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS saga_specs ("
                "tool_class TEXT PRIMARY KEY, "
                "undo_action TEXT NOT NULL, requires TEXT NOT NULL)")
            con.commit()
        finally:
            con.close()

    def _connect(self) -> sqlite3.Connection:
        return store_base.connect(
            self.db_path,
            pragmas=("PRAGMA journal_mode=WAL",
                     "PRAGMA synchronous=FULL"))

    def register(self, tool_class: str, undo_action: str,
                 requires: dict | None = None,
                 reversible: bool = True, overwrite: bool = False) -> None:
        """Register a compensation spec. Non-reversible classes are
        refused outright: a saga must never promise to undo what it
        cannot undo. Re-registering an existing class is refused
        (Tier 4 L6) unless ``overwrite=True`` — a silent replace
        could swap in a wrong undo action with no warning."""
        if not reversible:
            raise ValueError(
                "refusing non-reversible class in the compensation "
                "registry: %s" % tool_class)
        try:
            blob = json.dumps(requires or {})
        except (TypeError, ValueError) as exc:
            raise TypeError("compensation requirements must be JSON"
                            ) from exc
        con = self._connect()
        try:
            if not overwrite:
                row = con.execute(
                    "SELECT tool_class FROM saga_specs WHERE tool_class = ?",
                    (tool_class,)).fetchone()
                if row is not None:
                    raise ValueError(
                        "compensation spec already registered for %s — "
                        "pass overwrite=True to replace it" % tool_class)
            con.execute(
                "INSERT OR REPLACE INTO saga_specs "
                "(tool_class, undo_action, requires) VALUES (?, ?, ?)",
                (tool_class, undo_action, blob))
            con.commit()
        finally:
            con.close()

    def get(self, tool_class: str) -> dict | None:
        con = self._connect()
        try:
            row = con.execute(
                "SELECT undo_action, requires FROM saga_specs "
                "WHERE tool_class = ?", (tool_class,)).fetchone()
        finally:
            con.close()
        if row is None:
            return None
        requires = store_base.try_load_row_json(
            row[1], None, expect=dict)
        return {"tool_class": tool_class, "undo_action": row[0],
                "requires": requires if requires is not None else {},
                "corrupt": requires is None}

    def list_specs(self) -> list:
        con = self._connect()
        try:
            rows = con.execute(
                "SELECT tool_class, undo_action, requires FROM "
                "saga_specs ORDER BY tool_class").fetchall()
        finally:
            con.close()
        out = []
        for r in rows:
            requires = store_base.try_load_row_json(
                r[2], None, expect=dict)
            out.append({"tool_class": r[0], "undo_action": r[1],
                        "requires": requires
                        if requires is not None else {},
                        "corrupt": requires is None})
        return out


def _default_key(entry) -> str | None:
    """Idempotency key for a replay entry, or None when it has none."""
    if isinstance(entry, dict):
        for field in ("idempotency_key", "key", "id"):
            value = entry.get(field)
            if value is not None:
                return str(value)
    return None


def replay(entries, funnel, is_failsafe_tripped, ledger=None,
           key_fn=None) -> dict:
    """FENCE module: replay entries through the injected funnel.

    Every entry is routed through ``funnel(entry)`` individually, and
    the failsafe predicate is checked before EVERY dispatch (Fence 1,
    INV-7). A trip at the start means zero dispatches; a trip mid
    replay stops delivery at once. A funnel exception counts as a
    failed step, never a crash of the replay. There is no workflow
    loop, no scheduler, and no engine in this function: the funnel
    owns execution, this function only routes and gates (Fence 2,
    INV-5).

    Exactly-once (Tier 4 H3/H4): when ``ledger`` (an
    :class:`EffectLedger`) is given, an entry's idempotency key is
    checked before dispatch and recorded after it. An already
    recorded key is skipped and returns its original outcome; a
    key claimed by an in-flight effect is skipped too, so a crash
    between effect and record can never double-act. An entry with
    no key is refused, never dispatched blind. Without a ledger
    the old behaviour stands (callers that need durability across
    a crash must pass one).
    """
    def _tripped() -> bool:
        try:
            return bool(is_failsafe_tripped())
        except Exception:  # noqa: BLE001 — broken probe: fail closed
            return True

    extract = key_fn or _default_key
    dispatched = []
    for entry in entries:
        if _tripped():
            return {"dispatched": dispatched, "stopped": True,
                    "reason": "failsafe-tripped",
                    "dispatched_count": len(dispatched)}
        if ledger is not None:
            key = extract(entry)
            if key is None:
                dispatched.append({"entry": entry, "ok": False,
                                   "skipped": True,
                                   "reason": "no-idempotency-key"})
                continue
            prior = ledger.get_effect(key)
            if prior is not None:
                dispatched.append({
                    "entry": entry,
                    "ok": bool(prior.get("ok", True))
                    if isinstance(prior, dict) else True,
                    "skipped": True, "outcome": prior,
                    "reason": "already-recorded"})
                continue
            claim = ledger.claim_effect(key)
            if not claim.get("claimed"):
                dispatched.append({"entry": entry, "ok": False,
                                   "skipped": True,
                                   "reason": "already-claimed"})
                continue
            try:
                ok = bool(funnel(entry))
                error = None
            except Exception as exc:  # noqa: BLE001 — funnel failure
                ok = False
                error = str(exc)
            outcome = {"ok": ok}
            if error is not None:
                outcome["error"] = error
            try:
                ledger.record_effect(key, outcome)
            except Exception as exc:  # noqa: BLE001 — claim still stands
                dispatched.append({"entry": entry, "ok": ok,
                                   "record_failed": str(exc)})
                continue
            dispatched.append({"entry": entry, "ok": ok})
            continue
        try:
            ok = bool(funnel(entry))
        except Exception:  # noqa: BLE001 — funnel failure is a step
            ok = False
        dispatched.append({"entry": entry, "ok": ok})
    return {"dispatched": dispatched, "stopped": False,
            "reason": "complete",
            "dispatched_count": len(dispatched)}
