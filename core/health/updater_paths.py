"""Paths, constants, log + hash helpers — split from updater.py (B24)."""
from __future__ import annotations

import ast
import hashlib
import os
import shutil
import sys
import threading
from .. import config_spec
from datetime import datetime, timezone
from pathlib import Path


# ---------------------------------------------------------------------------
# Paths. The package root is derived from this file (core/ sits directly
# under it), exactly how config.py builds DATA_DIR. NOVA_APP_ROOT is a
# test/diagnostic seam (the NOVA_ASSETS_DIR precedent in local_assets):
# when set, it replaces the derived root.
# ---------------------------------------------------------------------------

_STAGING_DIRNAME = "update_staging"
_MARKER_NAME = "staged.json"
_APPLIED_NAME = "update_applied.json"
_BACKUP_DIRNAME = "update_backup"
_CHECK_TIMEOUT_S = 8
_DOWNLOAD_TIMEOUT_S = 30
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}

# Gate B (master audit P0-3/P1-4/P0-4) — updater correctness.
_JOURNAL_NAME = "update_apply.json"
_VERSION_REL = "core/version.py"
_MANIFEST_NAME = "install_manifest.json"
_MANIFEST_SIG_NAME = "install_manifest.json.sig"
# Credential-shaped basenames that must never arrive via an update
# payload and never be overwritten or deleted by apply/rollback.
# ".env.example" is the SHIPPED TEMPLATE and is explicitly NOT
# protected — every other ".env.*" is treated as a credential file
# (a broad ".env.*" rejection would refuse our own release zips,
# which carry .env.example at the tree root).
_PROTECTED_BASENAMES = {".env", "google_token.json", ".vyuk_secret_key"}
_DOWNLOAD_PAGE_URL = "https://ththeaayur.github.io/VYUK/"
_RELEASES_URL = "https://github.com/Ththeaayur/VYUK/releases"
_LEGACY_STATE_NAMES = (
    _APPLIED_NAME,
    _JOURNAL_NAME,
    "update_bad_versions.json",
    "update_startup_notice.json",
    "update_last_rollback.json",
    "update_install_id",
    "update_cohorts.json",
    "update_internal.json",
    "update_last_check.json",
    "update_offer.json",
)
_migrated_legacy_state: set[tuple[str, str]] = set()
_RUN_LOCK = threading.Lock()


def _package_root() -> Path:
    override = config_spec.env("NOVA_APP_ROOT").strip()
    if override:
        return Path(override).resolve()
    return Path(__file__).resolve().parent.parent.parent  # Phase 3 H1: module moved one level deeper (core/health/); package root stays at tree root


def _frozen_windows() -> bool:
    return sys.platform.startswith("win") and bool(
        getattr(sys, "frozen", False))


def _manual_install_message(version: str | None = None) -> str:
    named = f"VYUK {version}" if version else "the new version"
    return ("This installed copy cannot update itself in "
            f"place. Download the new installer for {named} "
            f"from {_DOWNLOAD_PAGE_URL} and run it to update. "
            "Nothing was downloaded or changed.")


def _manual_install_result(version: str | None = None) -> dict:
    result = {"state": "needs_manual",
              "manual_install": True,
              "download_url": _DOWNLOAD_PAGE_URL,
              "message": _manual_install_message(version)}
    if version:
        result["version"] = version
    return result


def _manual_rollback_message() -> str:
    return ("This installed copy cannot roll back in place. "
            "To go back to an older version, download that "
            f"version's installer from {_RELEASES_URL} and run "
            "it. Nothing was changed.")


def _migrate_legacy_state(legacy: Path, target: Path) -> list[str]:
    copied: list[str] = []
    try:
        if not legacy.is_dir() or legacy.resolve() == target.resolve():
            return copied
    except OSError:
        return copied
    from ..config import copy_missing_file, copy_missing_tree

    for name in _LEGACY_STATE_NAMES:
        source = legacy / name
        dest = target / name
        try:
            if not source.is_file() or source.is_symlink():
                continue
            target.mkdir(parents=True, exist_ok=True)
            if copy_missing_file(source, dest) == "differing":
                continue
            copied.append(name)
            try:
                source.unlink()
            except OSError:
                pass
        except OSError:
            continue
    for name in (_STAGING_DIRNAME, _BACKUP_DIRNAME):
        source = legacy / name
        dest = target / name
        try:
            if not source.is_dir() or source.is_symlink():
                continue
            if dest.exists() and not dest.is_dir():
                continue
            target.mkdir(parents=True, exist_ok=True)
            result = copy_missing_tree(source, dest)
            if result["differing"]:
                continue
            copied.append(name)
            shutil.rmtree(source, ignore_errors=True)
        except OSError:
            continue
    return copied


def _legacy_migration_complete(legacy: Path, target: Path) -> bool:
    try:
        if not legacy.is_dir() or legacy.resolve() == target.resolve():
            return True
    except OSError:
        return False
    from ..config import _is_prefix_copy

    for name in _LEGACY_STATE_NAMES:
        source = legacy / name
        dest = target / name
        if source.is_file():
            if not dest.is_file() or _is_prefix_copy(dest, source):
                return False
    for name in (_STAGING_DIRNAME, _BACKUP_DIRNAME):
        source = legacy / name
        dest = target / name
        if source.is_dir():
            for path in source.rglob("*"):
                if path.is_file() and not path.is_symlink():
                    moved = dest / path.relative_to(source)
                    if not moved.is_file() or _is_prefix_copy(
                            moved, path):
                        return False
    return True


def _data_dir() -> Path:
    if config_spec.env("NOVA_APP_ROOT").strip():
        return _package_root() / "data"
    from .. import config

    target = Path(config.DATA_DIR)
    if getattr(sys, "frozen", False):
        legacy = _package_root() / "data"
        key = (str(legacy), str(target))
        if key not in _migrated_legacy_state:
            _migrate_legacy_state(legacy, target)
            if _legacy_migration_complete(legacy, target):
                _migrated_legacy_state.add(key)
    return target


def _staging_dir() -> Path:
    return _data_dir() / _STAGING_DIRNAME


def _marker_path() -> Path:
    return _staging_dir() / _MARKER_NAME


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _log(message: str) -> None:
    """One timestamped line in data/activity.log — the codebase's
    convention (see core/confirm_gate.py). Never raises."""
    try:
        log_path = _data_dir() / "activity.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().isoformat(timespec="seconds")
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"{timestamp} | updater | "
                     f"{_flatten_text(message, 2000)}\n")
    except Exception:  # noqa: BLE001 — logging must never break an update
        pass


# ---------------------------------------------------------------------------
# Small shared helpers
# ---------------------------------------------------------------------------


_BIDI_AND_FORMAT = frozenset(
    "\u00ad\u061c\u180e\u200b\u200c\u200d\u200e\u200f"
    "\u202a\u202b\u202c\u202d\u202e\u2060\u2066\u2067"
    "\u2068\u2069\ufeff")


def _flatten_text(value, cap: int = 4000) -> str:
    if not isinstance(value, str):
        return ""
    return "".join(
        c if c >= " " and c != "\x7f"
        and not "\x80" <= c <= "\x9f"
        and c not in _BIDI_AND_FORMAT else " "
        for c in value)[:cap]


def _sha256_of(path: Path) -> str:
    """Streaming SHA-256 hex digest — 1 MB chunks, constant memory
    (same pattern as local_assets.sha256_of)."""
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


_STATE_MAX_BYTES = 1024 * 1024


def _read_state_text(path: Path, cap: int = _STATE_MAX_BYTES) -> str:
    with open(path, "rb") as fh:
        raw = fh.read(cap + 1)
    if len(raw) > cap:
        raise ValueError(f"{path.name} is larger than {cap} bytes")
    return raw.decode("utf-8")


def _parse_state_json(text: str):
    import json

    def no_duplicates(pairs):
        seen = set()
        out = {}
        for key, value in pairs:
            if key in seen:
                raise ValueError(f"duplicate key {key!r} in state file")
            seen.add(key)
            out[key] = value
        return out

    return json.loads(text, object_pairs_hook=no_duplicates)


def _backup_child(data_dir: Path, rel) -> Path | None:
    if not isinstance(rel, str) or len(rel) > 512:
        return None
    parts = rel.replace("\\", "/").split("/")
    if len(parts) != 2 or parts[0] != _BACKUP_DIRNAME or \
            parts[1] in ("", ".", ".."):
        return None
    try:
        root = (Path(data_dir) / _BACKUP_DIRNAME).resolve()
        child = Path(data_dir) / _BACKUP_DIRNAME / parts[1]
        if child.is_symlink():
            return None
        resolved = child.resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if resolved.parent != root or not resolved.is_dir():
        return None
    return resolved


def _quarantine_state_file(path: Path) -> bool:
    if not path.exists():
        return True
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f"{path.name}.corrupt-{stamp}")
    n = 2
    while target.exists():
        target = path.with_name(f"{path.name}.corrupt-{stamp}-{n}")
        n += 1
    try:
        os.replace(path, target)
    except OSError:
        return False
    return True


def _confined_child(base: Path, rel) -> Path | None:
    if not isinstance(rel, str) or not rel or len(rel) > 512:
        return None
    try:
        root = Path(base).resolve()
        child = (root / rel).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    if child == root or not child.is_relative_to(root):
        return None
    return child


def _read_version_file(path: Path) -> str | None:
    try:
        text = _read_state_text(path, 64 * 1024)
        tree = ast.parse(text)
    except (OSError, ValueError, SyntaxError):
        return None
    found = None
    for node in tree.body:
        targets = []
        value = None
        if isinstance(node, ast.Assign):
            targets = node.targets
            value = node.value
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
            value = node.value
        if value is None or not any(
                isinstance(t, ast.Name) and t.id == "VERSION"
                for t in targets):
            continue
        if isinstance(value, ast.Constant) and \
                isinstance(value.value, str) and \
                0 < len(value.value) <= 64:
            found = value.value
        else:
            found = None
    return found
