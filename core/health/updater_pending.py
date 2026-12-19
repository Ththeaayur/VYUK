"""pending_update() — split from updater.py (B24)."""
from __future__ import annotations

import json
from ..version import VERSION, parse_version
from .updater_paths import (  # INTENTIONAL: shared helpers
    _DOWNLOAD_PAGE_URL,
    _frozen_windows,
    _manual_install_message,
    _marker_path,
    _read_state_text,
    _staging_dir,
)


# ---------------------------------------------------------------------------
# pending_update() — what the Settings UI shows
# ---------------------------------------------------------------------------


def _read_marker() -> dict | None:
    try:
        marker = json.loads(_read_state_text(_marker_path()))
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
    tree = _staging_dir() / marker["version"]
    if not tree.is_dir():
        return None
    notes = marker.get("notes")
    notes = "".join(c if c >= " " and c != "\x7f" else " "
                    for c in notes)[:4000] \
        if isinstance(notes, str) else ""
    staged_at = marker.get("staged_at")
    staged_at = staged_at[:64] if isinstance(staged_at, str) else None
    if _frozen_windows():
        return {
            "state": "needs_manual",
            "manual_install": True,
            "version": marker["version"],
            "notes": notes,
            "staged_at": staged_at,
            "current_version": VERSION,
            "download_url": _DOWNLOAD_PAGE_URL,
            "message": _manual_install_message(marker["version"]),
        }
    return {
        "state": "staged",
        "version": marker["version"],
        "notes": notes,
        "staged_at": staged_at,
        "current_version": VERSION,
    }
