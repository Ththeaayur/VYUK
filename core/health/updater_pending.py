"""pending_update() — split from updater.py (B24)."""
from __future__ import annotations

from ..version import VERSION, canonical_version, parse_version, version_newer
from .updater_paths import (  # INTENTIONAL: shared helpers
    _DOWNLOAD_PAGE_URL,
    _flatten_text,
    _frozen_windows,
    _manual_install_message,
    _marker_path,
    _parse_state_json,
    _read_state_text,
    _staging_dir,
)


# ---------------------------------------------------------------------------
# pending_update() — what the Settings UI shows
# ---------------------------------------------------------------------------


def _read_marker() -> dict | None:
    try:
        marker = _parse_state_json(_read_state_text(_marker_path()))
    except Exception:  # noqa: BLE001 — absent/corrupt marker = nothing staged
        return None
    if not isinstance(marker, dict) or \
            parse_version(marker.get("version")) is None:
        return None
    return marker


def pending_update() -> dict | None:
    """The staged update awaiting the next restart, or None.

    A carried-over staged tree on frozen Windows cannot apply
    in place, so it reports needs_manual with the installer
    wording instead of hiding until startup discards it."""
    marker = _read_marker()
    if marker is None:
        return None
    version = canonical_version(marker.get("version"))
    if version is None or not version_newer(version, VERSION):
        return None
    files = marker.get("files")
    if not isinstance(files, dict) or not files:
        return None
    from .updater_protect import _is_protected_rel
    seen = set()
    for rel, sha in files.items():
        parts = rel.split("/") if isinstance(rel, str) else []
        if not isinstance(rel, str) or not rel or "\\" in rel or \
                rel.startswith("/") or any(
                    part in ("", ".", "..") for part in parts) or \
                parts[0].lower() == "data" or \
                _is_protected_rel(rel) or rel.lower() in seen or \
                not isinstance(sha, str) or len(sha) != 64 or any(
                    c not in "0123456789abcdef" for c in sha.lower()):
            return None
        seen.add(rel.lower())
    tree = _staging_dir() / marker["version"]
    if tree.is_symlink() or not tree.is_dir():
        return None
    notes = _flatten_text(marker.get("notes"))
    staged_at = marker.get("staged_at")
    staged_at = _flatten_text(staged_at, 64) or None
    if _frozen_windows():
        return {
            "state": "needs_manual",
            "manual_install": True,
            "version": version,
            "notes": notes,
            "staged_at": staged_at,
            "current_version": VERSION,
            "download_url": _DOWNLOAD_PAGE_URL,
            "message": _manual_install_message(version),
        }
    return {
        "state": "staged",
        "version": version,
        "notes": notes,
        "staged_at": staged_at,
        "current_version": VERSION,
    }
