"""The update check, by voice (Wave 4c wiring fix, W-72).

The updater itself (core/health/updater.py) has checked the feed
since v5.2 and verified its Ed25519 signature since the signed-feed
work — but no voice path ever ran it: the only caller was the
Settings Updates card (gui/window_brain_services.py). This module
is the one thin voice read over that seam: it runs the same
check() the card runs and speaks the state in plain words.

  check_for_updates (W-72, T0 read) — health.updater.check

The trust rule is the checker's, not the tool's: an unsigned,
missing or wrong signature reads "untrusted" and nothing the
feed says is acted on or repeated — the tool speaks the refusal,
never the feed's version or URL. A signed feed that names a newer
build reads "available" with the version and notes; the download
itself is still the owner's tap (the card's Download button), so
this tool offers nothing and installs nothing.
"""

from __future__ import annotations

from datetime import datetime, timezone

from .health.updater_paths import _flatten_text
from .version import canonical_version


def _human_bytes(n) -> str:
    """Plain-words byte count, mirroring
    core/health/updater_stage._human_bytes (kept local so this
    voice module stays Qt-free and import-light). Never raises."""
    try:
        if isinstance(n, bool):
            return "unknown"
        value = float(int(n))
    except (TypeError, ValueError, OverflowError):
        return "unknown"
    if value != value or value in (float("inf"), float("-inf")):
        return "unknown"
    if value < 0:
        value = 0.0
    for unit in ("bytes", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "bytes":
                return f"{int(value)} bytes"
            text = f"{value:.1f}"
            if text.endswith(".0"):
                text = text[:-2]
            return f"{text} {unit}"
        value /= 1024
    return f"{int(value)} bytes"


def _progress_numbers(snap: dict):
    """(downloaded_str, total_str|None, pct|None, speed_str|None,
    eta_str|None) for a download_progress() snapshot. Speed and
    ETA are computed ONLY from started_at + downloaded, honestly:
    no speed before 1 s has elapsed or 0 bytes have landed, no
    ETA without a known total or a positive speed."""
    def bounded(value):
        if isinstance(value, bool):
            return None
        try:
            number = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return min(max(0, number), 10 ** 15)
    downloaded = bounded(snap.get("downloaded")) or 0
    total = bounded(snap.get("total"))
    pct = min(100.0, 100.0 * downloaded / total) if total else None
    speed = eta = None
    started_at = snap.get("started_at")
    if started_at and downloaded > 0:
        try:
            start = datetime.fromisoformat(
                str(started_at).replace("Z", "+00:00"))
            if start.tzinfo is None:
                start = start.replace(tzinfo=timezone.utc)
            elapsed = (datetime.now(timezone.utc) - start
                       ).total_seconds()
        except (ValueError, TypeError):
            elapsed = 0.0
        if elapsed >= 1.0:
            rate = downloaded / elapsed
            if rate > 0:
                speed = f"{_human_bytes(rate)}/s"
                if total and total > downloaded:
                    remaining = (total - downloaded) / rate
                    if remaining < 60:
                        eta = f"about {int(remaining)} seconds"
                    elif remaining < 3600:
                        eta = (f"about {int(remaining // 60)} "
                               f"minutes")
                    else:
                        eta = (f"about {remaining / 3600:.1f} "
                               "hours")
    return (_human_bytes(downloaded),
            _human_bytes(total) if total is not None else None,
            pct, speed, eta)


def check_update_download_progress() -> str:
    """\"How's the update download going?\" (updates Phase 3,
    U-12) — a thin voice read over updater.download_progress(),
    following the check_for_updates pattern (T0 read: it changes
    nothing). Speaks real bytes/total (or \"size unknown\") and
    the state; speed/ETA only when _progress_numbers can compute
    them honestly. Never raises."""
    try:
        from .health import updater as _updater
        snap = _updater.download_progress()
    except Exception as exc:  # noqa: BLE001
        return ("I couldn't read the update download progress "
                f"just now ({_flatten_text(str(exc), 300)}).")
    if not isinstance(snap, dict):
        return "No update download is running."
    state = snap.get("state") if snap.get("state") in (
        "idle", "downloading", "paused", "cancelled", "done",
        "error") else "error"
    version = canonical_version(snap.get("version")) or ""
    dl, total, pct, speed, eta = _progress_numbers(snap)
    if state == "idle":
        return ("No update download is running — nothing has "
                "been downloaded in this session.")
    what = f"VYUK {version}" if version else "The update"
    if total is None:
        amounts = f"{dl} downloaded, size unknown"
    else:
        amounts = f"{dl} of {total}"
        if pct is not None:
            amounts += f" ({pct:.0f}%)"
    extra = ""
    if speed:
        extra += f", {speed}"
        if eta:
            extra += f", {eta} left"
    if state == "downloading":
        return f"{what} is downloading — {amounts}{extra}."
    if state == "paused":
        return (f"{what} download is paused at {amounts} — "
                "the partial file is kept, so it can resume "
                "where it left off.")
    if state == "cancelled":
        return (f"{what} download was cancelled at {amounts} — "
                "the partial file is kept so you can resume it "
                "later.")
    if state == "done":
        return (f"{what} finished downloading — {amounts}. "
                "Restart VYUK to install it.")
    return (f"{what} download ran into an error at {amounts} — "
            "nothing was staged.")


def check_for_updates(result: dict | None = None) -> str:
    """\"Is there a new version of VYUK?\" — the update check,
    spoken. Runs the same check() the Settings Updates card runs:
    the feed is fetched, its detached Ed25519 signature is
    verified against the pinned release key BEFORE anything in it
    is parsed, and only then is the state reported. An untrusted
    feed is a refusal, never a version.

    ``result`` is an already-fetched check() result (the
    download_update path passes the one it already has, so the
    stepping-stone line is spoken from it instead of fetching
    the feed a second time). When None, check() runs here."""
    from .health import updater as _updater

    if result is None:
        result = _updater.check()
    if not isinstance(result, dict):
        result = {"state": "error"}
    state = result.get("state") if result.get("state") in (
        "available", "up_to_date", "not_offered", "revoked",
        "untrusted", "no_feed", "error") else "error"
    current = canonical_version(result.get("current_version")) or ""
    if state == "available":
        version = canonical_version(result.get("version")) or ""
        notes = _flatten_text(result.get("notes")).strip()
        line = (f"Yes — VYUK {version} is available"
                + (f" (you have {current})" if current else "")
                + ".")
        if result.get("applies") is False:
            minimum = canonical_version(
                result.get("min_version")) or "a newer version"
            line += (f" It needs version {minimum} first, so "
                     "install that one before this one.")
        if result.get("manual_install") is True:
            message = _flatten_text(
                result.get("message"), 1000).strip()
            if message:
                line += f" {message}"
            else:
                url = _flatten_text(
                    result.get("download_url"), 2048).strip()
                line += (" This installed copy cannot update "
                         "itself in place. Download the new "
                         f"installer from {url} and run it to "
                         "update.")
        if notes:
            line += f" {notes}"
        return line
    if state == "up_to_date":
        return (f"You're up to date"
                + (f" — VYUK {current} is the latest build."
                   if current else "."))
    if state == "not_offered":
        version = canonical_version(result.get("version")) or ""
        reason = _flatten_text(result.get("message"), 1000).strip()
        line = f"VYUK {version} exists" if version else "A new version exists"
        line += " but it isn't offered to this install yet"
        if reason:
            line += f" ({reason})"
        return line + "."
    if state == "revoked":
        version = canonical_version(result.get("version")) or ""
        reason = _flatten_text(result.get("message"), 1000).strip()
        line = (f"VYUK {version} was pulled back" if version
                else "The latest version was pulled back")
        if reason:
            line += f" ({reason})"
        return line + "."
    if state == "untrusted":
        return ("I couldn't trust the update feed — its signature "
                "didn't verify, so I won't act on anything it "
                "says. No update is offered until the feed is "
                "signed properly.")
    if state == "no_feed":
        return "No update feed is configured for this build, so I can't check."
    message = _flatten_text(result.get("message"), 1000).strip()
    return ("I couldn't check for updates"
            + (f": {message}" if message else "."))


def register_all(registry) -> None:
    """Register the Wave 4c update tool on a registry (the
    phase18_voice_tools coordinator pattern: the module owns its
    catalogue, the pack only wires it in)."""
    registry.register(
        name="check_for_updates",
        description=(
            "Check whether a newer VYUK is available. Runs the "
            "update-feed check — the feed's Ed25519 signature is "
            "verified against the pinned release key before "
            "anything in it is trusted. Use for 'is there a new "
            "version of VYUK?', 'check for updates'. Answers "
            "up-to-date, available (with the version), not offered "
            "yet, pulled back, or untrusted — an untrusted feed "
            "is refused, never reported as an update. This only "
            "checks; it never downloads or installs anything."),
        parameters={"type": "object", "properties": {}},
        handler=check_for_updates,
    )
    registry.register(
        name="check_update_download_progress",
        description=(
            "How is the update download going? Reads the live "
            "update-download progress — bytes downloaded of the "
            "total (or size unknown), and whether it is "
            "downloading, paused, cancelled, done or idle — with "
            "speed and ETA when they can be computed from the "
            "download so far. Use for 'how is the update download "
            "going?', 'is the update still downloading?'. A read "
            "only; it never starts, pauses or cancels anything."),
        parameters={"type": "object", "properties": {}},
        handler=check_update_download_progress,
    )
