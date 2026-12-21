"""Rollback + discard seams — split from updater.py (loophole
batch 6, #9).

The update machinery (signed feed, hash-verified download,
journaled apply, restore-from-backup on failure) already
existed; what was missing was any way to UNDO an update that
applied cleanly but turned out bad, or to throw away a staged
update without restarting. Both seams are user-facing only —
no funnel tool, skill or voice path calls them (the voice path
to the About card is clicks, never a direct updater call).

Design, two halves:
* Request (here, cheap filesystem reads + one journal write):
  rollback_available() scans data/update_backup/ for a backup
  whose version file reads an older build than the running one
  and reports it; rollback_to_previous() records the request as
  a journal (phase "rollback_requested") and returns
  "rollback_pending" — it touches NO live file. The restore
  itself runs inside apply_staged() at next startup, exactly
  where the apply swap already runs, because rolling back a
  running app means overwriting the files of the running
  process. discard_staged_update() removes the staging dir +
  marker immediately (nothing live is staged yet, so there is
  nothing to protect) and reports what it discarded.
* Perform (updater_apply._perform_rollback, called from
  apply_staged when it sees a rollback journal): restores the
  backup over the live tree with the update's inventory (files
  the update introduced are deleted), verifies the version file
  reads the target build, and only then drops the backup copy
  and the applied record — a failed rollback keeps both, so it
  can be retried or done by hand.

The inventory comes from the applied record
(data/update_applied.json), which _apply_staged now writes
with the update's file list. When the record is missing or
carries no inventory (an older build's apply, or a crash
between swap and record), the rollback is DEGRADED: it
restores the backed-up files and deletes nothing, and says so
in the returned detail — files the update introduced stay in
place rather than being guessed at. Guessing the inventory by
diffing the live tree against the backup would delete user
files whenever the backup is partial, so it is never done.
"""
from __future__ import annotations

from pathlib import Path

from ..version import (VERSION, canonical_version, parse_version,
                       version_newer)
from .updater_apply import _clear_staging, _journal_path, _write_journal
from .updater_paths import _APPLIED_NAME, _RUN_LOCK, _BACKUP_DIRNAME, _RELEASES_URL, _VERSION_REL, _data_dir, _flatten_text, _frozen_windows, _log, _manual_rollback_message, _parse_state_json, _read_state_text, _read_version_file
from .updater_pending import _read_marker
from .updater_records import (ROLLBACK_REASONS, last_rollback,
                              record_rollback,
                              rollback_reason_sentence)  # Phase 4: rollback reasons


def _read_applied() -> dict | None:
    """The applied-update record, or None when absent/corrupt."""
    try:
        record = _parse_state_json(_read_state_text(
            _data_dir() / _APPLIED_NAME))
    except Exception:  # noqa: BLE001 — absent/corrupt = no record
        return None
    return record if isinstance(record, dict) else None


def rollback_available() -> dict:
    """The previous build that can be restored, or a no-availability
    report. Scans data/update_backup/ for a backup whose
    core/version.py reads a build strictly OLDER than the running
    one; the newest such backup wins. A backup whose version file
    is missing or garbled is skipped, never trusted by directory
    name. Returns {"available": bool, "version": str | None,
    "from_version": str, "backup_dir": str | None}."""
    if _frozen_windows():
        return {"available": False, "version": None,
                "from_version": VERSION, "backup_dir": None,
                "manual_install": True,
                "download_url": _RELEASES_URL,
                "message": _manual_rollback_message()}
    backup_root = _data_dir() / _BACKUP_DIRNAME
    best: tuple[tuple[int, ...], str, object] | None = None
    if backup_root.is_dir():
        try:
            children = sorted(backup_root.iterdir())
        except OSError:
            children = []
        for child in children:
            if child.is_symlink() or not child.is_dir():
                continue
            ver = _read_version_file(child / _VERSION_REL)
            parsed = parse_version(ver) if ver else None
            if parsed is None:
                continue
            if not version_newer(VERSION, ver):
                continue
            padded = parsed + (0,) * (8 - len(parsed))
            if best is None or padded > best[0]:
                best = (padded, canonical_version(ver) or ver, child)
    if best is None:
        return {"available": False, "version": None,
                "from_version": VERSION, "backup_dir": None}
    return {"available": True, "version": best[1],
            "from_version": VERSION, "backup_dir": str(best[2])}


def _rollback_to_previous_impl(reason: str = "user_requested") -> dict:
    """Request a rollback to the previous build. Writes a
    rollback journal and returns {"state": "rollback_pending",
    "version", "from_version", "detail"} — the restore itself
    runs inside apply_staged() at next startup (see the module
    docstring: a running app must not overwrite its own files).
    The About card tells the user to restart. Refuses when
    there is nothing to roll back to, when an interrupted
    apply's journal is still pending recovery, or when a newer
    update is already staged (discard it or restart to install
    it first — a rollback and a staged update cannot both be
    pending). Never raises: failures return an error dict.

    `reason` (updates Phase 4) is WHY the rollback is
    happening, and it is recorded when the rollback completes:
    "user_requested" (the user asked — the default, and what
    the voice tool passes), or "revoked" (the version was
    pulled back — the Settings handler passes this when its
    last check said the running version was revoked). Any other
    value reads as "user_requested" rather than inventing a
    reason."""
    if reason not in ROLLBACK_REASONS:
        reason = "user_requested"
    if _frozen_windows():
        message = _manual_rollback_message()
        _log("rollback refused on frozen Windows: " + message)
        return {"state": "needs_manual",
                "manual_install": True,
                "download_url": _RELEASES_URL,
                "message": message}
    try:
        avail = rollback_available()
        if not avail.get("available"):
            return {"state": "none",
                    "message": "no previous build is available to "
                               "roll back to — no update backup was "
                               "found"}
        version = str(avail["version"])
        if _journal_path().is_file():
            return {"state": "error", "version": version,
                    "message": "a previous update was interrupted — "
                               "restart VYUK once to let it recover "
                               "before rolling back"}
        if _read_marker() is not None:
            return {"state": "error", "version": version,
                    "message": "a newer update is already downloaded "
                               "— discard it or restart to install it "
                               "before rolling back"}
        applied = _read_applied()
        inventory = applied.get("inventory") \
            if isinstance(applied, dict) else None
        identity_ok = isinstance(applied, dict) and \
            canonical_version(applied.get("from")) == \
            canonical_version(version) and \
            canonical_version(applied.get("to")) == \
            canonical_version(VERSION)
        degraded = not isinstance(inventory, list) or not identity_ok
        if degraded:
            inventory = []
        else:
            from .updater_protect import _is_protected_rel
            clean = []
            for rel in inventory:
                parts = rel.split("/") if isinstance(rel, str) else []
                if not isinstance(rel, str) or not rel or \
                        "\\" in rel or rel.startswith("/") or any(
                            part in ("", ".", "..")
                            for part in parts) or \
                        parts[0].lower() == "data" or \
                        _is_protected_rel(rel):
                    degraded = True
                    continue
                if rel not in clean:
                    clean.append(rel)
            inventory = clean
        # Phase 18 §6b: the journal names the backup by the
        # location rollback_available() actually scanned, NOT by
        # reconstructing "update_backup/<version>" from the
        # version string. The two agree in production (the
        # running VERSION is the live version file's version),
        # but the scan trusts the backup's version FILE, never
        # its directory name — so a backup whose file reads
        # 6.2.0 while its directory says 6.3.0 (a user-edited
        # version file, or a test's fake root) used to journal a
        # path that does not exist, and the rollback failed with
        # "backup is missing". The relativized scan result is
        # the path that exists.
        try:
            backup_rel = str(Path(str(avail["backup_dir"])).relative_to(
                _data_dir()))
        except Exception:  # noqa: BLE001 — fall back to the old
            backup_rel = f"{_BACKUP_DIRNAME}/{version}"  # shape
        journal = {"phase": "rollback_requested",
                   "version": version, "from_version": VERSION,
                   "backup_dir": backup_rel,
                   "reason_code": reason,
                   "inventory": sorted(inventory)}
        try:
            _write_journal(journal)
        except Exception as exc:  # noqa: BLE001 — journal failure
            # means the request must not be reported as pending
            return {"state": "error", "version": version,
                    "message": f"couldn't record the rollback "
                               f"request: {exc}"[:300]}
        _log(f"rollback to {version} requested; it completes at "
             f"next startup")
        detail = ("restart VYUK to complete the rollback to the "
                  "previous build")
        if degraded:
            detail += (" (the update's file list is unavailable, so "
                       "files the update introduced will stay in "
                       "place — only the previous build's files "
                       "are restored)")
        sentence = rollback_reason_sentence(
            reason, from_version=VERSION, to_version=version)
        return {"state": "rollback_pending", "version": version,
                "from_version": VERSION, "reason_code": reason,
                "reason": sentence, "detail": detail}
    except Exception as exc:  # noqa: BLE001 — a rollback request
        return {"state": "error",  # must never break Settings
                "message": f"couldn't request the rollback: {exc}"}


def _discard_staged_update_impl() -> dict:
    """Throw away a staged (downloaded, not yet installed) update:
    removes the whole staging dir including its marker, so
    pending_update() reports nothing afterwards and the next
    startup installs nothing. Returns {"state": "discarded",
    "version"} or {"state": "none"} when nothing was staged.
    Never raises."""
    try:
        marker = _read_marker()
        if marker is None:
            _clear_staging()
            return {"state": "none",
                    "message": "no staged update to discard"}
        version = canonical_version(marker.get("version")) or \
            _flatten_text(marker.get("version"), 64).strip() or None
        _clear_staging()
        _log(f"discarded staged update {version}")
        return {"state": "discarded", "version": version}
    except Exception as exc:  # noqa: BLE001 — discarding must
        return {"state": "error",  # never break Settings
                "message": f"couldn't discard the staged update: "
                           f"{exc}"}


def rollback_to_previous(reason: str = "user_requested") -> dict:
    if not _RUN_LOCK.acquire(blocking=False):
        return {"state": "error",
                "message": "an update download is in progress - "
                           "wait for it to finish before "
                           "rolling back"}
    try:
        return _rollback_to_previous_impl(reason=reason)
    finally:
        _RUN_LOCK.release()


def discard_staged_update() -> dict:
    if not _RUN_LOCK.acquire(blocking=False):
        return {"state": "error",
                "message": "an update download is in progress - "
                           "wait for it to finish before "
                           "discarding the staged update"}
    try:
        return _discard_staged_update_impl()
    finally:
        _RUN_LOCK.release()
