"""ReceiptStore class, whole (skills split B17).

Moved verbatim from core/tool_receipts.py. No behaviour change.
"""

from __future__ import annotations  # INTENTIONAL (skills split B17): old module carried it (B1 lesson).

import json
import os
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any


# INTENTIONAL (skills split B17): names the moved ReceiptStore methods
# resolve by bare name, imported from the module that now owns them.
from . import store_base
from .tool_receipts_normalize import (
    CRITICAL_RECEIPT_TIER,
    _MAX_LINES,
    _MAX_PREVIEW_CHARS,
    _MAX_SUMMARY_CHARS,
    _attempt_signatures,
    _canonical_args,
    _sanitize,
    _validate_compensations,
    _validate_manual_steps,
    default_receipts_path,
    effect_signatures,
)


# Round-3 section D fix queue item D-F2: prune-with-archive.
# _prune used to destroy every row past _MAX_LINES with no log
# line and no marker anywhere — the audit trail for effectful
# acts silently lost 95% of itself on a long-lived install. The
# dropped rows are now written to a dated archive file first
# (tool_receipts_archive/ next to the live file), and the event
# is kept in sticky per-process state so the Activity feed can
# say where the older rows went. If the archive write itself
# fails, the load still succeeds and the prune still runs; the
# failure is logged and recorded here too — the loss is
# announced either way, never silent.
#
# Loophole batch 6 (#15): the archive itself was uncapped —
# every prune added a dated file and nothing ever removed one,
# so the "bounded" live file just moved its growth into the
# archive directory. The archive directory is now capped at
# _MAX_ARCHIVE_BYTES total: after each archive write the oldest
# archive files are removed (oldest-first) until the directory
# is back under the cap, and the removal is recorded in the
# same sticky prune-archive state ("archive_rotated") so the
# Activity feed announces it instead of silently losing rows.
# The cap is a disk bound, not a retention promise: a row the
# rotation removes is gone, and the marker says so.
_ARCHIVE_DIRNAME = "tool_receipts_archive"
_MAX_ARCHIVE_BYTES = 10 * 1024 * 1024
_PRUNE_ARCHIVE: dict[str, dict] = {}


def _note_prune_archive(kind: str, *, count: int,
                        archive_path: str | None = None,
                        error: str | None = None) -> None:
    """Sticky record of one prune event ("archived" or
    "archive_failed"): row count + archive path (or error) +
    first/last time. Never raises."""
    try:
        now = time.time()
        key = archive_path if kind == "archived" and archive_path \
            else kind
        rec = _PRUNE_ARCHIVE.get(key)
        if rec is None:
            rec = {"count": 0, "archive_path": archive_path or "",
                   "last_error": "", "first_at": now, "last_at": now}
            _PRUNE_ARCHIVE[key] = rec
        rec["count"] = int(rec.get("count", 0)) + int(count)
        if archive_path:
            rec["archive_path"] = archive_path
        if error:
            rec["last_error"] = str(error)
        rec["last_at"] = now
    except Exception:  # noqa: BLE001 — bookkeeping never breaks
        pass


def prune_archive_state() -> dict:
    """Copies of the sticky prune-archive state: one record per
    archive event (keyed by archive path) plus one accumulated
    "archive_failed" record when an archive write has failed.
    Empty dict means no prune has archived or failed yet."""
    return {key: dict(rec) for key, rec in _PRUNE_ARCHIVE.items()}


def reset_prune_archive_state() -> None:
    """Clear the sticky prune-archive state. Tests only:
    production never forgets a prune."""
    _PRUNE_ARCHIVE.clear()


class ReceiptStore:
    """Append-only JSONL receipt store."""

    def __init__(self, path: Path | None = None,
                 max_lines: int = _MAX_LINES):
        if max_lines < 1:
            raise ValueError("max_lines must be at least 1")
        self.path = Path(path) if path is not None \
            else default_receipts_path()
        self._max_lines = max_lines
        self._loaded = False
        self._load_error = ""
        # receipt_id -> attempt record (dict); unknown COUNTS keyed
        # by (tool, args_signature) for the guard. Counts, not a
        # set: several attempts may share one signature, so one
        # attempt resolving must drop one count, never the pair
        # while another attempt still guards it (regression batch
        # R2 follow-up: a set discard unguarded a still-unknown
        # marked attempt when a same-signature call resolved).
        self._attempts: dict[str, dict] = {}
        self._unknown: dict[tuple[str, str], int] = {}
        self._lock = threading.RLock()
        self._dir_ensured = False
        self._lines_since_prune = 0

    # -- load ---------------------------------------------------------

    def _ensure_loaded(self) -> None:
        with self._lock:
            self._ensure_loaded_locked()

    def _ensure_loaded_locked(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.path.exists():
            return
        try:
            raw = self.path.read_bytes()
        except Exception as exc:  # noqa: BLE001 — corrupt file is loud
            self._load_error = (
                f"tool receipts unreadable at {self.path}: {exc}")
            raise ValueError(self._load_error)
        lines = raw.decode("utf-8", errors="replace").splitlines()
        records: list[dict] = []
        nonblank = [i for i, ln in enumerate(lines) if ln.strip()]
        for pos, idx in enumerate(nonblank):
            lineno = idx + 1
            line = lines[idx]
            bad = None
            parse_failed = False
            try:
                rec = json.loads(line)
            except ValueError as exc:
                rec = None
                bad = exc
                parse_failed = True
            if bad is None and (
                    not isinstance(rec, dict)
                    or rec.get("type") not in (
                        "attempt", "outcome", "dispatched")):
                rec = None
                bad = ValueError(
                    "expected an attempt/outcome/dispatched record")
            if rec is None:
                receipt_shaped = line.lstrip().startswith(
                    ('{"type": "attempt"', '{"type":"attempt"',
                     '{"type": "outcome"', '{"type":"outcome"',
                     '{"type": "dispatched"',
                     '{"type":"dispatched"'))
                torn_tail = (
                    parse_failed
                    and (records or receipt_shaped)
                    and pos == len(nonblank) - 1
                    and raw and not raw.endswith(b"\n"))
                if torn_tail and self._recover_torn_tail(raw, lines, idx):
                    break
                self._load_error = (
                    f"tool receipts corrupt at {self.path}:{lineno}: {bad}")
                raise ValueError(self._load_error)
            records.append(rec)
        # Tier 4: prune and slice on the SAME unit. _prune counts
        # raw lines (blank lines included) while records exclude
        # blanks, so with blank lines present the file could keep
        # fewer rows than the slice and in-memory state retained
        # attempts the file had just pruned. Prune on the
        # non-blank lines only, so the kept file rows and the kept
        # records are the same set; the file now holds only the
        # recent records and the in-memory state agrees.
        if len(records) > self._max_lines:
            self._prune([ln for ln in lines if ln.strip()])
            records = records[-self._max_lines:]
        self._lines_since_prune = len(records)
        for rec in records:
            if rec["type"] == "attempt":
                self._attempts[str(rec.get("receipt_id", ""))] = rec
                for sig in _attempt_signatures(rec):
                    _key = (str(rec.get("tool", "")), sig)
                    self._unknown[_key] = self._unknown.get(_key, 0) + 1
            elif rec["type"] == "dispatched":
                _marked = self._attempts.get(
                    str(rec.get("receipt_id", "")))
                if _marked is not None:
                    _marked["dispatched"] = True
            else:
                rid = str(rec.get("receipt_id", ""))
                attempt = self._attempts.get(rid)
                if attempt is not None:
                    attempt["status"] = str(rec.get("status", ""))
                    attempt["outcome_summary"] = str(
                        rec.get("summary", ""))
                    # Old records have no "dispatched" field and
                    # read as dispatched=True (the safe side:
                    # a cancelled record of unknown provenance
                    # blocks re-execution like an unknown one).
                    attempt["dispatched"] = bool(
                        rec.get("dispatched", True))
                    status = rec.get("status")
                    if status != "unknown" and not (
                            status == "cancelled"
                            and rec.get("dispatched", True)):
                        for sig in _attempt_signatures(attempt):
                            _key = (str(attempt.get("tool", "")), sig)
                            if self._unknown.get(_key, 0) > 1:
                                self._unknown[_key] -= 1
                            elif _key in self._unknown:
                                del self._unknown[_key]

    def _recover_torn_tail(self, raw: bytes, lines: list[str],
                           bad_idx: int) -> bool:
        """A kill mid-append leaves one partial final line with
        no terminator. That shape recovers: the torn bytes are
        preserved in a .torn-<stamp> sidecar, the live file is
        rewritten atomically with the intact records only, and
        the recovery is noted in the sticky archive state so
        the loss is announced. Any other corruption (a bad
        line anywhere else, a terminated bad final line) is
        not a tear and stays a loud refusal. False when the
        recovery write itself fails; the caller then refuses
        with the original bytes untouched."""
        good = [ln for ln in lines[:bad_idx] if ln.strip()]
        tail = raw.rsplit(b"\n", 1)[-1]
        stamp = time.strftime("%Y%m%dT%H%M%S", time.localtime())
        sidecar = self.path.with_name(
            "%s.torn-%s" % (self.path.name, stamp))
        suffix = 1
        while sidecar.exists():
            suffix += 1
            sidecar = self.path.with_name(
                "%s.torn-%s-%d" % (self.path.name, stamp, suffix))
        try:
            store_base.atomic_write(sidecar, tail)
            store_base.atomic_write(
                self.path,
                "".join(ln + "\n" for ln in good).encode("utf-8"))
        except OSError:
            return False
        _note_prune_archive(
            "torn_tail_recovered", count=1,
            archive_path=str(sidecar))
        print(f"[Receipts] recovered a torn final line in "
              f"{self.path}: partial record set aside as "
              f"{sidecar}, {len(good)} intact record(s) kept")
        return True

    def _prune(self, lines: list[str]) -> None:
        """Keep the most recent lines (atomic rewrite). Only
        runs on load, never in the dispatch hot path.

        D-F2: the dropped rows are archived first — written to
        a dated file under tool_receipts_archive/ next to the
        live file — so the audit trail survives the cap. The
        live cap itself is unchanged: the live file still holds
        only the newest _max_lines lines. If the archive write
        fails, the prune still runs and the load still succeeds;
        the failure is logged and recorded in the sticky
        prune-archive state so the loss is announced, never
        silent."""
        dropped = lines[:-self._max_lines:] \
            if len(lines) > self._max_lines else []
        if dropped:
            self._archive_dropped(dropped)
        keep = lines[-self._max_lines:]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=self.path.name + ".",
                                        dir=str(self.path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write("\n".join(keep))
                if keep:
                    handle.write("\n")
            os.replace(tmp_name, self.path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

    def _archive_dropped(self, dropped: list[str]) -> None:
        """Write the rows _prune is about to drop to a dated
        archive file (temp file + os.replace, the same atomic
        pattern as the prune itself). Never raises: a failure
        is logged + recorded in the sticky prune-archive state,
        and the caller still prunes."""
        try:
            archive_dir = self.path.parent / _ARCHIVE_DIRNAME
            archive_dir.mkdir(parents=True, exist_ok=True)
            stamp = time.strftime("%Y%m%dT%H%M%S", time.localtime())
            stem = self.path.stem
            name = f"{stem}-{stamp}-{len(dropped)}.jsonl"
            target = archive_dir / name
            # Same-second second prune (two processes, or a
            # reloaded store): never overwrite an existing
            # archive — suffix until the name is free.
            suffix = 1
            while target.exists():
                suffix += 1
                target = archive_dir / (
                    f"{stem}-{stamp}-{len(dropped)}-{suffix}.jsonl")
            fd, tmp_name = tempfile.mkstemp(
                prefix=target.name + ".", dir=str(archive_dir))
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write("\n".join(dropped))
                    if dropped:
                        handle.write("\n")
                os.replace(tmp_name, target)
            except Exception:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
            _note_prune_archive("archived", count=len(dropped),
                                archive_path=str(target))
            print(f"[Receipts] archived {len(dropped)} receipt "
                  f"rows pruned past the {self._max_lines}-line "
                  f"cap to {target}")
            self._rotate_archive()
        except Exception as exc:  # noqa: BLE001 — an archive
            # failure must never break a load; the loss is
            # announced through the sticky state instead.
            _note_prune_archive("archive_failed",
                                count=len(dropped), error=str(exc))
            print(f"[Receipts] could not archive {len(dropped)} "
                  f"pruned receipt rows: {exc}")

    def _rotate_archive(self) -> None:
        """Cap the archive directory at _MAX_ARCHIVE_BYTES total,
        oldest archive file first. Never raises: a rotation
        failure is logged, and the archive simply stays over
        the cap until the next prune retries it. Every removal
        is recorded in the sticky prune-archive state under
        "archive_rotated" (row count + archive dir), so the
        Activity feed announces the loss instead of silently
        losing rows."""
        try:
            archive_dir = self.path.parent / _ARCHIVE_DIRNAME
            if not archive_dir.is_dir():
                return
            files = sorted(archive_dir.glob("*.jsonl"))
            total = 0
            sizes: dict[object, int] = {}
            for p in files:
                try:
                    sizes[p] = p.stat().st_size
                    total += sizes[p]
                except OSError:
                    continue
            removed_rows = 0
            removed_files = 0
            while total > _MAX_ARCHIVE_BYTES and files:
                oldest = files.pop(0)
                try:
                    rows = len(oldest.read_text(
                        encoding="utf-8").splitlines())
                except OSError:
                    rows = 0
                try:
                    oldest.unlink()
                except OSError:
                    break
                total -= sizes.get(oldest, 0)
                removed_rows += rows
                removed_files += 1
            if removed_files:
                _note_prune_archive("archive_rotated",
                                    count=removed_rows,
                                    archive_path=str(archive_dir))
                print(f"[Receipts] rotated the receipts archive: "
                      f"removed {removed_files} oldest archive "
                      f"file(s) ({removed_rows} receipt rows) to "
                      f"keep it under {_MAX_ARCHIVE_BYTES} bytes")
        except Exception as exc:  # noqa: BLE001 — rotation
            # must never break a load; the next prune retries.
            print(f"[Receipts] could not rotate the receipts "
                  f"archive: {exc}")

    def _append(self, record: dict, *, fsync: bool = False) -> None:
        self._ensure_loaded()
        if self._load_error:
            raise ValueError(
                "refusing to append to unreadable tool receipts: "
                f"{self._load_error}")
        self._dir_ensured = True
        store_base.append_line(
            self.path,
            json.dumps(record, sort_keys=True, default=str),
            fsync=fsync)
        self._lines_since_prune += 1

    def _evict_resolved_locked(self) -> None:
        while len(self._attempts) > self._max_lines:
            victim = None
            for rid, attempt in self._attempts.items():
                guarding = attempt.get("status") in (
                    "attempted", "unknown") or (
                    attempt.get("status") == "cancelled"
                    and attempt.get("dispatched", True))
                if not guarding:
                    victim = rid
                    break
            if victim is None:
                return
            del self._attempts[victim]

    def _prune_live_locked(self) -> None:
        if self._lines_since_prune <= 2 * self._max_lines:
            return
        try:
            lines = [
                ln for ln in self.path.read_text(
                    encoding="utf-8", errors="replace").splitlines()
                if ln.strip()]
            self._prune(lines)
            self._lines_since_prune = min(
                len(lines), self._max_lines)
        except Exception:
            self._lines_since_prune = self._max_lines

    # -- writes ---------------------------------------------------------

    def record_attempt(self, *, tool: str, args: Any,
                       handle_id: str | None = None,
                       snapshot_stamp: str | None = None,
                       compensations: list | None = None,
                       manual_steps: list | None = None) -> dict:
        """Pre-execution record. Returns the attempt (copy).

        The attempt starts with dispatched=False (regression batch
        R2): only the funnel's mark_dispatched() call, immediately
        before a handler/bus dispatch, flips it to True. Until
        then the attempt never ran, and find_unknown skips it.

        §7 item 8 (action journal): callers that resolved a
        target through the item-1 handles and observed through
        the item-2 adapter pass the handle id and snapshot stamp
        here, so the journal entry carries them as evidence.
        Both are evidence strings only — the journal never
        re-resolves a handle id (a handle from an earlier
        session may be evicted; resolution always goes through
        item-1 resolve on a fresh observation). Callers that
        declare how an effect can be undone pass compensations
        (a list of {"tool", "args"} descriptors, run in reverse
        by the journal's compensation runner) and manual_steps
        (human steps for the no-declared-compensation case).
        Bad descriptors fail LOUDLY here, never stored half-formed.
        """
        if handle_id is not None and not isinstance(handle_id, str):
            raise ValueError("tool receipts: handle_id must be a string")
        if snapshot_stamp is not None and not isinstance(
                snapshot_stamp, str):
            raise ValueError(
                "tool receipts: snapshot_stamp must be a string")
        clean_compensations = _validate_compensations(compensations)
        clean_manual = _validate_manual_steps(manual_steps)
        # Loophole batch 3 (L-33): the journal must never hold a
        # secret — a compensation's args and a manual step can
        # carry the same credential a call's own args can. Scrub
        # them the same way the preview is scrubbed (below), so
        # the receipt file and the prune archive hold no secret.
        clean_compensations = [
            {"tool": comp["tool"],
             "args": _sanitize(comp["args"]),
             "note": _sanitize(comp["note"])}
            for comp in clean_compensations]
        clean_manual = [_sanitize(step) for step in clean_manual]
        signatures = effect_signatures(tool, args)
        preview = _canonical_args(_sanitize(args))[:_MAX_PREVIEW_CHARS]
        attempt = {
            "type": "attempt",
            "receipt_id": uuid.uuid4().hex,
            "tool": str(tool),
            "args_signature": signatures[0],
            "effect_signatures": signatures,
            "args_preview": preview,
            "handle_id": handle_id,
            "snapshot_stamp": snapshot_stamp,
            "compensations": clean_compensations,
            "manual_steps": clean_manual,
            "created_at": time.time(),
            "status": "attempted",
            "dispatched": False,
            "outcome_summary": "",
        }
        with self._lock:
            self._append(
                attempt, fsync=str(tool) in CRITICAL_RECEIPT_TIER)
            self._attempts[attempt["receipt_id"]] = dict(attempt)
            for sig in signatures:
                _key = (str(tool), sig)
                self._unknown[_key] = self._unknown.get(_key, 0) + 1
            self._evict_resolved_locked()
            self._prune_live_locked()
        return dict(attempt)

    def mark_dispatched(self, receipt_id: str) -> bool:
        """Append-only dispatch mark for an attempt.

        Regression batch (R2): the funnel calls this immediately
        before a handler/bus dispatch. Until it lands, the attempt
        carries dispatched=False, and find_unknown skips it — a
        crash between the attempt record and dispatch start must
        not guard a retry for a call that never ran. Once marked,
        a crash during dispatch leaves a genuine unknown and the
        guard applies. Unknown id, an unreadable store, or an
        append failure returns False (the funnel fails closed);
        an already-resolved or already-marked attempt returns True
        with no new line.
        """
        with self._lock:
            try:
                self._ensure_loaded()
            except Exception:
                return False
            if self._load_error:
                return False
            attempt = self._attempts.get(str(receipt_id))
            if attempt is None:
                return False
            if attempt.get("status") not in ("attempted", "unknown"):
                return True
            if attempt.get("dispatched", True):
                return True
            try:
                self._append(
                    {"type": "dispatched", "receipt_id": str(receipt_id)},
                    fsync=str(attempt.get("tool", ""))
                    in CRITICAL_RECEIPT_TIER)
            except Exception:
                return False
            attempt["dispatched"] = True
            return True

    def record_outcome(self, receipt_id: str, *, status: str,
                       summary: str = "", dispatched: bool = True,
                       ) -> dict:
        """Attach an outcome to an attempt. Unknown id is an
        error (loud) — outcomes must never silently vanish.
        `dispatched` matters only for "cancelled": True (the
        default) means the call may already have run, so the
        guard keeps blocking re-execution; False means the
        call was cancelled before dispatch, so it never ran
        and the guard releases it."""
        if status not in ("succeeded", "failed", "refused", "unknown",
                          "cancelled"):
            raise ValueError(f"tool receipts: bad outcome status {status!r}")
        summary = summary if isinstance(summary, str) else str(summary)
        # Loophole batch 3 (L-33): the outcome summary is often
        # the tool's own output — an `echo` of a command carrying
        # a credential repeats the secret verbatim. Scrub it the
        # same way the preview is scrubbed, before it is written.
        summary = _sanitize(summary)
        with self._lock:
            self._ensure_loaded()
            if self._load_error:
                raise ValueError(
                    "refusing to append to unreadable tool receipts: "
                    f"{self._load_error}")
            attempt = self._attempts.get(str(receipt_id))
            if attempt is None:
                raise ValueError(
                    f"tool receipts: no attempt for receipt "
                    f"{receipt_id!r}")
            record = {
                "type": "outcome",
                "receipt_id": str(receipt_id),
                "status": status,
                "summary": summary[:_MAX_SUMMARY_CHARS],
                "dispatched": bool(dispatched),
                "created_at": time.time(),
            }
            self._append(
                record,
                fsync=str(attempt.get("tool", "")) in CRITICAL_RECEIPT_TIER)
            # Tier 4: only a still-guarding attempt releases the
            # guard when it resolves. A duplicate outcome for one
            # receipt used to decrement the shared-signature
            # unknown count twice and could release the guard for
            # a DIFFERENT still-unknown attempt sharing the
            # signature. Capture the previous state first: the
            # attempt guards while "attempted"/"unknown", or
            # "cancelled" with dispatched=True.
            _was_guarding = attempt.get("status") in (
                "attempted", "unknown") or (
                attempt.get("status") == "cancelled"
                and attempt.get("dispatched", True))
            attempt["status"] = status
            attempt["outcome_summary"] = record["summary"]
            attempt["dispatched"] = bool(dispatched)
            if _was_guarding and status != "unknown" and not (
                    status == "cancelled" and dispatched):
                for sig in _attempt_signatures(attempt):
                    _key = (str(attempt.get("tool", "")), sig)
                    if self._unknown.get(_key, 0) > 1:
                        self._unknown[_key] -= 1
                    elif _key in self._unknown:
                        del self._unknown[_key]
            return dict(attempt)

    def resolve_unknown(self, *, tool: str, args_signature: str,
                        summary: str) -> bool:
        """Human-verified release (REL-03 reconciliation): the
        newest still-unknown attempt for (tool, signature) is
        recorded as a FAILED outcome with the verification
        summary, so the guard stops blocking a re-run the human
        has verified never happened. Returns False when no such
        attempt exists. Only for the verified-absent case: a
        verified-happened effect must KEEP guarding (re-running
        it would duplicate it), so this method is never called
        for it. Loud on store failure (callers decide). Tier 4:
        a DISPATCHED attempt is preferred — the newest match used
        to win regardless of the dispatched flag, so an
        undispatched (never-ran) attempt could be resolved while
        the real dispatched unknown kept blocking the re-run the
        human just authorised. An undispatched match is only the
        fallback when no dispatched one exists."""
        with self._lock:
            self._ensure_loaded()
            if self._load_error:
                raise ValueError(self._load_error)
            target = None
            fallback = None
            for attempt in reversed(list(self._attempts.values())):
                if (attempt.get("tool") == str(tool)
                        and str(args_signature) in _attempt_signatures(attempt)
                        and (attempt.get("status") in ("attempted", "unknown")
                             or (attempt.get("status") == "cancelled"
                                 and attempt.get("dispatched", True)))):
                    if attempt.get("dispatched", True):
                        target = attempt
                        break
                    if fallback is None:
                        fallback = attempt
            if target is None:
                target = fallback
            if target is None:
                return False
            self.record_outcome(
                str(target.get("receipt_id", "")), status="failed",
                summary=summary, dispatched=True)
            return True

    # -- reads ----------------------------------------------------------

    def find_unknown(self, *, tool: str, args: Any) -> dict | None:
        """The attempt for (tool, args) whose outcome is still
        unknown — an interrupted, timed-out, or crashed dispatch,
        or a call cancelled DURING dispatch (dispatched=True).
        A call cancelled BEFORE dispatch (dispatched=False)
        never ran and is NOT returned here. Likewise, an
        attempted/unknown record never marked dispatched (the call
        was interrupted before dispatch started) never ran and is
        NOT returned; only marked attempts guard. Records written
        before the dispatched field existed read as
        dispatched=True (the safe side). None when every matching
        attempt resolved. Matching is by effect signature: an
        exact match OR a normalised re-spelling (REL-02) counts,
        so pre-Batch-3 receipts guard exact matches and newer
        receipts guard re-spellings too."""
        query_sigs = set(effect_signatures(tool, args))
        with self._lock:
            self._ensure_loaded()
            if self._load_error:
                raise ValueError(self._load_error)
            if not any((str(tool), sig) in self._unknown
                       for sig in query_sigs):
                return None
            for attempt in reversed(list(self._attempts.values())):
                if (attempt.get("tool") == str(tool)
                        and query_sigs.intersection(
                            _attempt_signatures(attempt))
                        and ((attempt.get("status")
                              in ("attempted", "unknown")
                              and attempt.get("dispatched", True))
                             or (attempt.get("status") == "cancelled"
                                 and attempt.get("dispatched", True)))):
                    return dict(attempt)
            return None

    def attempts(self) -> list[dict]:
        """A copy of all attempts (diagnosis / tests)."""
        with self._lock:
            self._ensure_loaded()
            return [dict(a) for a in self._attempts.values()]
