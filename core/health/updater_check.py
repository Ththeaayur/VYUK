"""check() — split from updater.py (B24)."""
from __future__ import annotations

import json
import urllib.request
from ..version import VERSION, canonical_version, parse_version, version_newer
from .updater_paths import _CHECK_TIMEOUT_S, _DOWNLOAD_PAGE_URL, _flatten_text, _frozen_windows, _log, _manual_install_message  # INTENTIONAL: shared helper/constant
from .updater_policy import _policy_refusal  # INTENTIONAL: shared helper
from .updater_transport import _configured_feed_url, _opener_for, _transport_error  # INTENTIONAL: shared helpers
from .updater_verify import _verify_feed_signature  # INTENTIONAL: shared helper


def check(feed_url: str | None = None) -> dict:
    """Asks the feed whether a newer VYUK exists. Never raises.

    States: "no_feed" (no URL configured), "untrusted" (the
    manifest's detached Ed25519 signature is missing or does not
    verify against the pinned key — no field of the manifest is
    trusted, parsed or returned), "up_to_date", "available"
    (version/url/sha256/notes of the newer build), "not_offered"
    (a newer build exists but this install is not in its rollout
    group yet — Phase 19 item 9), "revoked" (the feed pulled the
    version back — a staged copy is discarded, an applied copy is
    offered the rollback), "error"
    (transport refusal, network failure, malformed feed —
    `message` says which).
    """
    if feed_url is not None and not isinstance(feed_url, str):
        return {"state": "error",
                "message": "update feed URL is not text",
                "current_version": VERSION}
    url = (feed_url if feed_url is not None
           else _configured_feed_url()).strip()
    if not url:
        return {"state": "no_feed", "current_version": VERSION}
    # Gate C (P2-2): the policy gate sits BEFORE any network
    # use — a paused update never even reads the feed.
    policy_refusal = _policy_refusal("update")
    if policy_refusal is not None:
        return {"state": "error", "message": policy_refusal,
                "current_version": VERSION}
    refusal = _transport_error(url)
    if refusal is not None:
        return {"state": "error", "message": refusal,
                "current_version": VERSION}
    try:
        request = urllib.request.Request(
            url, headers={"User-Agent": f"VYUK-Updater/{VERSION}"})
        with _opener_for(url).open(request,
                                   timeout=_CHECK_TIMEOUT_S) as resp:
            raw = resp.read(256 * 1024 + 1)
    except Exception as exc:  # noqa: BLE001 — report, never raise
        return {"state": "error",
                "message": _flatten_text(
                    f"couldn't read the update feed: {exc}", 300),
                "current_version": VERSION}
    if len(raw) > 256 * 1024:
        return {"state": "error",
                "message": "update feed is larger than 256 KB — "
                           "refusing to read it as a manifest",
                "current_version": VERSION}
    # Phase 18 §1 (D-LED-1): the feed check left the machine —
    # one ledger entry (an update-check, host only, never the
    # feed URL's path/query).
    try:
        from .. import record_family as _rf

        _rf.record_egress(
            "update-feed", "update-check",
            purpose="to check for a new version",
            bytes_band="1–100KB")
    except Exception:  # noqa: BLE001 — ledger never breaks update
        pass
    # Authenticate BEFORE parsing: nothing in the manifest — not
    # even its version field — is looked at until the pinned key
    # has vouched for the exact bytes.
    untrusted = _verify_feed_signature(url, raw)
    if untrusted is not None:
        _log("update feed failed signature verification")
        return {"state": "untrusted", "message": untrusted,
                "current_version": VERSION}
    try:
        def _no_duplicates(pairs):
            seen = set()
            out = {}
            for key, value in pairs:
                if key in seen:
                    raise ValueError(
                        f"duplicate key {key!r} in update feed")
                seen.add(key)
                out[key] = value
            return out

        manifest = json.loads(raw.decode("utf-8"),
                              object_pairs_hook=_no_duplicates)
    except Exception as exc:  # noqa: BLE001 — report, never raise
        return {"state": "error",
                "message": _flatten_text(
                    f"couldn't read the update feed: {exc}", 300),
                "current_version": VERSION}
    if not isinstance(manifest, dict):
        return {"state": "error",
                "message": "update feed is not a JSON object",
                "current_version": VERSION}
    remote = canonical_version(manifest.get("version"))
    if remote is None:
        return {"state": "error",
                "message": _flatten_text(
                    "update feed has no usable version "
                    f"({manifest.get('version')!r})", 300),
                "current_version": VERSION}
    manifest["version"] = remote
    # Phase 19 item 9 — staged rollout + pull-back. The rollout
    # fields live inside the signed bytes, so they were verified
    # above exactly like the URL. Two cases:
    # (a) the feed names the RUNNING version and it was revoked —
    #     the client already applied it and is offered the existing
    #     rollback, with the reason (proof D);
    # (b) the feed names a NEWER version — eligibility decides
    #     whether this install is offered it yet (proof A/B).
    from .updater_policy import (install_id as _install_id,
                                 is_internal_install as _is_internal,
                                 opted_in_cohorts as _opted_in,
                                 rollout_eligible as _eligible)
    # U-17 (updates Phase 2): the internal cohort is a LOCAL fact
    # — the marker in data/, read here and nowhere else. No field
    # of the manifest can set it; the feed only names the group.
    _decision = _eligible(manifest, _install_id(), _opted_in(),
                          is_internal=_is_internal())
    if _decision.get("malformed"):
        return {"state": "error", "message": _decision["reason"],
                "current_version": VERSION}
    if _decision.get("revoked") and (
            version_newer(remote, VERSION)
            or canonical_version(VERSION) == remote):
        # Pull-back of the running build (rollback offer, proof D)
        # or of a newer build (never offered; a staged copy OF
        # THAT VERSION is discarded, proof C). A revoked version
        # OLDER than the running build is history: it must not
        # report "revoked" or discard an unrelated staged update.
        try:
            from .updater_pending import _read_marker
            from .updater_rollback import discard_staged_update
            marker = _read_marker()
            if marker is not None and canonical_version(
                    marker.get("version")) == remote:
                discard_staged_update()
        except Exception:  # noqa: BLE001 — discard never breaks check
            pass
        return {"state": "revoked",
                "message": _decision["reason"],
                "version": remote,
                "current_version": VERSION}
    if not version_newer(remote, VERSION):
        revoked_versions = manifest.get("revoked_versions") or []
        running = canonical_version(VERSION)
        if running is not None and running in {
                canonical_version(v) for v in revoked_versions}:
            return {"state": "revoked",
                    "message": f"version {running} was pulled back",
                    "version": running,
                    "current_version": VERSION}
        return {"state": "up_to_date", "version": VERSION,
                "remote_version": remote}
    # Updates Phase 4 (U-07): a version this install already
    # tried and failed to start is never re-offered from the
    # same feed state (same version + same zip sha256 — the
    # feed state that produced the bad build). A newer version,
    # or the same version published again with different bytes,
    # is offered normally. The state is "not_offered" — the
    # existing honest "not yet for this install" state, which
    # the GUI and voice already render with no Download button
    # — with "bad_version" marking it so the GUI can say why.
    _feed_sha = manifest.get("sha256")
    if isinstance(_feed_sha, str):
        from .updater_records import is_version_bad as _is_bad
        if _is_bad(remote, _feed_sha.strip().lower()):
            return {"state": "not_offered",
                    "message": f"VYUK {remote} was tried on this "
                               f"install and wouldn't start, so it "
                               f"isn't offered again. A newer "
                               f"version will be offered when one "
                               f"is published.",
                    "version": remote, "bad_version": True,
                    "current_version": VERSION}
    if not _decision["eligible"]:
        return {"state": "not_offered",
                "message": _decision["reason"],
                "version": remote,
                "rollout_pct": _decision["rollout_pct"],
                "cohort": _decision["cohort"],
                "current_version": VERSION}
    # A newer build exists: the manifest must be complete enough to
    # stage safely, or it counts as a broken feed, not an update.
    zip_url = manifest.get("url")
    sha = manifest.get("sha256")
    if not isinstance(zip_url, str) or not zip_url.strip():
        return {"state": "error",
                "message": "update feed names no download URL",
                "current_version": VERSION}
    zip_refusal = _transport_error(zip_url.strip())
    if zip_refusal is not None:
        return {"state": "error",
                "message": "update feed download URL is refused: "
                           + zip_refusal,
                "current_version": VERSION}
    if not isinstance(sha, str) or len(sha.strip()) != 64 or \
            any(c not in "0123456789abcdefABCDEF" for c in sha.strip()):
        return {"state": "error",
                "message": "update feed has no valid sha256 for the "
                           "new build — refusing to offer it",
                "current_version": VERSION}
    min_version = manifest.get("min_version")
    if min_version is not None and parse_version(min_version) is None:
        return {"state": "error",
                "message": _flatten_text(
                    "update feed has an unusable min_version "
                    f"({min_version!r})", 300),
                "current_version": VERSION}
    if min_version is not None and not version_newer(
            remote, min_version):
        return {"state": "error",
                "message": _flatten_text(
                    "update feed min_version "
                    f"({min_version!r}) is not older than the "
                    f"update itself ({remote}) - no install "
                    "could ever apply it", 300),
                "current_version": VERSION}
    min_version = canonical_version(min_version) \
        if min_version is not None else None
    applies = True
    if min_version is not None and version_newer(min_version, VERSION):
        # The running build is BELOW the minimum this update can be
        # applied from (a stepping-stone release is required first).
        applies = False
    manual_install = _frozen_windows()
    return {
        "state": "available",
        "version": remote,
        "url": zip_url.strip(),
        "sha256": sha.strip().lower(),
        "notes": _flatten_text(manifest.get("notes")),
        "min_version": min_version,
        "applies": applies,
        # Phase 19 item 9: why this install was offered the update.
        "rollout_pct": _decision["rollout_pct"],
        "cohort": _decision["cohort"],
        "rollout_reason": _decision["reason"],
        "current_version": VERSION,
        "manual_install": manual_install,
        "download_url": _DOWNLOAD_PAGE_URL if manual_install else None,
        "message": _manual_install_message(str(remote))
        if manual_install else "",
    }
