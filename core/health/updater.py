"""
Real auto-update core for VYUK (v5.2) — check, stage, apply.

The flow is deliberately staged so a bad update can never brick the
install:

1. `check()` reads a static JSON manifest from the configured feed
   (config.update_feed_url / UPDATE_FEED_URL) and reports whether a
   newer build exists. The manifest is only trusted after its
   detached Ed25519 signature — fetched from "<feed>.sig", base64 —
   verifies against the public key PINNED in this module
   (PINNED_UPDATE_PUBLIC_KEY) over the exact manifest bytes: the
   feed also carries the update zip's SHA-256, so a hash from an
   unsigned feed would prove nothing (a compromised feed host could
   serve a hostile zip and its matching hash together). Signature
   missing or invalid → state "untrusted", and no field of the
   manifest is ever parsed, let alone acted on. The signing key is
   held offline; packaging/sign_manifest.py does the signing.
2. `download_and_stage(info)` downloads the release zip with the
   codebase's resumable ".part" discipline, verifies its SHA-256
   BEFORE anything is promoted (the v4.2 rule: a hash-failed file is
   deleted, never kept — its bytes can never heal), and extracts it
   into data/update_staging/<version>/ with zip-slip guards plus a
   per-file inventory in the staging marker. Live files are never
   touched at this stage.
3. `apply_staged()` runs once at startup (main.py, before the main
   window constructs). It re-verifies the staging inventory, backs
   the current package tree up to data/update_backup/<old_version>/,
   then swaps the staged tree over the package tree — data/ is
   excluded on both sides, always: user data never moves. Any
   failure mid-swap restores from the backup and reports
   "rolled_back". Gate B additions: staged payloads naming a
   credential path (.env, .env.* other than the shipped
   .env.example, google_token.json, .vyuk_secret_key) are refused
   whole at extraction and again before apply, and rollback never
   deletes or clobbers the user's current credential files (the
   backup never contained them, and the restore never touches
   them); the staged signed manifest must verify before any live
   change; the version file is copied LAST, after all other files
   are in place and verified, so a crash mid-swap can never leave
   a mixed tree reporting the new version — a leftover apply
   journal triggers recovery on next startup (restore the
   pre-update tree, discard the staging) unless the journal says
   the swap had already completed; and files the previous
   manifest owned but the new manifest no longer lists are
   removed, except user-created files, user-modified files, and
   protected/data paths, which are preserved and reported.

Transport rules: HTTPS only. A plaintext http:// feed or zip is
refused — with ONE exception: loopback hosts (127.0.0.1, localhost,
::1) are allowed so developers can test against a local server; a
loopback address is by definition this machine. Downloads go
through the system proxy when one is configured (v3.3 behaviour),
except loopback, which is never proxied.

local_assets.download_file is NOT reused here: it is pack-coupled
(HF-mirror retry, the pack progress tracker, tier size floors).
This module carries its own small downloader + hasher that follow
the same rules (.part staging, Range resume, short reads keep the
.part, integrity failures delete it, promote with os.replace).

No Qt imports — pure stdlib, safe to run before QApplication exists.
Nothing in this module raises across its public API: every outcome
is a state dict, because an updater failure must never stop VYUK
from starting.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sys
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from .. import power_policy  # Phase 3 H1: target stays flat in core/
from ..version import VERSION, parse_version, version_newer  # Phase 3 H1: target stays flat in core/

# Re-exports — split from this module (Phase B B24); importers unchanged.
from .updater_paths import _APPLIED_NAME, _BACKUP_DIRNAME, _CHECK_TIMEOUT_S, _DOWNLOAD_PAGE_URL, _DOWNLOAD_TIMEOUT_S, _JOURNAL_NAME, _LOOPBACK_HOSTS, _MANIFEST_NAME, _MANIFEST_SIG_NAME, _MARKER_NAME, _PROTECTED_BASENAMES, _RELEASES_URL, _STAGING_DIRNAME, _VERSION_REL, _data_dir, _frozen_windows, _log, _manual_install_message, _manual_install_result, _manual_rollback_message, _marker_path, _now_iso, _package_root, _read_version_file, _sha256_of, _staging_dir  # noqa: F401
from .updater_transport import _configured_feed_url, _opener_for, _transport_error  # noqa: F401
from .updater_verify import PINNED_UPDATE_PUBLIC_KEY, UPDATE_FEED_PUBLIC_KEY_HEX, _ED_BASE, _ED_BASE_X, _ED_BASE_Y, _ED_D, _ED_I, _ED_IDENTITY, _ED_L, _ED_Q, _UNTRUSTED_MESSAGE, _ed25519_verify, _ed_add, _ed_decode_point, _ed_encode, _ed_mul, _ed_xrecover, _verify_feed_signature  # noqa: F401
from .updater_policy import _policy_refusal, metered_state  # noqa: F401
from .updater_check import check  # noqa: F401
from .updater_stage import _download_and_stage, _download_resumable, _extract_staged, cancel_download, download_and_stage as _download_and_stage_tree, download_progress, pause_download, resume_download  # noqa: F401
from .updater_pending import _read_marker, pending_update as _pending_update_tree  # noqa: F401
from .updater_protect import _is_protected_rel, _protected_in_inventory  # noqa: F401
from .updater_manifest import _read_manifest_map, _verify_staged_manifest  # noqa: F401
from .updater_apply import _apply_staged, _backup_ignore, _clear_staging, _journal_path, _perform_rollback, _read_journal, _recover_interrupted, _remove_journal, _restore_from_backup, _verify_staging, _writable_probe, apply_staged as _apply_staged_tree, _write_journal  # noqa: F401
from .updater_rollback import discard_staged_update as _discard_staged_update_tree, rollback_available as _rollback_available_tree, rollback_to_previous as _rollback_to_previous_tree  # noqa: F401  # Loophole batch 6 (#9): rollback + discard seams
from .updater_records import bad_versions as _bad_versions_tree, clear_bad_version as _clear_bad_version_tree, is_version_bad as _is_version_bad_tree, last_rollback as _last_rollback_tree, read_and_clear_startup_notice as _read_and_clear_startup_notice_tree, read_startup_notice as _read_startup_notice_tree, record_rollback as _record_rollback_tree, rollback_reason_sentence as _rollback_reason_sentence_tree, write_startup_notice as _write_startup_notice_tree  # noqa: F401  # Updates Phase 4: bad versions, startup notices, rollback reasons
from .updater_first_boot import run_first_boot_gate as _run_first_boot_gate_tree  # noqa: F401  # Updates Phase 4: first-boot health gate


# ---------------------------------------------------------------------------
# Mac dispatch (Mac Phase 7, Group C).
#
# On a FROZEN macOS run the "package tree" is the .app bundle, so
# the tree updater above cannot apply: core/health/updater_mac.py
# owns check-free staging/apply/rollback for bundles (see that
# module's docstring for the design and for what does not hold on
# Mac). The dispatch is deliberately narrow — darwin AND frozen:
# a source run on a Mac keeps the tree updater (the package root
# IS the tree there), and every other platform keeps its existing
# behaviour byte-identically. check() is platform-neutral and is
# NOT dispatched: the feed, signature and transport rules are the
# same on both.
# ---------------------------------------------------------------------------


def _mac_updater_active() -> bool:
    """True only on a frozen macOS run — the one place the bundle
    updater applies."""
    return sys.platform == "darwin" and bool(getattr(sys, "frozen", False))


_NOT_MAC = object()
"""Sentinel: _dispatch_mac returns this when the bundle updater
is not active — needed because pending_update_mac() legitimately
returns None (nothing staged), which must not fall through to
the tree updater on a frozen Mac run."""


def _dispatch_mac(fn_name: str, *args, **kwargs):
    """Calls the Mac updater's `fn_name`, or _NOT_MAC when the
    bundle updater is not active. Never raises — a dispatch
    failure is an error dict, never a broken startup."""
    if not _mac_updater_active():
        return _NOT_MAC
    try:
        from . import updater_mac
        return getattr(updater_mac, fn_name)(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001 — dispatch must not break startup
        return {"state": "error",
                "message": f"Mac update failed: {exc}"[:300]}


def apply_staged() -> dict:
    """Applies a staged update (see updater_apply.apply_staged
    for the Windows states). On a frozen Mac run this dispatches
    to updater_mac.apply_staged_mac: the swap is a bundle move,
    and a successful apply returns "applied" with
    "relaunch_bundle" — main.py launches the new bundle and
    exits instead of opening the old window."""
    mac = _dispatch_mac("apply_staged_mac")
    if mac is not _NOT_MAC:
        return mac
    return _apply_staged_tree()


def download_and_stage(info: dict, *, on_progress=None,
                       allow_on_unknown_metered: bool = False) -> dict:
    """Stages a downloaded update (see
    updater_stage.download_and_stage). On a frozen Mac run this
    dispatches to updater_mac.download_and_stage_mac: the zip
    must contain one .app bundle, staged under the frozen data
    dir.

    Mac catch-up M6: `on_progress` / `allow_on_unknown_metered`
    are forwarded to the Mac dispatch AND to the tree updater —
    the updates track's Phase 3 added them to the tree stage
    (progress callback and the metered-unknown confirm), and
    before merge #6 its updater.py dropped them at the Mac
    dispatch, so a Mac user who confirmed a download on an
    unknown connection would still have been refused; the Mac
    side owns its own confirm flow, but it must RECEIVE the
    confirmation. The tree call below forwards them too, now
    that the updates track has landed (merge #5).
    """
    mac = _dispatch_mac("download_and_stage_mac", info,
                        on_progress=on_progress,
                        allow_on_unknown_metered=allow_on_unknown_metered)
    if mac is not _NOT_MAC:
        return mac
    return _download_and_stage_tree(
        info, on_progress=on_progress,
        allow_on_unknown_metered=allow_on_unknown_metered)


def pending_update() -> dict | None:
    """The staged update awaiting the next restart, or None (see
    updater_pending.pending_update). On a frozen Mac run this
    reads the Mac staging marker."""
    mac = _dispatch_mac("pending_update_mac")
    if mac is not _NOT_MAC:
        return mac
    return _pending_update_tree()


def rollback_available() -> dict:
    """The previous build that can be restored (see
    updater_rollback.rollback_available). On a frozen Mac run
    this scans the Mac update backups for .app bundles."""
    mac = _dispatch_mac("rollback_available_mac")
    if mac is not _NOT_MAC:
        return mac
    return _rollback_available_tree()


def rollback_to_previous(reason: str = "user_requested") -> dict:
    """Requests a rollback (see
    updater_rollback.rollback_to_previous). On a frozen Mac run
    this writes the Mac rollback journal.

    Mac catch-up M6: `reason` is forwarded to the Mac dispatch
    (the updates track's Phase 4 records WHY a rollback
    happened — revoked / would_not_start / user_requested /
    interrupted / apply_failed — and before merge #6 its
    updater.py dropped the reason at the Mac dispatch, so a Mac
    rollback was recorded with no reason at all). The tree call
    below forwards it too, now that the updates track has landed
    (merge #5).
    """
    mac = _dispatch_mac("rollback_to_previous_mac", reason=reason)
    if mac is not _NOT_MAC:
        return mac
    return _rollback_to_previous_tree(reason=reason)


def last_rollback() -> dict | None:
    """The last recorded rollback — why it happened, and which
    versions it moved between (see updater_records). Never
    raises; None when no rollback has ever been recorded."""
    return _last_rollback_tree()


def rollback_reason_sentence(reason_code: str, *,
                             from_version: str | None = None,
                             to_version: str | None = None) -> str:
    """The plain-words sentence for a rollback reason (see
    updater_records). Every surface builds its line from this
    one function."""
    return _rollback_reason_sentence_tree(
        reason_code, from_version=from_version,
        to_version=to_version)


def is_version_bad(version: str | None,
                   sha256: str | None = None) -> bool:
    """True when (version, sha256) failed its first-boot check
    (see updater_records)."""
    return _is_version_bad_tree(version, sha256)


def bad_versions() -> list:
    """Every version marked bad, newest first."""
    return _bad_versions_tree()


def run_first_boot_gate(applied: dict | None, **kwargs) -> dict:
    """The first-boot health gate (see updater_first_boot):
    runs after a successful apply, before the window opens."""
    return _run_first_boot_gate_tree(applied, **kwargs)


def read_and_clear_startup_notice() -> str | None:
    """The staged startup notice, consumed once (see
    updater_records). main.py shows it after the window opens."""
    return _read_and_clear_startup_notice_tree()


def discard_staged_update() -> dict:
    """Discards a staged update (see
    updater_rollback.discard_staged_update). On a frozen Mac run
    this clears the Mac staging dir."""
    mac = _dispatch_mac("discard_staged_update_mac")
    if mac is not _NOT_MAC:
        return mac
    return _discard_staged_update_tree()
