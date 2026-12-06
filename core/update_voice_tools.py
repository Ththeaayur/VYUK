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


def check_for_updates() -> str:
    """\"Is there a new version of VYUK?\" — the update check,
    spoken. Runs the same check() the Settings Updates card runs:
    the feed is fetched, its detached Ed25519 signature is
    verified against the pinned release key BEFORE anything in it
    is parsed, and only then is the state reported. An untrusted
    feed is a refusal, never a version."""
    from .health import updater as _updater

    result = _updater.check()
    state = str(result.get("state") or "error")
    current = str(result.get("current_version") or "").strip()
    if state == "available":
        version = str(result.get("version") or "").strip()
        notes = str(result.get("notes") or "").strip()
        line = (f"Yes — VYUK {version} is available"
                + (f" (you have {current})" if current else "")
                + ".")
        if result.get("applies") is False:
            minimum = str(result.get("min_version") or "").strip()
            line += (f" It needs version {minimum} first, so "
                     "install that one before this one.")
        if notes:
            line += f" {notes}"
        return line
    if state == "up_to_date":
        return (f"You're up to date"
                + (f" — VYUK {current} is the latest build."
                   if current else "."))
    if state == "not_offered":
        version = str(result.get("version") or "").strip()
        reason = str(result.get("message") or "").strip()
        line = f"VYUK {version} exists" if version else "A new version exists"
        line += " but it isn't offered to this install yet"
        if reason:
            line += f" ({reason})"
        return line + "."
    if state == "revoked":
        version = str(result.get("version") or "").strip()
        reason = str(result.get("message") or "").strip()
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
    message = str(result.get("message") or "").strip()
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
