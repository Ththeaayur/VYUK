"""Q10 single playbook store — ONE store for goal + finance playbooks (stdlib only).

Supersedes (Q10 ruling, owner-approved for this version build), with
NO transition shims (Q1 clean break — callers moved, duplicates removed):

* core/j9_playbook_w2.py — goal entries: proven steps only, deletion
  refusal, proof job ids (J9, NON-DELETION core).
* core/fl_playbook_v574.py — finance bullets: helpful/harmful counters,
  dedupe by normalised text, curation from caller-supplied traces.
* core/playbook_store_p2.py — J9-only persistence.

One file, two namespaces, and the lookup rule that made the old
single-store decision safe is PRESERVED under Q10: the merge unifies
storage, not lookup. planner.run_goal's playbook lookup pulls goal
entries ONLY, never finance bullets, so one goal can never pull two
playbooks' steps; the finance tools use bullets ONLY, never goal
entries. A goal entry and a finance bullet may share a name/text
without colliding — they live in different namespaces.

Goal side (J9 rules, moved verbatim):
* An entry is reusable only when it carries a field-proof job id
  (proof supplied by the caller, never asserted here).
* Any step whose tool or description is a deletion (delete, remove,
  trash, purge, wipe, erase, uninstall) REFUSES the whole entry at
  add time, and the same check runs again on load — a hand-edited
  file cannot smuggle a deletion step past the gate.
* The store never executes anything; it returns step lists for the
  caller to run through the normal gate stack (C-14 included).

Finance side (FL-4-1 rules, moved verbatim):
* Bullets are local-only learning for THIS user, zero export:
  per-bullet helpful/harmful counters, human-readable and deletable.
  Bullet identity is its normalised text; duplicates merge counters.
* Curation runs offline against CALLER-SUPPLIED frozen traces only;
  this module never captures, watches, or reads any trace store.
* Bullet ids are POSITIONAL (1-based index into the stored list),
  as the finance tools have always used them: callers re-list
  before deleting, the same as any list tool. The leaf's
  list_bullets sorts best-first for display; the stored list
  itself stays in insertion order so ids stay stable across reloads.
* The only shippable claim for the finance side is "no VYUK vendor
  server". ("Nothing leaves by architecture" was REJECTED as written
  for cloud brains and appears nowhere as a claim.)

File format (JSON, versioned, in the app's data directory,
following the existing data-file pattern; the frozen memory
schema/cap is untouched — this is a separate file, not a
memory store):

    {"version": 2, "entries": {name: {"steps": [...],
     "proof_job_id": "...", "proven": true}},
     "bullets": [{"text": "...", "source": "...",
     "helpful": 0, "harmful": 0}]}

Version 1 files (goal entries only, as written by the old
playbook_store_p2) still load: entries load identically,
bullets come back empty. A version 1 file never gains bullets
from the loader itself — bullets arrive only from a finance
write or from the legacy finance file (below).

Legacy finance file: an older install kept finance bullets in
data/finance_playbook.json (version 1, {"bullets": [...]}).
When the single-store file has NO bullets section (missing
file, or a version 1 file) and that legacy file exists, its
bullets are imported on load (same sanitisation the old
finance loader applied) with a note. The legacy file is left
untouched — never overwritten, never deleted — so the import
is re-runnable and no user data is destroyed by the merge.
A corrupt or unsupported single-store file degrades to EMPTY
with a note and is left untouched (no legacy import there:
a corrupt file is evidence, not an invitation to guess).
A corrupt/unsupported file is quarantined to a
<name>.corrupt-<timestamp> copy on load, and a file whose
format version is NEWER than supported is never overwritten
by a save (B-M2).

Persistence rules, inherited from both predecessors:
* A corrupted, missing, or malformed file fails to an EMPTY
  store with an honest note, never to a guessed entry and
  never to a crash. The file is not overwritten on a failed
  load (the evidence is preserved for inspection); the next
  successful save replaces it with valid content.
* Writes are atomic (temporary file + os.replace) so a crash
  mid-save cannot leave a half-written store.
* Goal adds and proof-setting save atomically; reuse never
  writes. Saving never breaks adding: if a save fails, the
  entry is still in memory and the failure is recorded on
  ``last_save_error`` (and returned in the add result's
  ``persisted`` flag) instead of raising.
* Finance mutations do NOT auto-save (the finance tools save
  explicitly per call, as they always did, via ``save()``);
  goal mutations do auto-save (as the old persistent store
  did). During bulk load, saving is suppressed so one load
  does not rewrite the file once per entry.

B17 (learning across tasks, 2026-11-07): the store gains
two additive, backward-compatible extensions — the file
format stays version 2, old files load identically:

* A goal entry may carry a ``failure`` note: a task that
  failed records its lesson as an UNPROVEN entry naming what
  failed (``add(..., failure=reason)``). An unproven entry is
  never reusable, so a failure lesson is recorded, never
  silently dropped, and never re-run. A later success for
  the same goal overwrites it with a proven entry.
* A lesson that fails on reuse is STRUCK (``strike(name,
  reason)``): the entry is demoted to unproven, its proof
  cleared, and the struck (name, proof_job_id) pair is
  persisted in a top-level ``struck`` list. ``add()`` and
  ``set_proof()`` refuse to re-prove a struck pair — a
  lesson is never trusted again on the SAME evidence (a new
  proof, from a new task run, may prove it again). The J9
  deletion refusal and the exact/case-insensitive reuse
  matching are unchanged.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

_FORMAT_VERSION = 2
_LEGACY_FORMAT_VERSION = 1
_DEFAULT_FILENAME = "playbooks.json"
_LEGACY_FILENAME = "finance_playbook.json"

_DELETION_WORDS = ("delete", "remove", "trash", "purge", "wipe",
                   "erase", "uninstall")


def _normalise(text):
    return re.sub(r"\s+", " ", text.strip().casefold())


def _fallback_data_dir() -> Path:
    """B-L1: when the DATA_DIR import fails, fall back to the
    per-user app-data dir (%LOCALAPPDATA%/VYUK/data on Windows)
    — never to a tree-relative data/ path, which in a frozen
    build lands next to the exe (likely read-only / wrong) and
    makes playbooks silently "disappear"."""
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "VYUK" / "data"
    return Path.home() / "AppData" / "Local" / "VYUK" / "data"

def table_reliability(table: dict) -> float | None:
    """A table's reliability (§4a D-M3): the hit rate across
    its tells, weighted by attempts. None when no tell has
    attempts yet — no attempts is no measurement, not zero."""
    if not isinstance(table, dict):
        return None
    hits = 0
    total = 0
    for tell in (table.get("tells") or []):
        if not isinstance(tell, dict):
            continue
        stats = tell.get("stats") or {}
        n = int(stats.get("n") or 0)
        hits += int(stats.get("hit") or 0)
        total += n
    if total == 0:
        return None
    return hits / total


def default_playbook_path() -> Path:
    """The store file in the app's data directory."""
    try:
        from ..profiles import profile_store_path

        return profile_store_path(_DEFAULT_FILENAME)
    except Exception:  # noqa: BLE001 — config import must not break the store
        return _fallback_data_dir() / _DEFAULT_FILENAME


def legacy_finance_path() -> Path:
    """The pre-Q10 finance-bullets file, if an older install wrote one."""
    try:
        from ..profiles import profile_store_path

        return profile_store_path(_LEGACY_FILENAME)
    except Exception:  # noqa: BLE001 — config import must not break the store
        return _fallback_data_dir() / _LEGACY_FILENAME


def _quarantine_file(path: Path) -> Path | None:
    """B-M2: copy a corrupt/unsupported store file aside to
    <name>.corrupt-<timestamp> (never delete, never overwrite
    an earlier quarantine) before any save can replace it.
    Returns the quarantine path, or None when the copy failed."""
    try:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        dest = path.with_name(f"{path.name}.corrupt-{stamp}")
        counter = 1
        while dest.exists():
            counter += 1
            dest = path.with_name(
                f"{path.name}.corrupt-{stamp}-{counter}")
        shutil.copy2(str(path), str(dest))
        return dest
    except OSError:
        return None


@dataclass(frozen=True)
class PlaybookEntry:
    name: str
    steps: tuple
    proof_job_id: str = ""
    proven: bool = False
    # B17: the failure a lesson records, or "". A failure
    # lesson is an unproven entry whose failure names what
    # failed; a struck lesson carries the strike reason here.
    failure: str = ""


class PlaybookStore:
    """ONE store: J9 goal entries + finance bullets, two namespaces."""

    def __init__(self, path=None):
        self._goal_entries: dict[str, PlaybookEntry] = {}
        self.refusals: list[str] = []
        self._bullets: list[dict] = []
        # B17: struck (name, proof_job_id, reason) records —
        # a lesson demoted after failing on reuse. Persisted
        # in the store file's top-level "struck" list, so a
        # struck proof can never re-prove the lesson, even
        # across a restart (see strike()).
        self._struck: list[dict] = []
        # Phase 22 (§4a): moveset tables — one versioned record
        # per (app, opponent), keyed "app/opponent". A table is
        # DATA, never code: tells + timing windows + stats. The
        # proven-only contract of the lesson namespace is
        # unchanged — a table is recalled only when proven.
        self._movesets: dict[str, dict] = {}
        self._path = Path(path) if path is not None else default_playbook_path()
        self.last_save_error: str | None = None
        self.last_load_notes: list[str] = []
        self._saving_suppressed = False
        # B-L2: whole-file rewrites race without a lock (last
        # os.replace wins, the other writer's entries vanish).
        # RLock: load() calls add(), add() calls _save_quietly().
        self._lock = threading.RLock()

    # -- goal namespace (J9, verbatim rules) --

    @property
    def _entries(self):
        """Goal entries dict (the old store exposed this name)."""
        return self._goal_entries

    @staticmethod
    def _is_deletion(step: dict) -> bool:
        tool = str(step.get("tool", "")).lower()
        desc = str(step.get("description", "")).lower()
        return any(w in tool or w in desc for w in _DELETION_WORDS)

    def _is_struck(self, name: str, proof_job_id: str) -> bool:
        """B17: was this (name, proof) pair struck after a
        failed reuse? A struck pair is never trusted again
        on the same evidence."""
        if not proof_job_id:
            return False
        return any(s.get("name") == name
                   and s.get("proof_job_id") == proof_job_id
                   for s in self._struck)

    def add(self, name: str, steps: list, *,
            proof_job_id: str = "", failure: str = "") -> dict:
        """Add a goal entry. Deletion steps refuse the whole entry.

        B17: ``failure`` records a failure lesson (an unproven
        entry naming what failed). A struck proof_job_id is
        stored unproven, never re-trusted on the same evidence.

        B-M1: an unproven add NEVER overwrites a proven entry —
        the proven entry (steps + proof_job_id) is kept and the
        failure note is attached to it instead.
        """
        if not name or not steps:
            result = {"added": False, "reason": "name and steps are required"}
            return dict(result, persisted=False)
        if not isinstance(steps, (list, tuple)) or len(steps) > 100:
            result = {"added": False,
                      "reason": "steps must be a list of at most 100 steps"}
            return dict(result, persisted=False)
        for step in steps:
            if not isinstance(step, dict):
                result = {"added": False, "reason": "steps must be dicts"}
                return dict(result, persisted=False)
            if self._is_deletion(step):
                reason = (f"refused: deletion step in entry '{name}' "
                          f"({step}); J9 deletion behaviour is NOT built "
                          f"in Wave 2 (waits on PF-3).")
                self.refusals.append(reason)
                return dict({"added": False, "reason": reason},
                            persisted=False)
        struck = self._is_struck(name, proof_job_id)
        entry = PlaybookEntry(name=name, steps=tuple(steps),
                              proof_job_id="" if struck else proof_job_id,
                              proven=bool(proof_job_id) and not struck,
                              failure=str(failure or ""))
        with self._lock:
            existing = self._goal_entries.get(name)
            if (existing is not None and existing.proven
                    and not entry.proven):
                self._goal_entries[name] = PlaybookEntry(
                    name=existing.name, steps=existing.steps,
                    proof_job_id=existing.proof_job_id, proven=True,
                    failure=str(failure or existing.failure or ""))
                saved = self._save_quietly()
                return dict(
                    {"added": True, "proven": True,
                     "reason": ("kept proven entry: an unproven add "
                                "never overwrites proof; failure note "
                                "attached")},
                    persisted=saved)
            self._goal_entries[name] = entry
            saved = self._save_quietly()
        if struck:
            reason = (f"stored unproven: proof {proof_job_id!r} was struck "
                      f"for {name!r} — never trusted again on that evidence")
        else:
            reason = ("" if entry.proven else
                      "stored unproven: reusable only after a proof job id is set")
        return dict({"added": True, "proven": entry.proven,
                     "reason": reason},
                    persisted=saved)

    def set_proof(self, name: str, proof_job_id: str) -> bool:
        entry = self._goal_entries.get(name)
        if entry is None or not proof_job_id:
            return False
        # B17: a struck proof never re-proves, not even by hand.
        if self._is_struck(name, proof_job_id):
            return False
        with self._lock:
            self._goal_entries[name] = PlaybookEntry(
                name=entry.name, steps=entry.steps,
                proof_job_id=proof_job_id, proven=True,
                failure=entry.failure)
            self._save_quietly()
        return True

    @property
    def struck(self) -> list:
        """B17: struck (name, proof_job_id, reason) records, oldest first."""
        return [dict(s) for s in self._struck]

    def strike(self, name: str, reason: str = "") -> dict:
        """B17: demote a lesson that failed on reuse.

        The entry is demoted to unproven, its proof cleared,
        and the struck (name, proof_job_id) pair is recorded
        persistently — ``add()``/``set_proof()`` refuse to
        re-prove that pair, so the lesson is never trusted
        again on the SAME evidence (a new proof, from a new
        task run, may prove it again). The steps stay recorded
        (what was tried is not erased); the failure note names
        why it was struck. Idempotent: striking an already
        unproven entry keeps it untrusted and records the
        reason. Never raises; returns {"struck", "proof_job_id",
        "reason", "persisted"}.
        """
        entry = self._goal_entries.get(name)
        if entry is None:
            return {"struck": False, "proof_job_id": "",
                    "reason": f"no playbook entry {name!r}",
                    "persisted": False}
        old_proof = entry.proof_job_id
        with self._lock:
            if old_proof and not self._is_struck(name, old_proof):
                self._struck.append({"name": name, "proof_job_id": old_proof,
                                     "reason": str(reason or "")})
            self._goal_entries[name] = PlaybookEntry(
                name=entry.name, steps=entry.steps,
                proof_job_id="", proven=False,
                failure=str(reason or entry.failure or ""))
            saved = self._save_quietly()
        return {"struck": True, "proof_job_id": old_proof,
                "reason": "", "persisted": saved}

    def note_failure(self, name: str, reason: str) -> bool:
        """B17: record a failure note on an entry WITHOUT
        touching its steps, proof, or proven state.

        Used when a goal fails but a PROVEN lesson already
        stands for it: the failure was not in the lesson's
        steps (a lesson-step failure strikes it first), so the
        proof survives and the failure is recorded as a note,
        never by overwriting the lesson. False when there is
        no entry or no reason.
        """
        entry = self._goal_entries.get(name)
        if entry is None or not str(reason or "").strip():
            return False
        with self._lock:
            self._goal_entries[name] = PlaybookEntry(
                name=entry.name, steps=entry.steps,
                proof_job_id=entry.proof_job_id, proven=entry.proven,
                failure=str(reason))
            self._save_quietly()
        return True

    def reuse(self, name: str) -> dict:
        """Return proven steps only; unproven entries are refused."""
        entry = self._goal_entries.get(name)
        if entry is None:
            return {"ok": False, "steps": [],
                    "reason": f"no playbook entry '{name}'"}
        if not entry.proven:
            return {"ok": False, "steps": [],
                    "reason": f"entry '{name}' is unproven; not reusable "
                             f"until a field-proof job id is recorded"}
        return {"ok": True, "steps": list(entry.steps),
                "proof_job_id": entry.proof_job_id, "reason": ""}

    def names(self) -> list:
        return sorted(self._goal_entries)

    # -- Phase 22: moveset tables (§4a) — a record type, not a
    # new store. Keyed by (app, opponent); an opponent change
    # invalidates the table (D-M5). Tables are forgettable per
    # opponent and per tell, and visible with their statistics
    # (D-M4). A table is written UNPROVEN and graduates after
    # 2 verified rounds; reuse() below refuses unproven tables
    # the same way it refuses unproven lessons. --

    @staticmethod
    def moveset_key(app: str, opponent: str) -> str:
        return "%s/%s" % (str(app or "").strip().lower(),
                          str(opponent or "").strip().lower())

    def save_moveset(self, table: dict) -> dict:
        """Store one moveset table (deep-copied). Never raises.
        A table with no app/opponent, or tells that are not a
        list, is refused — a malformed table must never become
        the rule set a live run reads."""
        try:
            if not isinstance(table, dict):
                return {"saved": False,
                        "reason": "a moveset table must be a dict"}
            app = str(table.get("app") or "").strip()
            opponent = str(table.get("opponent") or "").strip()
            if not app or not opponent:
                return {"saved": False,
                        "reason": "a moveset table needs an app and "
                                  "an opponent"}
            if not isinstance(table.get("tells"), list):
                return {"saved": False,
                        "reason": "a moveset table needs a tells list"}
            stored = copy.deepcopy(table)
            stored["app"] = app
            stored["opponent"] = opponent
            stored["version"] = max(1, int(table.get("version") or 1))
            stored["status"] = str(table.get("status") or "unproven")
            key = self.moveset_key(app, opponent)
            self._movesets[key] = stored
            saved = self._save_quietly()
            return {"saved": saved, "key": key,
                    "reason": "" if saved else
                    "table kept in memory; file save failed"}
        except Exception as exc:  # noqa: BLE001 — store never breaks
            return {"saved": False, "reason": f"moveset save failed: {exc}"}

    def get_moveset(self, app: str, opponent: str) -> dict | None:
        """A deep copy of the table, or None. The copy means a
        caller can never mutate the stored table by accident —
        a rewrite goes through save_moveset (version bump)."""
        table = self._movesets.get(self.moveset_key(app, opponent))
        return None if table is None else copy.deepcopy(table)

    def list_movesets(self) -> list:
        """One summary row per table (D-M4 visibility): the
        owner judges a table by these numbers, never blind."""
        rows = []
        for key in sorted(self._movesets):
            table = self._movesets[key]
            tells = table.get("tells") or []
            rows.append({
                "app": table.get("app"),
                "opponent": table.get("opponent"),
                "version": table.get("version"),
                "status": table.get("status"),
                "tells": len(tells),
                "proven_tells": sum(
                    1 for t in tells
                    if isinstance(t, dict)
                    and t.get("status") == "proven"),
                "reliability": table_reliability(table),
            })
        return rows

    def reuse_moveset(self, app: str, opponent: str) -> dict:
        """Proven-only recall for a table (§1c): a table is
        recalled only when proven. An unproven table is refused
        with the practice that would fix it (D-M3)."""
        table = self.get_moveset(app, opponent)
        if table is None:
            return {"ok": False, "table": None,
                    "reason": f"no moveset table for {opponent!r} "
                              f"in {app!r} — practise it first"}
        if table.get("status") != "proven":
            return {"ok": False, "table": table,
                    "reason": f"moveset table for {opponent!r} is "
                              f"{table.get('status')} — practise it "
                              f"first; a run never starts on an "
                              f"unproven table"}
        return {"ok": True, "table": table, "reason": ""}

    def forget_moveset(self, app: str, opponent: str,
                       tell_id: str | None = None) -> bool:
        """Forget a whole table, or one tell in it (D-M4). The
        table version bumps to record the forgetting — history
        is never silently edited."""
        key = self.moveset_key(app, opponent)
        table = self._movesets.get(key)
        if table is None:
            return False
        if tell_id is None:
            del self._movesets[key]
            self._save_quietly()
            return True
        tells = [t for t in (table.get("tells") or [])
                 if isinstance(t, dict)
                 and t.get("id") != tell_id]
        if len(tells) == len(table.get("tells") or []):
            return False
        table["tells"] = tells
        table["version"] = int(table.get("version") or 1) + 1
        self._save_quietly()
        return True

    def strike_moveset(self, app: str, opponent: str,
                       reason: str = "") -> dict:
        """Demote a table that failed definitively (the strike
        discipline, at table grain). The table stays recorded;
        it is never trusted again until re-proven."""
        key = self.moveset_key(app, opponent)
        table = self._movesets.get(key)
        if table is None:
            return {"struck": False,
                    "reason": f"no moveset table for {opponent!r}"}
        table["status"] = "struck"
        table["version"] = int(table.get("version") or 1) + 1
        if reason:
            table["strike_reason"] = str(reason)
        saved = self._save_quietly()
        return {"struck": True, "reason": "", "persisted": saved}

    # -- 10e: fuzzy recall, listing, forget (proven-only, always) --

    @staticmethod
    def _keyword_tokens(text: str) -> set:
        """Stemmed content tokens of a lesson/task name, the same
        shallow stemmer MemoryStore._content_tokens uses
        (core/memory/memory.py:815-833, kept in step deliberately):
        lowercase alnum tokens of length >= 3, one suffix stripped.
        The stemmer is imported from the funnel's token module at
        call time (stdlib-only at import time, like the rest of
        this store); a local copy of the same one-suffix rule is
        the fallback, never a second stemmer to drift."""
        try:
            from ..funnel.toolbox_tokens import stem as _stem
        except Exception:  # noqa: BLE001 — fallback stemmer below
            def _stem(token: str) -> str:
                t = token.lower()
                for suffix in ("ingly", "edly", "ing", "ed", "ies",
                               "es", "er", "s"):
                    if len(t) > len(suffix) + 2 and t.endswith(suffix):
                        if suffix == "ies":
                            return t[: -len(suffix)] + "y"
                        base = t[: -len(suffix)]
                        if suffix in ("ing", "ed") and len(base) >= 2 \
                                and base[-1] == base[-2]:
                            base = base[:-1]
                        return base
                return t

        return {_stem(t) for t in re.findall(
            r"[a-z0-9]+", str(text or "").lower()) if len(t) >= 3}

    @staticmethod
    def _cosine(a, b) -> float:
        """Cosine over two vectors (the toolbox_embeddings math,
        imported when available so the two never drift)."""
        try:
            from ..funnel.toolbox_embeddings import _cosine as _c

            return float(_c(a, b))
        except Exception:  # noqa: BLE001 — pure-Python fallback
            import math as _math

            dot = sum(x * y for x, y in zip(a, b))
            na = _math.sqrt(sum(x * x for x in a)) or 1.0
            nb = _math.sqrt(sum(y * y for y in b)) or 1.0
            return dot / (na * nb)

    def recall(self, query: str, embedder=None,
               embedder_factory=None) -> dict:
        """10e (R4): recall a PROVEN lesson by reworded ask.

        Tiers, in order — exact name, case-insensitive name,
        normalised-keyword overlap, semantic cosine once the
        embedder is available. First tier that matches wins; a
        miss at every tier is an honest miss (the picker runs as
        today), never a guess. Unproven entries are never
        returned, at any tier — recall inherits reuse()'s
        proven-only rule.

        Keyword tier: Jaccard over stemmed content tokens, best
        match wins at >= 0.5. The bar is set where near-misses
        fail: "evening notes" against "morning notes" scores
        1/3 (one shared token of three) and does not match, while
        "do my morning notes" scores 1.0 and "morning notes
        please" scores 2/3. A single-token ask ("notes") against
        "morning notes" scores 1/2 and matches — one shared word
        is the whole ask, not a near-miss.

        Semantic tier: cosine over entry names, threshold
        SEMANTIC_MIN_COSINE (0.15, knowledge.py — ~3 sigma in
        384-dim space), best wins. The embedder is only ever
        fetched when the cheaper tiers missed: pass an embedder,
        or an embedder_factory called lazily on a miss (the
        run_goal lookup passes get_embedder that way, so a
        keyword hit never pays for a model probe). With no
        embedder this tier costs nothing and is skipped.

        Returns the reuse() shape plus "matched_name", "tier"
        ("exact" | "case_insensitive" | "keyword" | "semantic"),
        and "score" (1.0 / 1.0 / Jaccard / cosine). Never raises.
        """
        try:
            query = str(query or "").strip()
            if not query:
                return {"ok": False, "steps": [],
                        "reason": "no lesson name to recall",
                        "matched_name": "", "tier": "", "score": 0.0}
            lookup = self.reuse(query)
            if lookup.get("ok"):
                return dict(lookup, matched_name=query, tier="exact",
                            score=1.0)
            lowered = query.lower()
            for name in self.names():
                if str(name).lower() == lowered:
                    lookup = self.reuse(name)
                    if lookup.get("ok"):
                        return dict(lookup, matched_name=name,
                                    tier="case_insensitive", score=1.0)
                    break
            proven = [n for n in self.names()
                      if self._goal_entries[n].proven]
            if not proven:
                return {"ok": False, "steps": [],
                        "reason": f"no proven playbook entry for {query!r}",
                        "matched_name": "", "tier": "", "score": 0.0}
            query_tokens = self._keyword_tokens(query)
            if query_tokens:
                best = None  # (jaccard, overlap, name)
                for name in proven:
                    tokens = self._keyword_tokens(name)
                    if not tokens:
                        continue
                    overlap = len(query_tokens & tokens)
                    if not overlap:
                        continue
                    jaccard = overlap / len(query_tokens | tokens)
                    key = (jaccard, overlap)
                    if best is None or key > best[0] or (
                            key == best[0] and name < best[1]):
                        best = (key, name)
                if best is not None and best[0][0] >= 0.5:
                    lookup = self.reuse(best[1])
                    if lookup.get("ok"):
                        return dict(lookup, matched_name=best[1],
                                    tier="keyword", score=best[0][0])
            embedder = embedder if embedder is not None else (
                embedder_factory() if callable(embedder_factory) else None)
            if embedder is not None:
                try:
                    from ..memory.knowledge import (
                        SEMANTIC_MIN_COSINE as _min_cos)
                except Exception:  # noqa: BLE001 — pinned fallback
                    _min_cos = 0.15
                try:
                    vectors = embedder.embed([query] + list(proven))
                except Exception:  # noqa: BLE001 — a broken embedder is a miss
                    vectors = []
                if vectors and len(vectors) == len(proven) + 1:
                    query_vec = vectors[0]
                    best = None  # (cosine, name)
                    for name, vec in zip(proven, vectors[1:]):
                        score = self._cosine(query_vec, vec)
                        if best is None or score > best[0] or (
                                score == best[0] and name < best[1]):
                            best = (score, name)
                    if best is not None and best[0] >= _min_cos:
                        lookup = self.reuse(best[1])
                        if lookup.get("ok"):
                            return dict(lookup, matched_name=best[1],
                                        tier="semantic", score=best[0])
            return {"ok": False, "steps": [],
                    "reason": f"no proven playbook entry for {query!r}",
                    "matched_name": "", "tier": "", "score": 0.0}
        except Exception as exc:  # noqa: BLE001 — recall never breaks a goal
            return {"ok": False, "steps": [],
                    "reason": f"playbook recall failed: {exc}",
                    "matched_name": "", "tier": "", "score": 0.0}

    def list_lessons(self) -> list:
        """10e (R7): every goal lesson for the Memory page's
        "Learned workflows" section — {name, proven,
        proof_job_id, failure, steps} per entry, name order.
        Finance bullets are a separate namespace and never
        appear here."""
        out = []
        for name in self.names():
            entry = self._goal_entries[name]
            out.append({
                "name": entry.name,
                "proven": bool(entry.proven),
                "proof_job_id": entry.proof_job_id,
                "failure": entry.failure,
                "steps": len(entry.steps),
            })
        return out

    def forget_lesson(self, name: str) -> bool:
        """10e (R7): forget ONE lesson by name (exact, else
        case-insensitive). Deletes the entry and atomic-saves,
        and drops that name's struck (name, proof) pairs too —
        a forgotten lesson leaves no residue that could block
        re-teaching the same task on new evidence. Finance
        bullets are untouched (separate namespace, Q10). False
        when no such lesson exists. Mirrors forget_learned_fact
        (learning.py:831) in shape: one row, one save, a bool."""
        if not str(name or "").strip():
            return False
        target = None
        if name in self._goal_entries:
            target = name
        else:
            lowered = str(name).lower()
            for candidate in self.names():
                if str(candidate).lower() == lowered:
                    target = candidate
                    break
        if target is None:
            return False
        del self._goal_entries[target]
        self._struck = [s for s in self._struck
                        if s.get("name") != target]
        self._save_quietly()
        return True

    # -- finance namespace (FL-4-1, positional ids) --

    @property
    def bullets(self) -> list:
        """Stored bullets, insertion order (the live list)."""
        return self._bullets

    def _bullet_position(self, text: str) -> int | None:
        norm = _normalise(text)
        for index, bullet in enumerate(self._bullets):
            if _normalise(bullet["text"]) == norm:
                return index + 1
        return None

    def add_bullet(self, text, source="user"):
        """Add a bullet; returns its positional id. Duplicates merge."""
        if not isinstance(text, str) or not text.strip():
            raise ValueError("bullet text must be a non-empty string")
        with self._lock:
            existing = self._bullet_position(text)
            if existing is not None:
                return existing
            self._bullets.append({
                "text": text.strip(), "source": source,
                "helpful": 0, "harmful": 0})
            return len(self._bullets)

    def _bullet_at(self, bullet_id):
        index = int(bullet_id) - 1
        if index < 0 or index >= len(self._bullets):
            raise ValueError(f"no finance bullet {bullet_id!r}")
        return self._bullets[index]

    def helpful(self, bullet_id):
        with self._lock:
            self._bullet_at(bullet_id)["helpful"] += 1

    def harmful(self, bullet_id):
        with self._lock:
            self._bullet_at(bullet_id)["harmful"] += 1

    def delete_bullet(self, bullet_id):
        """Delete a bullet by positional id (False when absent)."""
        try:
            index = int(bullet_id) - 1
        except (TypeError, ValueError):
            return False
        with self._lock:
            if index < 0 or index >= len(self._bullets):
                return False
            del self._bullets[index]
            return True

    def list_bullets(self):
        """Human-readable bullets, best first by net score."""
        ordered = sorted(
            enumerate(self._bullets, start=1),
            key=lambda pair: (pair[1]["helpful"] - pair[1]["harmful"]),
            reverse=True)
        return [{"id": bullet_id, "text": b["text"],
                 "helpful": b["helpful"], "harmful": b["harmful"]}
                for bullet_id, b in ordered]

    def score(self, bullet_id):
        bullet = self._bullet_at(bullet_id)
        return bullet["helpful"] - bullet["harmful"]

    def merge(self, other):
        """Merge another bullet source's bullets in (dedupe by text)."""
        for bullet in other.list_bullets():
            mine = self.add_bullet(bullet["text"], source="merge")
            target = self._bullet_at(mine)
            target["helpful"] += bullet["helpful"]
            target["harmful"] += bullet["harmful"]

    def curate_from_traces(self, traces):
        """Curate from CALLER-SUPPLIED frozen traces (offline first).

        Each trace is {"text": str, "outcome": "helpful"|"harmful"|
        "neutral"}. Helpful traces add/confirm bullets; harmful
        traces add a bullet and count against it (the playbook
        records what NOT to repeat, it does not delete on one
        failure). Neutral traces are ignored. Returns ids touched.
        """
        touched = []
        for trace in traces:
            text = trace.get("text")
            outcome = trace.get("outcome")
            if not isinstance(text, str) or not text.strip():
                continue
            if outcome not in ("helpful", "harmful"):
                continue
            bullet_id = self.add_bullet(text, source="trace")
            if outcome == "helpful":
                self.helpful(bullet_id)
            else:
                self.harmful(bullet_id)
            touched.append(bullet_id)
        return touched

    # -- persistence --

    @property
    def path(self) -> Path:
        return self._path

    def _save_quietly(self) -> bool:
        if self._saving_suppressed:
            return True
        with self._lock:
            try:
                return save_playbook(self, self._path)["saved"]
            except Exception as exc:  # noqa: BLE001 — save failure must not break add
                self.last_save_error = str(exc)
                return False

    def save(self) -> dict:
        """Atomically write the whole store; returns {saved, reason}."""
        with self._lock:
            result = save_playbook(self, self._path)
        if not result["saved"]:
            self.last_save_error = result["reason"]
        return result

    def load(self, path=None) -> list[str]:
        """Load a store file into this store; returns notes.

        Goal entries are added (same name overwrites); bullets
        merge by normalised text (existing bullets keep their
        counters, so a repeated load is idempotent). A fresh
        store plus one load therefore equals the file exactly.
        """
        notes, book = load_playbook(path if path is not None else self._path)
        self._path = Path(path) if path is not None else self._path
        self.last_load_notes = notes
        self._saving_suppressed = True
        try:
            with self._lock:
                for name in book.names():
                    entry = book._goal_entries[name]
                    self.add(name, list(entry.steps),
                             proof_job_id=entry.proof_job_id,
                             failure=entry.failure)
                for bullet in book._bullets:
                    if self._bullet_position(bullet["text"]) is None:
                        self._bullets.append(dict(bullet))
                # B17: struck pairs travel with the load, so a
                # struck proof stays struck after a restart.
                self._struck = [dict(s) for s in book._struck]
                # Phase 22 (§4a): moveset tables travel with the
                # load the same way.
                self._movesets = {key: copy.deepcopy(table)
                                  for key, table in book._movesets.items()}
        finally:
            self._saving_suppressed = False
        return notes


def _sanitise_bullets(raw) -> tuple[list, str | None]:
    """Old finance-loader sanitisation: insertion order, clean counters."""
    if not isinstance(raw, list):
        return [], "persisted playbook file has no bullets list; bullets dropped"
    out = []
    for entry in raw:
        if not isinstance(entry, dict) or not str(entry.get("text") or "").strip():
            continue
        out.append({
            "text": str(entry["text"]).strip(),
            "source": str(entry.get("source") or "user"),
            "helpful": max(0, int(entry.get("helpful") or 0)),
            "harmful": max(0, int(entry.get("harmful") or 0)),
        })
    return out, None


def _load_legacy_bullets() -> tuple[list, str | None]:
    """Bullets from the pre-Q10 finance file, if it exists."""
    path = legacy_finance_path()
    if not path.exists():
        return [], None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return [], None
    if not isinstance(raw, dict) or raw.get("version") != _LEGACY_FORMAT_VERSION:
        return [], None
    bullets, _note = _sanitise_bullets(raw.get("bullets"))
    if not bullets:
        return [], None
    return bullets, (f"imported {len(bullets)} finance bullets from legacy "
                     f"{_LEGACY_FILENAME} (file left untouched)")


def load_playbook(path=None) -> tuple[list[str], PlaybookStore]:
    """(notes, PlaybookStore) from a store file; never raises.

    A missing file is an empty store with a note. A corrupt file
    is an empty store with a note, and the file is left
    untouched. Goal entries that fail J9 validation (deletion
    step, non-dict step, empty name) are dropped with a note
    each. A bullets section that is not a list is dropped with
    a note; goal entries still load.
    """
    path = Path(path) if path is not None else default_playbook_path()
    book = PlaybookStore(path)
    if not path.exists():
        notes = [f"no persisted playbook file at {path}; starting empty"]
        bullets, legacy_note = _load_legacy_bullets()
        book._bullets = bullets
        if legacy_note is not None:
            notes.append(legacy_note)
        return notes, book
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — corrupt file degrades, never crashes
        # B-M2: quarantine a copy aside BEFORE any later save can
        # replace the corrupt file; the original is left untouched.
        quarantined = _quarantine_file(path)
        note = (f"persisted playbook file is unreadable ({exc}); "
                f"starting empty; file left untouched at {path}")
        if quarantined is not None:
            note += f"; quarantined copy at {quarantined}"
        return [note], book
    if not isinstance(raw, dict) or raw.get("version") not in (1, _FORMAT_VERSION):
        quarantined = _quarantine_file(path)
        version = raw.get("version") if isinstance(raw, dict) else None
        try:
            newer = int(version) > _FORMAT_VERSION
        except (TypeError, ValueError):
            newer = False
        if newer:
            note = (f"persisted playbook file is version {version}, "
                    f"newer than supported ({_FORMAT_VERSION}); "
                    "starting empty; file left untouched and never "
                    "overwritten by a save")
        else:
            note = ("persisted playbook file has an unsupported format; "
                    "starting empty; file left untouched")
        if quarantined is not None:
            note += f"; quarantined copy at {quarantined}"
        return [note], book
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        return ["persisted playbook file has no entries mapping; "
                "starting empty"], book
    notes: list[str] = []
    book._saving_suppressed = True
    try:
        for name, record in entries.items():
            if not isinstance(name, str) or not name:
                notes.append("dropped an entry with no name")
                continue
            if not isinstance(record, dict) or not isinstance(record.get("steps"), list):
                notes.append(f"dropped entry '{name}': steps are not a list of dicts")
                continue
            result = book.add(name, list(record["steps"]),
                              proof_job_id=str(record.get("proof_job_id") or ""),
                              failure=str(record.get("failure") or ""))
            if not result.get("added"):
                notes.append(f"dropped entry '{name}': {result.get('reason', '')}")
        # B17: struck pairs persist in a top-level "struck"
        # list (additive key — old files simply have none).
        # A malformed list degrades to empty, never a crash.
        struck_raw = raw.get("struck")
        if isinstance(struck_raw, list):
            for item in struck_raw:
                if not isinstance(item, dict):
                    continue
                s_name = str(item.get("name") or "")
                s_proof = str(item.get("proof_job_id") or "")
                if s_name and s_proof:
                    book._struck.append({
                        "name": s_name, "proof_job_id": s_proof,
                        "reason": str(item.get("reason") or "")})
        # Phase 22 (§4a): moveset tables persist in a
        # top-level "movesets" mapping (additive key — old
        # files simply have none). A malformed table is
        # dropped with a note, never trusted.
        movesets_raw = raw.get("movesets")
        if isinstance(movesets_raw, dict):
            for key, table in movesets_raw.items():
                if not isinstance(table, dict) or \
                        not isinstance(table.get("tells"), list) or \
                        not str(table.get("opponent") or "").strip():
                    notes.append(f"dropped malformed moveset table "
                                 f"{key!r}")
                    continue
                book._movesets[str(key)] = copy.deepcopy(table)
    finally:
        book._saving_suppressed = False
    if "bullets" in raw:
        bullets, bullets_note = _sanitise_bullets(raw["bullets"])
        if bullets_note is not None:
            notes.append(bullets_note)
        book._bullets = bullets
    else:
        legacy_bullets, legacy_note = _load_legacy_bullets()
        if legacy_bullets:
            book._bullets = legacy_bullets
            notes.append(legacy_note)
    if not notes:
        notes.append(f"loaded {len(book.names())} persisted playbook entries")
        if book._bullets:
            notes.append(f"loaded {len(book._bullets)} finance bullets")
    return notes, book


def save_playbook(store, path=None) -> dict:
    """Atomically write a store to file; returns {saved, reason}.

    B-M2: refuses to overwrite a file whose format version is
    newer than supported — a newer build's file is never wiped
    by an older build's save."""
    path = Path(path) if path is not None else default_playbook_path()
    try:
        if path.exists():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
                if (isinstance(existing, dict)
                        and int(existing.get("version")) > _FORMAT_VERSION):
                    return {"saved": False,
                            "reason": (
                                "refusing to overwrite a playbook file "
                                f"of newer format version "
                                f"{existing.get('version')} (supported: "
                                f"{_FORMAT_VERSION})")}
            except (ValueError, TypeError, OSError):
                pass
        entries = {}
        for name in store.names():
            entry = store._goal_entries[name]
            entries[name] = {
                "steps": list(entry.steps),
                "proof_job_id": entry.proof_job_id,
                "proven": bool(entry.proven),
                # B17: the failure a lesson records, or "".
                "failure": entry.failure,
            }
        bullets = [{"text": b["text"], "source": b["source"],
                    "helpful": b["helpful"], "harmful": b["harmful"]}
                   for b in store._bullets]
        payload = json.dumps({"version": _FORMAT_VERSION, "entries": entries,
                              "bullets": bullets,
                              # Phase 22 (§4a): moveset tables — a
                              # top-level mapping, additive like
                              # "struck"; old files simply have none.
                              "movesets": {key: copy.deepcopy(table)
                                           for key, table in
                                           getattr(store, "_movesets",
                                                   {}).items()},
                              # B17: struck (name, proof_job_id,
                              # reason) pairs — a struck proof never
                              # re-proves, even across a restart.
                              "struck": [dict(s) for s in
                                         getattr(store, "_struck", [])]},
                             indent=2, sort_keys=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".",
                                        dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return {"saved": True, "reason": ""}
    except Exception as exc:  # noqa: BLE001 — caller decides; never raise
        return {"saved": False, "reason": str(exc)}


def dc_cumulative_baseline(traces):
    """FL-4-2 STUDY baseline: cumulative frequency of trace texts.

    The controlled baseline the playbook is compared against
    (DC-Cumulative vs ACE deltas). Evaluation only, not a feature.
    Returns texts ordered by frequency, most frequent first.
    """
    counts = {}
    for trace in traces:
        text = trace.get("text")
        if isinstance(text, str) and text.strip():
            counts[_normalise(text)] = counts.get(_normalise(text), 0) + 1
    return sorted(counts.items(), key=lambda item: -item[1])


def compare_baseline(store, traces):
    """Compare playbook top bullets against the DC baseline.

    Returns {"baseline_top": [...], "ace_top": [...],
    "only_in_playbook": [...], "only_in_baseline": [...]} — the
    delta evaluation for the FL-4-1 pilot. Texts only; no traces
    are stored, copied, or exported by this comparison.
    """
    baseline = [text for text, _ in dc_cumulative_baseline(traces)[:5]]
    ace = [b["text"] for b in store.list_bullets()[:5]]
    ace_norm = {_normalise(t) for t in ace}
    base_norm = set(baseline)
    return {"baseline_top": baseline, "ace_top": ace,
            "only_in_playbook": [t for t in ace
                                 if _normalise(t) not in base_norm],
            "only_in_baseline": [t for t in baseline
                                 if t not in ace_norm]}
