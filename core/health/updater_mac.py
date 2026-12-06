"""Mac updater — the .app-bundle equivalent of core/health/updater.py.

Read first: the Windows updater is the design authority for the
invariants, and this module is deliberately NOT a fork of it. What
the Windows updater actually does (verified by reading
core/health/updater*.py, not assumed):

* ``check()`` reads a static JSON feed over HTTPS (plaintext HTTP
  only to loopback), and trusts NOTHING until the feed's detached
  Ed25519 signature verifies against the pinned key — over the
  exact manifest bytes, before any field is parsed. The feed
  carries the update zip's SHA-256.
* ``download_and_stage()`` downloads with the resumable ".part"
  discipline, verifies the zip's SHA-256 BEFORE anything is
  promoted (a hash-failed download is DELETED, never kept), and
  extracts it into ``data/update_staging/<version>/`` with
  zip-slip guards plus a per-file inventory in the staging
  marker. Live files are never touched at this stage. A payload
  naming a credential path (``.env``, any ``.env.*`` except the
  shipped ``.env.example``, ``google_token.json``,
  ``.vyuk_secret_key``) is refused WHOLE at extraction — and
  again before apply.
* ``apply_staged()`` runs once at startup, before the main window
  constructs. It re-verifies the staging inventory, verifies the
  staged signed install manifest, backs the current package tree
  up to ``data/update_backup/<old>/`` (``data/`` excluded on both
  sides, always; root credential files excluded from the backup),
  then swaps the staged tree over the package tree with the
  version file copied LAST, so a crash mid-swap can never leave
  a mixed tree reporting the new version. A journal
  (``data/update_apply.json``) is written BEFORE any live change;
  a leftover journal triggers recovery on next startup (restore
  the pre-update tree, discard the staging) unless the journal
  says the swap had already completed. Any mid-swap failure
  restores from the backup and reports "rolled_back". Nothing
  raises across the public API: every outcome is a state dict.

The Mac problem: on macOS the "package tree" is the .app bundle
and the running app cannot safely replace itself in place. The
running binary is mapped from inside the bundle, and the bundle
may sit in a directory the user cannot write (``/Applications``
for a non-admin user). The Mac equivalent, implemented here:

* The update zip contains ONE ``VYUK.app`` bundle (the release
  artifact, same shape as the .dmg payload). It is staged beside
  the old app, under the frozen data dir —
  ``~/Library/Application Support/VYUK/update_staging/<version>/``
  — never inside the bundle. ``check()`` and the download +
  SHA-256 + policy + transport rules are reused whole from the
  Windows updater (see ``download_and_stage_mac``); only the
  extraction differs (bundle shape instead of a loose tree).
* The swap runs at next launch, before the main window
  constructs, exactly where ``main.py`` already calls
  ``updater.apply_staged()`` (which dispatches here on a frozen
  macOS run). The old bundle is moved to
  ``update_backup/<old_version>/`` and the staged bundle is
  moved into the old bundle's place — directory renames on the
  same volume, so there is no instant where a half-copied tree
  exists. Then this process — still the OLD binary — hands off:
  ``apply_staged_mac`` returns ``{"state": "applied",
  "relaunch_bundle": ...}`` and ``main.py`` launches the new
  bundle and exits, instead of opening the old window.
* ``data/`` never moves: on a frozen Mac it lives OUTSIDE the
  bundle (``~/Library/Application Support/VYUK/data``, see
  ``core/config.py``), so a bundle swap cannot touch it by
  construction. Reinstalling over an old .app likewise keeps it.

Invariants carried over, and where each one lands on Mac:

* Signed manifest — the staged bundle must carry a verifiable
  signed ``install_manifest.json`` (+ ``.sig``) at its root
  (packaging contract for the Mac spec: the manifest lists the
  bundle's files relative to the bundle root, signed with the
  same offline key). Verified before any live change, via the
  shared ``_verify_staged_manifest``. NOTE its coverage limit,
  honestly: ``integrity.build_manifest`` only covers ``*.py``
  files, and a frozen bundle carries almost no ``.py`` — the
  manifest signature authenticates the release, but full
  per-file coverage of the bundle (binary included) comes from
  the staging marker inventory, which is built from the
  hash-verified zip and re-hashed at apply time. A staged
  bundle whose inventory does not match is refused.
* Hash-before-promote — the zip's SHA-256 is verified before
  extraction (reused), and the staged inventory is re-hashed
  before the swap.
* Credential paths refused whole — at stage AND at apply, via
  the shared ``_protected_in_inventory`` (any depth). A staged
  bundle containing a top-level ``data/`` is refused the same
  way: user data is never update payload.
* Version-last — there is no file-level version copy on Mac,
  and the invariant's INTENT is preserved structurally: the
  bundle's ``Info.plist`` version is verified BEFORE the move,
  and the move itself is an atomic directory rename, so no
  mixed tree can ever report the new version. A crash between
  the two renames leaves the journal behind; recovery restores
  the old bundle (see below), never a half-new one.
* Journal + rollback — same journal file
  (``update_apply.json`` in the data dir), same record shape
  plus ``"kind": "mac-app"``. Phase ``"swapping"`` with a
  backup present restores the old bundle; phase ``"done"``
  cleans up and reports applied. Rollback is a bundle move
  back from ``update_backup/``, requested the same way as
  Windows (journal phase ``"rollback_requested"``).
* Nothing raises across the public API — every function here
  returns a state dict.

What does NOT hold on Mac, stated plainly:

* The running process cannot continue with the new code after
  the swap (Windows can: the files change under paths that do
  not move). On Mac the old bundle has MOVED, so the running
  process's bundle path no longer exists — any lazy import
  after the swap would fail. The relaunch is therefore
  mandatory, not an optimisation, and ``main.py`` exits after
  handing off. If the relaunch itself fails, startup returns
  1 with a plain-words message rather than launching a broken
  old window.
* The swap is a rename, so it only works when the staged bundle
  and the installed bundle are on the SAME volume (the normal
  case: both on the boot volume). Across volumes the rename
  fails with EXDEV and the update reports "needs_manual"
  instead of silently copying ~800 MB mid-startup.
* ``updater_paths._data_dir()`` (``_package_root()/data``) is
  NOT used here. On a frozen build the package root resolves
  inside the bundle (``.../Contents/MacOS/_internal``), so the
  Windows updater's staging/backup/journal paths would land
  inside the .app on Mac — and the same divergence exists on
  frozen Windows (``_internal/data`` vs
  ``%LOCALAPPDATA%/VYUK/data``; the .iss uninstaller deletes
  both, which is how the tree knows). On Mac this module roots
  everything at ``core.config.DATA_DIR`` — the Tier 3
  frozen-correct location — so staging, backups, the journal
  and the applied record live in
  ``~/Library/Application Support/VYUK/`` and nowhere else.
  The Windows divergence is recorded here, not fixed here:
  Windows behaviour must stay byte-identical.

* Mac catch-up M6 — updates-track parity: ``download_and_stage``
  / ``rollback_to_previous`` in updater.py forward the updates
  track's Phase 3/4 arguments (``on_progress``,
  ``allow_on_unknown_metered``, ``reason``) to this module
  instead of dropping them at the dispatch; the journal carries
  ``reason_code`` (revoked / would_not_start / user_requested /
  interrupted / apply_failed, the Phase 4 vocabulary) and every
  Mac rollback return names it. What M6 deliberately does NOT
  do: the Phase 4 first-boot health gate (the updates track
  itself skips frozen Mac applies — the result carries
  ``relaunch_bundle`` — so a bad new bundle is never
  auto-rolled-back on Mac yet), the bad-version store
  (updater_records lives under the tree data dir, not the Mac
  DATA_DIR, so a Mac gate would have nowhere Mac-correct to
  record it), and the per-platform feed (the single
  updates.json has one url/sha256 — the Windows tree zip — so
  a Mac check that is offered a real update downloads a zip
  with no .app in it and _extract_mac_app refuses it honestly;
  Mac users get "up to date" correctly today only because the
  feed is still the 6.3.0 manifest with no URL at all, and the
  feed itself is not even live yet — see the M6 record).
  Those three are named gaps for the updates track / M7, not
  silent parity.

UNVERIFIED: everything in this module is Linux-tested only
(fake .app bundles in tmp). No real Mac has run it: the real
``.app`` layout, the rename of a running bundle, the
``open``-based relaunch, and the Gatekeeper/quarantine
behaviour of a swapped-in bundle are all UNVERIFIED until
Phase 8 runs them on a real Mac. Do not claim a Mac updater
that was only designed.
"""

from __future__ import annotations

import inspect
import json
import os
import plistlib
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime
from functools import partial
from pathlib import Path

from ..version import VERSION, parse_version, version_newer
from .updater_manifest import _verify_staged_manifest
from .updater_paths import (
    _APPLIED_NAME,
    _BACKUP_DIRNAME,
    _JOURNAL_NAME,
    _MARKER_NAME,
    _STAGING_DIRNAME,
    _now_iso,
    _sha256_of,
)
from .updater_protect import _protected_in_inventory
from .updater_stage import _download_and_stage

_MAC_KIND = "mac-app"
_MAC_LOG_SOURCE = "updater-mac"

# Rollback reason codes (Mac catch-up M6). Mirrors
# core/health/updater_records.ROLLBACK_REASONS from the updates
# track's Phase 4 — the same five reasons, the same vocabulary,
# so a Mac rollback journal reads the same as a Windows one.
# The tree's record_rollback() / rollback_reason_sentence() do
# not exist on this tree yet (they land with the updates
# track); until they do, the Mac side carries the code in the
# journal and in the rollback return dict, and the sentence is
# built by the updates-track surfaces from that code.
_MAC_ROLLBACK_REASONS = (
    "revoked", "would_not_start", "user_requested", "interrupted",
    "apply_failed",
)


# ---------------------------------------------------------------------------
# Paths. Rooted at core.config.DATA_DIR (frozen-correct on Mac),
# never at _package_root()/data — see the module docstring.
# Every function also accepts an explicit data_dir (the test
# seam); None means "the real data dir for this run".
# ---------------------------------------------------------------------------


def _mac_data_dir(data_dir=None) -> Path:
    if data_dir is not None:
        return Path(data_dir)
    from ..config import DATA_DIR  # lazy: config builds DATA_DIR at import

    return Path(DATA_DIR)


def _mac_staging_dir(data_dir=None) -> Path:
    return _mac_data_dir(data_dir) / _STAGING_DIRNAME


def _mac_marker_path(data_dir=None) -> Path:
    return _mac_staging_dir(data_dir) / _MARKER_NAME


def _mac_journal_path(data_dir=None) -> Path:
    return _mac_data_dir(data_dir) / _JOURNAL_NAME


def _mac_backup_root(data_dir=None) -> Path:
    return _mac_data_dir(data_dir) / _BACKUP_DIRNAME


def _mac_applied_path(data_dir=None) -> Path:
    return _mac_data_dir(data_dir) / _APPLIED_NAME


def _log_mac(data_dir, message: str) -> None:
    """One timestamped line in <data_dir>/activity.log — the
    codebase's convention (see updater_paths._log). Never raises.
    The source tag is "updater-mac" so Mac update lines are
    distinguishable from Windows ones in a shared log."""
    try:
        log_path = _mac_data_dir(data_dir) / "activity.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().isoformat(timespec="seconds")
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"{timestamp} | {_MAC_LOG_SOURCE} | {message}\n")
    except Exception:  # noqa: BLE001 — logging must never break an update
        pass


# ---------------------------------------------------------------------------
# The running bundle
# ---------------------------------------------------------------------------


def _current_bundle(bundle=None) -> Path | None:
    """The .app bundle this process runs from, or None when it
    cannot be established. Frozen: ``sys.executable`` is
    ``<app>/Contents/MacOS/vyuk`` in a PyInstaller BUNDLE, so the
    bundle is three parents up. An explicit `bundle` (the test
    seam) must exist, be a directory, and end in ``.app``; a
    derived one must additionally carry ``Contents/Info.plist``.
    Never raises."""
    try:
        if bundle is not None:
            candidate = Path(bundle)
            if candidate.is_dir() and candidate.suffix == ".app":
                return candidate.resolve()
            return None
        if not getattr(sys, "frozen", False):
            return None
        exe = Path(sys.executable).resolve()
        candidate = exe.parent.parent.parent
        if candidate.suffix != ".app":
            return None
        if not (candidate / "Contents" / "Info.plist").is_file():
            return None
        return candidate
    except Exception:  # noqa: BLE001 — an unresolvable bundle is None
        return None


def _lexical_bundle_path(bundle=None) -> Path | None:
    """The bundle path for this run, derived lexically — it need
    NOT exist. Recovery needs this: after a crash between the
    two swap renames the old bundle has moved and the install
    location is empty, so `_current_bundle` (which requires the
    bundle to exist) returns None exactly when the backup must
    be restored. None when no bundle path can be derived at
    all. Never raises."""
    try:
        if bundle is not None:
            candidate = Path(bundle)
            if candidate.suffix == ".app":
                return candidate.resolve()
            return None
        if not getattr(sys, "frozen", False):
            return None
        exe = Path(sys.executable).resolve()
        candidate = exe.parent.parent.parent
        if candidate.suffix != ".app":
            return None
        return candidate
    except Exception:  # noqa: BLE001 — an underivable path is None
        return None


def _bundle_version(bundle: Path) -> str | None:
    """The CFBundleShortVersionString from the bundle's
    Info.plist, or None when it is missing or unparseable. This
    is the Mac "version file": a frozen bundle carries no
    readable core/version.py (the code is compiled into
    _internal), so the plist is the version's source of truth.
    Never raises."""
    try:
        with open(bundle / "Contents" / "Info.plist", "rb") as fh:
            info = plistlib.load(fh)
    except Exception:  # noqa: BLE001 — missing/unreadable = no version
        return None
    version = info.get("CFBundleShortVersionString") \
        if isinstance(info, dict) else None
    return str(version) if isinstance(version, str) and version else None


def _bundle_inventory(bundle: Path) -> dict[str, str]:
    """{bundle-relative posix path: sha256} for every file in the
    bundle. Symlinked files are hashed through the link (the
    bytes launchd will read); directory symlinks are not
    followed. Raises OSError on an unreadable bundle — callers
    convert that to an error dict."""
    inventory: dict[str, str] = {}
    for path in sorted(bundle.rglob("*")):
        if path.is_file():
            rel = path.relative_to(bundle).as_posix()
            inventory[rel] = _sha256_of(path)
    return inventory


def _writable_probe(directory: Path) -> bool:
    """True when a file can be created and removed in
    `directory` (the install location must accept the rename
    target — a rename into a read-only /Applications fails the
    same way a write would). Never raises."""
    probe = directory / ".vyuk_update_probe"
    try:
        probe.write_text("probe", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Stage — download + extract a .app bundle (reuses the Windows
# download/hash/policy/transport pipeline; only the extraction
# differs, passed in as the `extract` hook of _download_and_stage).
# ---------------------------------------------------------------------------


def _extract_mac_app(zip_path: Path, version: str,
                     data_dir=None) -> dict:
    """Extracts the release zip into the Mac staging tree and
    builds the per-file inventory. Returns {"files": {rel: sha},
    "bundle": name, "kind": "mac-app"} or {"error": message}.

    The zip MUST contain exactly one top-level ``*.app`` bundle
    (the release artifact). Non-bundle top-level entries are
    ignored, not staged. Zip-slip guarded; a ``data/`` directory
    at the bundle root is never staged (user data is not update
    payload); a payload naming a credential path is refused
    WHOLE, before anything is written to staging — the same
    rule as the Windows extractor, applied to bundle-relative
    paths. ``__MACOSX/`` resource-fork entries and ``.DS_Store``
    files are skipped, not staged."""
    tree = _mac_staging_dir(data_dir) / version
    if tree.exists():
        shutil.rmtree(tree)
    tree.mkdir(parents=True, exist_ok=True)
    try:
        archive = zipfile.ZipFile(zip_path)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"update download is not a readable zip: {exc}"}
    with archive:
        names = [n for n in archive.namelist() if n and not n.endswith("/")]
        tops = {n.split("/")[0] for n in names
                if not n.startswith("__MACOSX/")}
        apps = sorted(t for t in tops if t.endswith(".app"))
        if not apps:
            return {"error": "update zip contains no .app bundle — "
                             "a Mac update must ship one VYUK.app"}
        if len(apps) > 1:
            return {"error": "update zip contains more than one "
                             f".app bundle ({', '.join(apps)}) — "
                             "refusing an ambiguous update"}
        bundle_name = apps[0]
        prefix = bundle_name + "/"
        bundle_dir = tree / bundle_name
        entries = [n for n in names
                   if n.startswith(prefix)
                   and not n.startswith("__MACOSX/")
                   and not n.rsplit("/", 1)[-1] == ".DS_Store"]
        # Gate B (P0-3), Mac shape: a payload carrying a
        # credential path — or a data/ dir at the bundle root —
        # is refused WHOLE before anything is written.
        rels = [n[len(prefix):] for n in entries]
        bad = _protected_in_inventory(rels)
        if bad:
            return {"error": "update zip contains a protected "
                             f"credential path: {bad[0]!r} — refusing "
                             "the update so your .env and tokens "
                             "can never be overwritten by it"}
        inventory: dict[str, str] = {}
        resolved_bundle = bundle_dir.resolve()
        for name, rel in zip(entries, rels):
            if not rel:
                continue
            target = (bundle_dir / rel).resolve()
            if target != resolved_bundle and \
                    resolved_bundle not in target.parents:
                return {"error": "update zip escapes its staging "
                                 f"directory: {name!r}"}
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with archive.open(name) as src, \
                        open(target, "wb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
            except Exception as exc:  # noqa: BLE001
                return {"error": f"couldn't extract {name!r}: {exc}"}
            inventory[Path(rel).as_posix()] = _sha256_of(target)
    if not inventory:
        return {"error": "update zip contained no bundle files"}
    if "Contents/Info.plist" not in inventory:
        return {"error": "update zip's .app bundle has no "
                         "Contents/Info.plist — refusing an "
                         "unversioned bundle"}
    return {"files": inventory, "bundle": bundle_name, "kind": _MAC_KIND}


def _stage_kwargs(*, on_progress=None,
                  allow_on_unknown_metered: bool = False) -> dict:
    """The Phase 3 kwargs for the shared stage pipeline, or {}
    on a tree whose stage does not take them yet. The updates
    track's Phase 3 added `on_progress` (progress callback) and
    `allow_on_unknown_metered` (the user confirmed a download on
    a connection whose metered state could not be determined)
    to updater_stage._download_and_stage; this tree's stage
    predates them. The signature is read, not guessed — a
    TypeError retry would re-download — so the forward turns on
    by itself when the updates track lands, and a Mac user who
    confirmed the download is never silently refused by a
    dispatch that dropped their confirmation."""
    try:
        params = inspect.signature(_download_and_stage).parameters
    except (TypeError, ValueError):
        return {}
    if "on_progress" in params and "allow_on_unknown_metered" in params:
        return {"on_progress": on_progress,
                "allow_on_unknown_metered": allow_on_unknown_metered}
    return {}


def download_and_stage_mac(info: dict, data_dir=None, *,
                           on_progress=None,
                           allow_on_unknown_metered: bool = False) -> dict:
    """Downloads the update described by a check() "available"
    result, verifies it, and stages the .app bundle for the next
    startup's apply. Never touches live files. Never raises.

    Reuses the Windows pipeline
    (``updater_stage._download_and_stage``: policy gate, version
    checks, HTTPS-only transport, resumable download, SHA-256
    before promote with the v4.2 delete-on-mismatch rule, marker
    write) with the Mac extractor plugged in. The marker gains
    ``"bundle"`` and ``"kind": "mac-app"``; every other field is
    the Windows shape. States: "staged", "integrity", "error".

    Mac catch-up M6: `on_progress` / `allow_on_unknown_metered`
    arrive from updater.download_and_stage() and are forwarded
    to the shared pipeline when it accepts them (see
    _stage_kwargs); on this tree the pipeline predates them, so
    a Mac download here behaves exactly as before — there is no
    metered-unknown refusal on this tree to confirm past, and
    no progress callback to fire.
    """
    try:
        return _download_and_stage(
            info,
            extract=partial(_extract_mac_app, data_dir=data_dir),
            staging_dir=_mac_staging_dir(data_dir),
            **_stage_kwargs(on_progress=on_progress,
                            allow_on_unknown_metered=allow_on_unknown_metered))
    except Exception as exc:  # noqa: BLE001 — report, never raise
        return {"state": "error",
                "message": f"Mac staging failed: {exc}"[:300]}


# ---------------------------------------------------------------------------
# Staged-marker + journal helpers (Mac paths; same record shapes
# as Windows plus "kind": "mac-app").
# ---------------------------------------------------------------------------


def _read_mac_marker(data_dir=None) -> dict | None:
    """The staged.json marker for a Mac staging, or None when
    absent, corrupt, unversioned, or not a Mac staging (a
    Windows-shaped marker in the same dir is not ours)."""
    try:
        marker = json.loads(
            _mac_marker_path(data_dir).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — absent/corrupt = nothing staged
        return None
    if not isinstance(marker, dict):
        return None
    if parse_version(marker.get("version")) is None:
        return None
    if marker.get("kind") != _MAC_KIND:
        return None
    bundle = marker.get("bundle")
    if not isinstance(bundle, str) or not bundle.endswith(".app"):
        return None
    return marker


def _write_mac_journal(record: dict, data_dir=None) -> None:
    path = _mac_journal_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _read_mac_journal(data_dir=None) -> dict | None:
    try:
        record = json.loads(
            _mac_journal_path(data_dir).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing/unreadable = no journal
        return None
    return record if isinstance(record, dict) else None


def _remove_mac_journal(data_dir=None) -> None:
    try:
        _mac_journal_path(data_dir).unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 — cleanup must never break apply
        pass


def _clear_mac_staging(data_dir=None) -> None:
    shutil.rmtree(_mac_staging_dir(data_dir), ignore_errors=True)


def _read_mac_applied(data_dir=None) -> dict | None:
    """The applied-update record, or None when absent/corrupt."""
    try:
        record = json.loads(
            _mac_applied_path(data_dir).read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — absent/corrupt = no record
        return None
    return record if isinstance(record, dict) else None


def _write_mac_applied(record: dict, data_dir=None) -> None:
    try:
        path = _mac_applied_path(data_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except Exception:  # noqa: BLE001 — the swap itself already succeeded
        pass


# ---------------------------------------------------------------------------
# Verification of a staged bundle (apply-time, before any move)
# ---------------------------------------------------------------------------


def _verify_mac_staging(marker: dict, data_dir=None) -> str | None:
    """None when the staged bundle matches the marker exactly,
    else the discrepancy. Re-hashes every staged file (the
    bundle binary included — the marker inventory is the
    full-coverage anchor the *.py-only install manifest cannot
    be), checks the bundle shape, and checks the Info.plist
    version against the marker version. A staged bundle deleted
    or altered after staging aborts the apply."""
    bundle_name = marker["bundle"]
    bundle = _mac_staging_dir(data_dir) / marker["version"] / bundle_name
    if not bundle.is_dir():
        return "the staged bundle is missing"
    inventory = marker.get("files")
    if not isinstance(inventory, dict) or not inventory:
        return "the staging marker has no file inventory"
    try:
        on_disk = _bundle_inventory(bundle)
    except OSError as exc:
        return f"the staged bundle could not be read ({exc})"
    if set(on_disk) != set(inventory):
        missing = sorted(set(inventory) - set(on_disk))
        extra = sorted(set(on_disk) - set(inventory))
        detail = []
        if missing:
            detail.append(f"missing: {', '.join(missing[:3])}")
        if extra:
            detail.append(f"unexpected: {', '.join(extra[:3])}")
        return ("staged bundle does not match its inventory (" +
                "; ".join(detail) + ")")
    for rel, sha in inventory.items():
        if on_disk[rel] != sha:
            return f"staged file {rel!r} no longer matches its hash"
    plist_version = _bundle_version(bundle)
    if plist_version is None:
        return "the staged bundle has no readable Info.plist version"
    if plist_version != marker["version"]:
        return (f"the staged bundle reports version "
                 f"{plist_version!r}, not the staged "
                 f"{marker['version']!r}")
    return None


def _move_bundle(src: Path, dst: Path) -> str | None:
    """Moves a whole .app bundle with os.rename (same volume,
    atomic). None on success, else the plain-words reason. A
    cross-volume move (EXDEV) is refused, not silently turned
    into an ~800 MB copy mid-startup — the caller reports
    "needs_manual"."""
    try:
        os.rename(src, dst)
        return None
    except OSError as exc:
        if exc.errno == 18:  # EXDEV — different volume
            return ("the new VYUK is on a different disk from the "
                    "installed one, so the bundle cannot be swapped "
                    "automatically — move the new VYUK.app into place "
                    "by hand to update")
        return f"couldn't move the bundle ({exc})"


# ---------------------------------------------------------------------------
# apply_staged_mac() — the startup swap
# ---------------------------------------------------------------------------


def apply_staged_mac(bundle=None, data_dir=None,
                     launcher=None) -> dict:
    """Applies a staged Mac update. Called once at startup from
    ``updater.apply_staged()`` (darwin-frozen dispatch), before
    the main window constructs. Never raises.

    States: "none" (nothing valid staged), "not_applicable"
    (no bundle could be established — a source run, or a
    non-Mac platform calling this directly), "applied" (the new
    bundle is in place; ``relaunch_bundle`` names it — the
    caller MUST launch it and exit, this process is the old
    binary), "rolled_back", "needs_manual" (the install
    location isn't writable, or the swap would cross volumes),
    "error"."""
    try:
        return _apply_staged_mac(bundle, data_dir, launcher)
    except Exception as exc:  # noqa: BLE001 — startup must survive us
        _log_mac(data_dir, f"Mac apply failed unexpectedly: {exc}")
        return {"state": "error", "message": str(exc)[:300]}


def _apply_staged_mac(bundle, data_dir, launcher) -> dict:
    # 0) Recovery FIRST — same rule as Windows: a leftover
    # journal means a previous apply started swapping and never
    # finished cleanly, and the stale-staging check below would
    # otherwise discard the recovery. An unreadable journal is
    # fail-closed: the bundle is not touched until a human
    # intervenes.
    if _mac_journal_path(data_dir).is_file():
        journal = _read_mac_journal(data_dir)
        if journal is None:
            _log_mac(data_dir, "Mac apply journal exists but is "
                               "unreadable — refusing to touch the "
                               "bundle")
            return {"state": "error",
                    "message": "the update journal is unreadable — "
                               "the install may be mid-update; "
                               "reinstall VYUK by hand to be safe"}
        if journal.get("kind") != _MAC_KIND:
            _log_mac(data_dir, "Mac apply journal is not a Mac "
                               "journal — refusing to touch the bundle")
            return {"state": "error",
                    "message": "the update journal is not a Mac "
                               "update journal — reinstall VYUK by "
                               "hand to be safe"}
        if journal.get("phase") == "rollback_requested":
            return _perform_rollback_mac(journal, bundle, data_dir)
        return _recover_interrupted_mac(journal, bundle, data_dir)
    current = _current_bundle(bundle)
    if current is None:
        return {"state": "not_applicable",
                "message": "no VYUK.app bundle could be found for "
                           "this run — Mac updates apply to the "
                           "installed .app only"}
    marker = _read_mac_marker(data_dir)
    if marker is None:
        return {"state": "none"}
    version = marker["version"]
    if not version_newer(version, VERSION):
        _clear_mac_staging(data_dir)
        _log_mac(data_dir, f"discarded stale Mac staging for "
                           f"{version} (running {VERSION})")
        return {"state": "none", "detail": "stale staging discarded"}
    problem = _verify_mac_staging(marker, data_dir)
    if problem is not None:
        _clear_mac_staging(data_dir)
        _log_mac(data_dir, f"Mac update {version} aborted before "
                           f"apply: {problem}")
        return {"state": "rolled_back", "version": version,
                "reason": f"staging failed verification ({problem}); "
                          f"the live bundle was not touched"}
    staged_bundle = (_mac_staging_dir(data_dir) / version
                     / marker["bundle"])
    inventory = marker["files"]
    # Gate B (P0-3), Mac shape: a staged inventory naming a
    # credential path refuses the whole update before anything
    # live is touched (catches a tampered marker, which
    # extraction alone cannot see).
    bad = _protected_in_inventory(inventory)
    if bad:
        _clear_mac_staging(data_dir)
        _log_mac(data_dir, f"Mac update {version} aborted before "
                           f"apply: staged inventory names protected "
                           f"paths: {bad}")
        return {"state": "rolled_back", "version": version,
                "reason": "staged update names protected credential "
                          f"paths ({', '.join(bad)}); the live bundle "
                          "was not touched"}
    # Gate B (P0-4): the staged signed manifest must verify
    # before any live change. (Coverage note: the manifest
    # authenticates the release; the marker inventory above is
    # what covers the bundle binary — see the module docstring.)
    mproblem = _verify_staged_manifest(staged_bundle)
    if mproblem is not None:
        _clear_mac_staging(data_dir)
        _log_mac(data_dir, f"Mac update {version} aborted before "
                           f"apply: {mproblem}")
        return {"state": "rolled_back", "version": version,
                "reason": f"staged manifest failed verification "
                          f"({mproblem}); the live bundle was not "
                          f"touched"}
    install_dir = current.parent
    if not _writable_probe(install_dir):
        _log_mac(data_dir, f"Mac update {version} cannot apply: "
                           f"install location {install_dir} is not "
                           f"writable")
        return {"state": "needs_manual", "version": version,
                "message": "VYUK's install folder isn't writable, "
                           "so the staged update can't be applied "
                           "automatically — drag the newer VYUK.app "
                           "into place by hand to update"}
    from_version = _bundle_version(current) or VERSION
    backup_dir = _mac_backup_root(data_dir) / from_version
    backup_bundle = backup_dir / current.name
    # 1) Back up the current bundle (the whole .app — data/
    # lives outside it and never enters a backup by
    # construction).
    try:
        if backup_dir.exists():
            shutil.rmtree(backup_dir)
        backup_dir.mkdir(parents=True, exist_ok=True)
    except Exception as exc:  # noqa: BLE001
        _log_mac(data_dir, f"Mac update {version}: backup dir "
                           f"failed, apply aborted: {exc}")
        return {"state": "error", "version": version,
                "message": f"couldn't back up the current build: "
                           f"{exc}"[:300]}
    # Gate B (P0-4), Mac shape: the journal is written BEFORE
    # any live move, so a crash mid-swap is recoverable on next
    # startup. The version is verified BEFORE the move and the
    # move is an atomic rename — together those are the Mac form
    # of "version file copied last": no mixed tree can ever
    # report the new version.
    journal = {"kind": _MAC_KIND, "version": version,
               "from_version": from_version,
               "backup_dir": f"{_BACKUP_DIRNAME}/{from_version}",
               "bundle": current.name,
               "inventory": sorted(inventory), "phase": "swapping"}
    try:
        _write_mac_journal(journal, data_dir)
    except Exception as exc:  # noqa: BLE001 — journal failure means
        # the swap must not start: an unjournaled swap is unrecoverable
        _log_mac(data_dir, f"Mac update {version}: journal failed, "
                           f"apply aborted: {exc}")
        return {"state": "error", "version": version,
                "message": "couldn't record the update journal: "
                           f"{exc}"[:300]}
    # 2) Swap: old bundle -> backup, staged bundle -> its place.
    # The install location keeps the bundle NAME the user
    # installed (normally VYUK.app); the staged bundle is
    # renamed to it.
    target = install_dir / current.name
    failure = _move_bundle(current, backup_bundle)
    if failure is not None:
        _remove_mac_journal(data_dir)
        _log_mac(data_dir, f"Mac update {version}: backup move "
                           f"failed, apply aborted: {failure}")
        if "different disk" in failure:
            return {"state": "needs_manual", "version": version,
                    "message": failure}
        return {"state": "error", "version": version,
                "message": failure[:300]}
    failure = _move_bundle(staged_bundle, target)
    if failure is not None:
        # The old bundle is already in backup: restore it before
        # reporting, so the install location is never left empty.
        restore = _move_bundle(backup_bundle, target)
        _clear_mac_staging(data_dir)
        _remove_mac_journal(data_dir)
        if restore is not None:
            _log_mac(data_dir, f"Mac update {version} FAILED "
                               f"mid-swap and rollback was incomplete: "
                               f"{restore}")
            return {"state": "error", "version": version,
                    "message": "the update failed mid-apply and the "
                               "automatic rollback was incomplete — "
                               "reinstall VYUK to be safe"}
        _log_mac(data_dir, f"Mac update {version} failed mid-swap "
                           f"({failure}); rolled back to "
                           f"{from_version}")
        return {"state": "rolled_back", "version": version,
                "reason_code": "apply_failed",
                "reason": f"apply failed partway ({failure}); the "
                          f"previous build was restored"}
    # 3) Post-swap verification: the bundle in place must report
    # the new version. A rename cannot change bytes, so the
    # inventory re-hash that Windows does after its copy is not
    # repeated here — the version read is the check that the
    # right bundle landed.
    if _bundle_version(target) != version:
        # The new bundle is in place but reports the wrong
        # version: move it aside (it is reproducible from the
        # download, and staging is about to be cleared) and
        # restore the backup.
        aside = backup_dir / "failed-swap.app"
        if aside.exists():
            shutil.rmtree(aside, ignore_errors=True)
        _move_bundle(target, aside)
        restore = _move_bundle(backup_bundle, target)
        _clear_mac_staging(data_dir)
        _remove_mac_journal(data_dir)
        if restore is not None:
            _log_mac(data_dir, f"Mac update {version}: post-swap "
                               f"version check failed and rollback "
                               f"was incomplete: {restore}")
            return {"state": "error", "version": version,
                    "message": "the update failed verification "
                               "after the swap and the automatic "
                               "rollback was incomplete — reinstall "
                               "VYUK to be safe"}
        _log_mac(data_dir, f"Mac update {version}: the swapped-in "
                           f"bundle reports the wrong version; "
                           f"rolled back to {from_version}")
        return {"state": "rolled_back", "version": version,
                "reason_code": "apply_failed",
                "reason": "the swapped-in bundle reports the wrong "
                          "version; the previous build was restored"}
    # 4) Success: mark the journal done, record, clear staging,
    # remove the journal, report. The caller relaunches the new
    # bundle (see relaunch_bundle); this process must not
    # continue — it is the old binary, and its bundle has moved.
    journal["phase"] = "done"
    try:
        _write_mac_journal(journal, data_dir)
    except Exception:  # noqa: BLE001 — the swap already succeeded
        pass
    record = {"from": from_version, "to": version, "at": _now_iso(),
              "bundle": current.name,
              "inventory": sorted(inventory),
              "backup_dir": f"{_BACKUP_DIRNAME}/{from_version}"}
    _write_mac_applied(record, data_dir)
    _clear_mac_staging(data_dir)
    _remove_mac_journal(data_dir)
    _log_mac(data_dir, f"Mac updated {from_version} -> {version}")
    return {"state": "applied", "from": from_version, "to": version,
            "relaunch_bundle": str(target),
            "detail": "the new VYUK is in place — relaunching it now"}


def _recover_interrupted_mac(journal: dict, bundle, data_dir) -> dict:
    """Recovers from a previous Mac apply that started swapping
    and never finished cleanly. Phase "done" means the swap
    completed and verified and only cleanup was interrupted —
    rolling back a completed update would be a downgrade, so it
    is cleaned up and reported as applied. Any other phase means
    the install location may hold the old bundle, the new
    bundle, or nothing: the version on disk decides. A missing
    backup is an error that touches nothing."""
    version = journal.get("version")
    from_version = journal.get("from_version")
    if journal.get("phase") == "done":
        _clear_mac_staging(data_dir)
        _remove_mac_journal(data_dir)
        _log_mac(data_dir, f"previous Mac update to {version} had "
                           f"completed before startup was interrupted; "
                           f"staging cleaned up")
        return {"state": "applied", "from": from_version, "to": version,
                "detail": "a previous update had completed before "
                          "startup was interrupted; staging cleaned up"}
    lexical = _lexical_bundle_path(bundle)
    if lexical is None:
        _log_mac(data_dir, f"interrupted Mac update to {version} "
                           f"cannot be recovered: the installed bundle "
                           f"could not be found")
        return {"state": "error", "version": version,
                "message": "a previous update was interrupted and "
                           "the installed VYUK.app could not be found "
                           "— reinstall VYUK by hand to be safe"}
    target = lexical
    install_dir = lexical.parent
    backup_rel = journal.get("backup_dir")
    backup_dir = _mac_data_dir(data_dir) / backup_rel \
        if isinstance(backup_rel, str) and backup_rel else None
    bundle_name = journal.get("bundle") or lexical.name
    backup_bundle = backup_dir / bundle_name \
        if backup_dir is not None else None
    if backup_bundle is None or not backup_bundle.is_dir():
        _log_mac(data_dir, f"interrupted Mac update to {version} "
                           f"cannot be recovered: its backup is missing")
        return {"state": "error", "version": version,
                "message": "a previous update was interrupted and "
                           "its backup is missing — the install may "
                           "be mixed-version; reinstall VYUK by hand "
                           "to be safe"}
    if not target.is_dir():
        # The crash landed between the two renames: the old
        # bundle is in backup and the install location is empty.
        # Restore it — there is nothing to move aside.
        failure = _move_bundle(backup_bundle, target)
        _clear_mac_staging(data_dir)
        _remove_mac_journal(data_dir)
        if failure is not None:
            _log_mac(data_dir, f"interrupted Mac update to {version} "
                               f"rollback was incomplete: {failure}")
            return {"state": "error", "version": version,
                    "message": "a previous update was interrupted "
                               "and its automatic rollback was "
                               "incomplete — reinstall VYUK to be safe"}
        _log_mac(data_dir, f"interrupted Mac update to {version} "
                           f"rolled back to {from_version}")
        return {"state": "rolled_back", "version": version,
                "reason_code": "interrupted",
                "reason": "the previous update was interrupted "
                          "partway; the previous build was restored "
                          "and the staged update discarded"}
    live_version = _bundle_version(target)
    if live_version == from_version:
        # The swap never started: the old bundle is still in
        # place. Nothing to restore — just clean up.
        _clear_mac_staging(data_dir)
        _remove_mac_journal(data_dir)
        _log_mac(data_dir, f"interrupted Mac update to {version}: "
                           f"the old build was still in place; "
                           f"staging discarded")
        return {"state": "rolled_back", "version": version,
                "reason_code": "interrupted",
                "reason": "the previous update was interrupted "
                          "before swapping; the previous build was "
                          "still in place and the staged update "
                          "discarded"}
    if live_version == version:
        # The swap completed but the journal never reached
        # "done": rolling back a completed update would be a
        # downgrade, so keep the new bundle and clean up. (This
        # differs from the Windows recovery, deliberately: a
        # bundle swap is atomic, so a new bundle in place with a
        # "swapping" journal is a completed swap, not a mixed
        # tree — there is no mixed state to fear.)
        _clear_mac_staging(data_dir)
        _remove_mac_journal(data_dir)
        _log_mac(data_dir, f"interrupted Mac update to {version}: "
                           f"the new bundle was already in place; "
                           f"kept it and cleaned up")
        return {"state": "applied", "from": from_version,
                "to": version,
                "detail": "a previous update had already swapped "
                          "the new bundle in before startup was "
                          "interrupted; the new build was kept",
                "relaunch_bundle": str(target)}
    # Anything else: restore the backup. The bundle in place, if
    # any, is moved aside first; it is reproducible from the
    # download, and staging is cleared below.
    aside = backup_dir / "failed-swap.app"
    if aside.exists():
        shutil.rmtree(aside, ignore_errors=True)
    failure = _move_bundle(target, aside)
    if failure is not None:
        _log_mac(data_dir, f"interrupted Mac update to {version} "
                           f"rollback was incomplete: {failure}")
        return {"state": "error", "version": version,
                "message": "a previous update was interrupted "
                           "and its automatic rollback was "
                           "incomplete — reinstall VYUK to be safe"}
    failure = _move_bundle(backup_bundle, target)
    _clear_mac_staging(data_dir)
    _remove_mac_journal(data_dir)
    if failure is not None:
        _log_mac(data_dir, f"interrupted Mac update to {version} "
                           f"rollback was incomplete: {failure}")
        return {"state": "error", "version": version,
                "message": "a previous update was interrupted and "
                           "its automatic rollback was incomplete — "
                           "reinstall VYUK to be safe"}
    _log_mac(data_dir, f"interrupted Mac update to {version} rolled "
                       f"back to {from_version}")
    return {"state": "rolled_back", "version": version,
            "reason_code": "interrupted",
            "reason": "the previous update was interrupted "
                      "partway; the previous build was restored and "
                      "the staged update discarded"}


def _perform_rollback_mac(journal: dict, bundle, data_dir) -> dict:
    """Completes a rollback requested by rollback_to_previous_mac.
    Moves the current bundle aside, moves the backup bundle into
    place, verifies the Info.plist version reads the target
    build, and only then drops the aside bundle and the applied
    record. On any failure the journal is still removed (a failed
    rollback must not loop at every startup) but the backup is
    KEPT, so the rollback can be retried or done by hand. Never
    raises."""
    version = journal.get("version")
    from_version = journal.get("from_version")
    current = _current_bundle(bundle)
    if current is None:
        _remove_mac_journal(data_dir)
        _log_mac(data_dir, "Mac rollback cannot run: the installed "
                           "bundle could not be found")
        return {"state": "error",
                "message": "the installed VYUK.app could not be "
                           "found — reinstall VYUK by hand to be safe"}
    if not version or parse_version(version) is None:
        _remove_mac_journal(data_dir)
        _log_mac(data_dir, "Mac rollback request has no valid target "
                           "version — journal discarded, nothing changed")
        return {"state": "error",
                "message": "the rollback request is malformed — "
                           "nothing was changed"}
    backup_rel = journal.get("backup_dir")
    backup_dir = _mac_data_dir(data_dir) / backup_rel \
        if isinstance(backup_rel, str) and backup_rel else None
    bundle_name = journal.get("bundle") or current.name
    backup_bundle = backup_dir / bundle_name \
        if backup_dir is not None else None
    if backup_bundle is None or not backup_bundle.is_dir():
        _remove_mac_journal(data_dir)
        _log_mac(data_dir, f"Mac rollback to {version} cannot run: "
                           f"its backup is missing")
        return {"state": "error", "version": version,
                "message": "the previous build's backup is missing "
                           "— the install may have been cleaned; "
                           "reinstall VYUK by hand to be safe"}
    install_dir = current.parent
    target = install_dir / current.name
    aside = _mac_backup_root(data_dir) / ".rollback-aside.app"
    moved_aside = False
    if target.is_dir():
        if aside.exists():
            shutil.rmtree(aside, ignore_errors=True)
        failure = _move_bundle(target, aside)
        if failure is not None:
            _remove_mac_journal(data_dir)
            _log_mac(data_dir, f"Mac rollback to {version} could not "
                               f"move the current bundle aside: "
                               f"{failure}")
            return {"state": "error", "version": version,
                    "message": "the rollback could not move the "
                               "current build aside — reinstall VYUK "
                               "by hand to be safe"}
        moved_aside = True
    failure = _move_bundle(backup_bundle, target)
    if failure is not None:
        if moved_aside:
            _move_bundle(aside, target)  # best effort; journal is gone
        _remove_mac_journal(data_dir)
        _log_mac(data_dir, f"Mac rollback to {version} was "
                           f"incomplete: {failure}")
        return {"state": "error", "version": version,
                "message": "the rollback was incomplete — reinstall "
                           "VYUK by hand to be safe"}
    if _bundle_version(target) != version:
        # Wrong bundle landed: put the aside bundle back if there
        # was one; the backup copy is gone (it moved), so a retry
        # needs a fresh backup — report honestly.
        if moved_aside:
            failed = backup_dir / "failed-rollback.app"
            if failed.exists():
                shutil.rmtree(failed, ignore_errors=True)
            _move_bundle(target, failed)
            _move_bundle(aside, target)
        _remove_mac_journal(data_dir)
        _log_mac(data_dir, f"Mac rollback to {version} restored "
                           f"files but the version reads differently")
        return {"state": "error", "version": version,
                "message": "the rollback restored files but the "
                           "version still reads differently — "
                           "reinstall VYUK by hand to be safe"}
    _clear_mac_staging(data_dir)
    _remove_mac_journal(data_dir)
    # Mac catch-up M6: the build being left is the one on disk,
    # not the journal's claim about it — the Info.plist version
    # of the bundle that was actually moved aside is the truth
    # (mirrors the updates track's Phase 4 fix in the tree
    # _perform_rollback, which reads the live version file).
    # Read it BEFORE the aside bundle is deleted below.
    leaving_version = _bundle_version(aside) if moved_aside else None
    leaving_version = leaving_version or from_version
    if moved_aside:
        shutil.rmtree(aside, ignore_errors=True)
    if backup_dir is not None:
        # The backup bundle moved into place, so its directory
        # is empty now — remove it so the same rollback cannot
        # be requested twice.
        shutil.rmtree(backup_dir, ignore_errors=True)
    try:
        _mac_applied_path(data_dir).unlink(missing_ok=True)
    except OSError:
        pass
    # And the rollback carries its reason code (see
    # rollback_to_previous_mac): the updates track records WHY,
    # and the Mac return must name it the same way.
    reason_code = journal.get("reason_code")
    if reason_code not in _MAC_ROLLBACK_REASONS:
        reason_code = "user_requested"
    _log_mac(data_dir, f"Mac rolled back {leaving_version} -> {version}; "
                       f"restart to run the previous build")
    return {"state": "rolled_back", "version": version,
            "from": leaving_version, "reason_code": reason_code,
            "relaunch_bundle": str(target),
            "detail": "the previous build was restored — relaunching "
                      "it now"}


# ---------------------------------------------------------------------------
# pending / rollback-available / rollback-request / discard — the
# Settings-facing seams (Mac paths; same shapes as Windows).
# ---------------------------------------------------------------------------


def pending_update_mac(data_dir=None) -> dict | None:
    """The staged Mac update awaiting the next restart, or None."""
    marker = _read_mac_marker(data_dir)
    if marker is None:
        return None
    bundle = (_mac_staging_dir(data_dir) / marker["version"]
              / marker["bundle"])
    if not bundle.is_dir():
        return None
    return {
        "state": "staged",
        "version": marker["version"],
        "notes": marker.get("notes", ""),
        "staged_at": marker.get("staged_at"),
        "current_version": VERSION,
        "bundle": marker["bundle"],
    }


def rollback_available_mac(data_dir=None) -> dict:
    """The previous build that can be restored, or a
    no-availability report. Scans data/update_backup/ for a
    backup bundle whose Info.plist reads a build strictly OLDER
    than the running one; the newest such backup wins. A backup
    whose version is missing or garbled is skipped, never
    trusted by directory name. Returns {"available": bool,
    "version": str | None, "from_version": str,
    "backup_dir": str | None}."""
    backup_root = _mac_backup_root(data_dir)
    best: tuple[tuple[int, ...], str, object] | None = None
    if backup_root.is_dir():
        try:
            children = sorted(backup_root.iterdir())
        except OSError:
            children = []
        for child in children:
            if not child.is_dir():
                continue
            for candidate in sorted(child.iterdir()):
                if not candidate.is_dir() \
                        or candidate.suffix != ".app":
                    continue
                ver = _bundle_version(candidate)
                parsed = parse_version(ver) if ver else None
                if parsed is None:
                    continue
                if not version_newer(VERSION, ver):
                    continue
                if best is None or parsed > best[0]:
                    best = (parsed, ver, child)
    if best is None:
        return {"available": False, "version": None,
                "from_version": VERSION, "backup_dir": None}
    return {"available": True, "version": best[1],
            "from_version": VERSION, "backup_dir": str(best[2])}


def rollback_to_previous_mac(bundle=None, data_dir=None,
                             reason: str = "user_requested") -> dict:
    """Request a rollback to the previous build. Writes a
    rollback journal and returns {"state": "rollback_pending",
    ...} — the restore itself runs inside apply_staged_mac() at
    next startup, because a running app must not overwrite its
    own bundle. Refuses when there is nothing to roll back to,
    when an interrupted apply's journal is still pending
    recovery, or when a newer update is already staged. Never
    raises.

    Mac catch-up M6: `reason` is WHY the rollback is happening
    (updates track Phase 4 vocabulary: revoked /
    would_not_start / user_requested / interrupted /
    apply_failed). It is stored as ``reason_code`` in the
    journal and returned, so _perform_rollback_mac can report
    it and the updates-track surfaces can build their sentence
    from it. Any other value reads as "user_requested" rather
    than inventing a reason."""
    if reason not in _MAC_ROLLBACK_REASONS:
        reason = "user_requested"
    try:
        avail = rollback_available_mac(data_dir)
        if not avail.get("available"):
            return {"state": "none",
                    "message": "no previous build is available to "
                               "roll back to — no update backup was "
                               "found"}
        version = str(avail["version"])
        if _mac_journal_path(data_dir).is_file():
            return {"state": "error", "version": version,
                    "message": "a previous update was interrupted — "
                               "restart VYUK once to let it recover "
                               "before rolling back"}
        if _read_mac_marker(data_dir) is not None:
            return {"state": "error", "version": version,
                    "message": "a newer update is already downloaded "
                               "— discard it or restart to install it "
                               "before rolling back"}
        current = _current_bundle(bundle)
        applied = _read_mac_applied(data_dir)
        inventory = applied.get("inventory") \
            if isinstance(applied, dict) else None
        degraded = not isinstance(inventory, list)
        if degraded:
            inventory = []
        journal = {"kind": _MAC_KIND, "phase": "rollback_requested",
                   "version": version, "from_version": VERSION,
                   "backup_dir": f"{_BACKUP_DIRNAME}/{version}",
                   "bundle": current.name if current is not None
                   else "VYUK.app",
                   "reason_code": reason,
                   "inventory": sorted(str(r) for r in inventory)}
        try:
            _write_mac_journal(journal, data_dir)
        except Exception as exc:  # noqa: BLE001 — journal failure
            # means the request must not be reported as pending
            return {"state": "error", "version": version,
                    "message": f"couldn't record the rollback "
                               f"request: {exc}"[:300]}
        _log_mac(data_dir, f"Mac rollback to {version} requested; "
                           f"it completes at next startup")
        detail = ("restart VYUK to complete the rollback to the "
                  "previous build")
        if degraded:
            detail += (" (the update's file list is unavailable, so "
                       "the rollback restores the whole previous "
                       "bundle as-is)")
        return {"state": "rollback_pending", "version": version,
                "from_version": VERSION, "reason_code": reason,
                "detail": detail}
    except Exception as exc:  # noqa: BLE001 — a rollback request
        return {"state": "error",  # must never break Settings
                "message": f"couldn't request the rollback: {exc}"}


def discard_staged_update_mac(data_dir=None) -> dict:
    """Throw away a staged (downloaded, not yet installed) Mac
    update: removes the whole staging dir including its marker,
    so pending_update_mac() reports nothing afterwards and the
    next startup installs nothing. Returns {"state":
    "discarded", "version"} or {"state": "none"} when nothing
    was staged. Never raises."""
    try:
        marker = _read_mac_marker(data_dir)
        if marker is None:
            _clear_mac_staging(data_dir)
            return {"state": "none",
                    "message": "no staged update to discard"}
        version = marker.get("version")
        _clear_mac_staging(data_dir)
        _log_mac(data_dir, f"discarded staged Mac update {version}")
        return {"state": "discarded", "version": version}
    except Exception as exc:  # noqa: BLE001 — discarding must
        return {"state": "error",  # never break Settings
                "message": f"couldn't discard the staged update: "
                           f"{exc}"}


# ---------------------------------------------------------------------------
# Relaunch — the handoff after a successful swap. The new bundle
# is launched with `open` (LaunchServices) and this process is
# expected to exit; `relaunch_bundle` itself only spawns and
# reports. `runner` is the test seam (a callable taking the argv
# list and returning an object with a `returncode`).
# ---------------------------------------------------------------------------


def relaunch_bundle(bundle, runner=None) -> bool:
    """Launches the (newly installed) bundle at `bundle` with
    `open` and returns True when the launch was spawned. Never
    raises — a failed relaunch is False, and the caller (main.py)
    exits with a plain-words message instead of launching a
    broken old window."""
    argv = ["open", str(bundle)]
    try:
        if runner is not None:
            done = runner(argv)
            return getattr(done, "returncode", 1) == 0
        done = subprocess.run(argv, timeout=30, capture_output=True,
                              check=False)
        return done.returncode == 0
    except Exception:  # noqa: BLE001 — a failed relaunch is False
        return False
