"""Power/network policy gate — split from updater.py (B24)."""
from __future__ import annotations

import hashlib
import json
import secrets
from pathlib import Path

from .. import power_policy  # Phase 3 H1: target stays flat in core/
from .. import store_base
from ..version import canonical_version
from .updater_paths import _data_dir, _flatten_text, _parse_state_json, _quarantine_state_file, _read_state_text


# ---------------------------------------------------------------------------
# Phase 19 item 9 — staged rollout (cohorts in the signed feed)
#
# The updater was a single-shot updater: a newer version was offered
# to everyone at once. The feed contract now carries three fields,
# all inside the signed bytes (so a tampered cohort assignment fails
# verification exactly like a tampered URL):
#   rollout_pct (0-100), cohorts (named groups, e.g. internal /
#   early / general), revoked (bool) / revoked_versions (list).
# Eligibility is deterministic per install: a stable install-id hash
# modulo 100 < rollout_pct, OR membership in a named cohort the user
# opted into. A user can opt INTO "early" but can never opt into a
# version that is revoked. The install id is a random value created
# once and stored in the data dir — it is never derived from the
# user's identity, and it must not identify the user.
#
# The "internal" cohort (U-17, updates Phase 2) is the one exception
# to opt-in: it is NEVER granted by the feed and NEVER opt-in-able.
# It is a local fact only — a marker file in data/ (see
# is_internal_install / set_internal_install), created by the
# owner-only repo script scripts/mark_internal_install.py on the
# owner's own machine. The feed can name "internal" in its cohorts
# list, but that names the group; it cannot place any install in it.
# A revoked version still beats internal, exactly like every cohort.
# ---------------------------------------------------------------------------

_INSTALL_ID_NAME = "update_install_id"
_COHORTS_NAME = "update_cohorts.json"
_INTERNAL_NAME = "update_internal.json"
COHORTS = ("internal", "early", "general")


def install_id(data_dir: Path | None = None) -> str:
    """The stable per-install id (random hex, created once, stored in
    the data dir). Never raises: a failure to read/store returns a
    fresh ephemeral id (that install is then in no cohort — it gets
    the rollout_pct path only for that check)."""
    root = Path(data_dir) if data_dir is not None else _data_dir()
    path = root / _INSTALL_ID_NAME
    corrupt = False
    try:
        existing = _read_state_text(path, 4096).strip().lower()
        if existing and len(existing) <= 128 and all(
                c in "0123456789abcdef" for c in existing):
            return existing
        corrupt = True
    except FileNotFoundError:
        pass
    except Exception:
        corrupt = path.exists()
    fresh = secrets.token_hex(16)
    try:
        root.mkdir(parents=True, exist_ok=True)
        if corrupt and not _quarantine_state_file(path):
            return ""
        store_base.atomic_write(path, fresh)
    except Exception:
        return ""
    return fresh


def opted_in_cohorts(data_dir: Path | None = None) -> list[str]:
    """Cohorts this install opted into (Settings / voice "join the
    early updates"). Never raises; an unreadable file means none.

    "internal" is never returned here, even if somebody hand-edits
    update_cohorts.json to list it: the only path into the internal
    cohort is the local marker (is_internal_install), never the
    opt-in file, never the feed. A hand-edited opt-in file is the
    same trust boundary as the marker itself (local write access
    to data/), but the two paths are kept separate on purpose so a
    mistake in one cannot silently grant the other."""
    root = Path(data_dir) if data_dir is not None else _data_dir()
    try:
        data = _parse_state_json(_read_state_text(root / _COHORTS_NAME))
        if isinstance(data, dict) and isinstance(data.get("cohorts"),
                                                 list):
            found = []
            for entry in data["cohorts"]:
                if not isinstance(entry, str):
                    continue
                cohort = entry.strip().lower()
                if cohort == "early" and cohort not in found:
                    found.append(cohort)
            return found
    except Exception:  # noqa: BLE001 — no opt-ins recorded
        pass
    return []


def is_internal_install(data_dir: Path | None = None) -> bool:
    """Is this the owner's internal install? True only when the
    local marker data/update_internal.json exists and says
    {"internal": true}. Never raises; anything unreadable,
    malformed, or saying otherwise means NOT internal (fail
    closed — a broken marker grants nothing).

    The marker holds no identity: no install id, no account, no
    machine fingerprint — just the boolean plus a marked_at
    timestamp for audit. It lives in data/, which the updater's
    apply step never touches (updater_apply skips data/ on
    backup/restore), so it survives updates. The feed cannot set
    it: rollout_eligible() never reads the manifest for this, and
    check() passes only this local read."""
    root = Path(data_dir) if data_dir is not None else _data_dir()
    try:
        data = _parse_state_json(_read_state_text(root / _INTERNAL_NAME))
    except Exception:  # noqa: BLE001 — no marker: not internal
        return False
    return isinstance(data, dict) and data.get("internal") is True


def set_internal_install(on: bool,
                         data_dir: Path | None = None) -> dict:
    """Create (or remove) the internal-install marker. This is the
    ONLY writer of the marker, and its only caller is the
    owner-only repo script scripts/mark_internal_install.py — it
    must never be called from a voice tool, a Settings handler,
    or any code path the feed can reach. Returns
    {"ok": True, "internal": bool}. Never raises."""
    on = on is True
    root = Path(data_dir) if data_dir is not None else _data_dir()
    path = root / _INTERNAL_NAME
    try:
        root.mkdir(parents=True, exist_ok=True)
        if path.exists():
            try:
                parsed = _parse_state_json(_read_state_text(path))
                usable = isinstance(parsed, dict)
            except Exception:
                usable = False
            if not usable and not _quarantine_state_file(path):
                return {"ok": False,
                        "reason": "the existing marker looks damaged "
                                  "and could not be set aside"}
        if on:
            from datetime import datetime, timezone
            store_base.atomic_write(path, json.dumps(
                {"internal": True,
                 "marked_at": datetime.now(timezone.utc).isoformat(
                     timespec="seconds")},
                sort_keys=True))
        else:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
    except Exception as exc:  # noqa: BLE001 — unwritable: say so
        return {"ok": False, "reason": f"could not save: {exc}"}
    return {"ok": True, "internal": bool(on)}


def set_cohort_opt_in(cohort: str, on: bool,
                      data_dir: Path | None = None) -> dict:
    """Opt into (or out of) a cohort. "internal" cannot be opted
    into — it is the owner's cohort, assigned in the feed, not a
    user choice. Returns {"cohorts": [...]}. Never raises."""
    on = on is True
    if isinstance(cohort, str):
        cohort = cohort.strip().lower()
    if not isinstance(cohort, str) or cohort not in COHORTS:
        return {"ok": False,
                "reason": _flatten_text(
                    f"unknown cohort: {cohort!r}", 200)}
    if cohort == "general" and on:
        return {"ok": False,
                "reason": "the general rollout is not an opt-in "
                          "cohort - opt into 'early' instead"}
    if cohort == "internal" and on:
        return {"ok": False,
                "reason": "the internal cohort is the owner's only — "
                          "opt into 'early' instead"}
    root = Path(data_dir) if data_dir is not None else _data_dir()
    cohorts_path = root / _COHORTS_NAME
    if cohorts_path.exists():
        try:
            parsed = _parse_state_json(_read_state_text(cohorts_path))
            usable = isinstance(parsed, dict) and isinstance(
                parsed.get("cohorts"), list)
        except Exception:
            usable = False
        if not usable and not _quarantine_state_file(cohorts_path):
            return {"ok": False,
                    "reason": "the existing opt-in file looks damaged "
                              "and could not be set aside"}
    current = set(opted_in_cohorts(root))
    if on:
        current.add(cohort)
    else:
        current.discard(cohort)
    try:
        root.mkdir(parents=True, exist_ok=True)
        store_base.atomic_write(
            root / _COHORTS_NAME,
            json.dumps({"cohorts": sorted(current)}, sort_keys=True))
    except Exception as exc:  # noqa: BLE001 — unwritable: say so
        return {"ok": False, "reason": f"could not save: {exc}"}
    return {"ok": True, "cohorts": sorted(current)}


def rollout_eligible(manifest: dict, install_id_value: str,
                     opted_in: list[str] | None = None,
                     is_internal: bool = False) -> dict:
    """Pure eligibility decision for one feed manifest.

    Returns {"eligible": bool, "revoked": bool, "reason": str,
    "cohort": str | None, "rollout_pct": int}. A malformed rollout
    field (a rollout_pct outside 0-100, a non-list cohorts) makes
    the manifest an error, not a guess — the caller reports it as a
    broken feed.

    `is_internal` is a LOCAL fact (is_internal_install(), read
    from data/ by the caller) — never anything from the manifest.
    When it is True and the feed names "internal" in its cohorts,
    this install is offered the version at rollout_pct 0, exactly
    like an opted-in cohort beats the percentage. The feed naming
    "internal" grants nothing to an install whose local marker
    says otherwise, and no manifest field can set is_internal:
    check() is the only caller that supplies it, from the local
    marker. Revocation is decided before any of this, so a pulled
    version is never offered — internal included.
    """
    if not isinstance(manifest, dict):
        return {"eligible": False, "revoked": False,
                "malformed": True,
                "reason": "update feed manifest is not an object",
                "cohort": None, "rollout_pct": 100}
    raw_version = manifest.get("version")
    version = _flatten_text(raw_version, 64).strip() \
        if isinstance(raw_version, str) else ""
    revoked_versions = manifest.get("revoked_versions")
    if revoked_versions is not None and (
            not isinstance(revoked_versions, list) or any(
                not isinstance(v, str)
                or canonical_version(v) is None
                for v in revoked_versions)):
        return {"eligible": False, "revoked": False, "malformed": True,
                "reason": _flatten_text(
                    "update feed has unusable revoked_versions "
                    f"({revoked_versions!r})", 300),
                "cohort": None, "rollout_pct": _rollout_pct(manifest)}
    revoked_flag = manifest.get("revoked")
    if revoked_flag is not None and not isinstance(revoked_flag, bool):
        return {"eligible": False, "revoked": False, "malformed": True,
                "reason": _flatten_text(
                    "update feed has an unusable revoked flag "
                    f"({revoked_flag!r})", 300),
                "cohort": None, "rollout_pct": _rollout_pct(manifest)}
    canonical = canonical_version(version)
    revoked_set = {canonical_version(v)
                   for v in (revoked_versions or [])}
    if revoked_flag is True or (
            canonical is not None and canonical in revoked_set):
        return {"eligible": False, "revoked": True,
                "reason": f"version {version} was pulled back",
                "cohort": None,
                "rollout_pct": _rollout_pct(manifest)}
    pct = manifest.get("rollout_pct", 100)
    if not isinstance(pct, int) or isinstance(pct, bool) or \
            not 0 <= pct <= 100:
        return {"eligible": False, "revoked": False, "malformed": True,
                "reason": _flatten_text(
                    "update feed has an unusable rollout_pct "
                    f"({pct!r})", 300),
                "cohort": None, "rollout_pct": 100}
    cohorts = manifest.get("cohorts")
    if cohorts is None:
        cohorts = []
    if not isinstance(cohorts, list) or any(
            not isinstance(c, str) for c in cohorts):
        return {"eligible": False, "revoked": False, "malformed": True,
                "reason": _flatten_text(
                    "update feed has unusable cohorts "
                    f"({cohorts!r})", 300),
                "cohort": None, "rollout_pct": pct}
    cohorts = [c.strip().lower() if c.strip().lower() in COHORTS
               else c for c in cohorts]
    opted = [c.strip().lower() for c in opted_in
             if isinstance(c, str)] \
        if isinstance(opted_in, (list, tuple)) else []
    if is_internal is True and "internal" in cohorts:
        return {"eligible": True, "revoked": False,
                "reason": f"you're on the internal build, so you "
                          f"got {version} first",
                "cohort": "internal", "rollout_pct": pct}
    for cohort in opted:
        if cohort == "early" and cohort in cohorts:
            return {"eligible": True, "revoked": False,
                    "reason": f"you're in the {cohort} group, so you "
                              f"got {version} first",
                    "cohort": cohort, "rollout_pct": pct}
    install_key = install_id_value.strip() \
        if isinstance(install_id_value, str) else ""
    if pct >= 100:
        return {"eligible": True, "revoked": False,
                "reason": f"version {version} is rolling out to "
                          f"{pct}% of installs",
                "cohort": None, "rollout_pct": pct}
    if not install_key:
        return {"eligible": False, "revoked": False,
                "reason": f"version {version} is rolling out to "
                          f"{pct}% of installs and this install "
                          f"has no stable rollout identity yet - "
                          f"check again later",
                "cohort": None, "rollout_pct": pct}
    bucket_key = install_key + "\0" + (canonical or version)
    bucket = int(hashlib.sha256(
        bucket_key.encode()).hexdigest(), 16) % 100
    if bucket < pct:
        return {"eligible": True, "revoked": False,
                "reason": f"version {version} is rolling out to "
                          f"{pct}% of installs",
                "cohort": None, "rollout_pct": pct}
    return {"eligible": False, "revoked": False,
            "reason": f"version {version} is rolling out to {pct}% of "
                      f"installs and this install is not in that group "
                      f"yet — check again later",
            "cohort": None, "rollout_pct": pct}


def _rollout_pct(manifest: dict) -> int:
    pct = manifest.get("rollout_pct", 100)
    if isinstance(pct, bool):
        return 100
    return pct if isinstance(pct, int) and 0 <= pct <= 100 else 100


# ---------------------------------------------------------------------------
# check()
# ---------------------------------------------------------------------------


def metered_state() -> str:
    """The connection's metered state: "metered" / "unmetered" /
    "unknown" — read from the SAME power_policy.current_policy()
    call _policy_refusal() uses, so the two can never disagree
    about what the sensor said. Never raises; an unreadable
    policy (or a policy with no metered reading) is "unknown" —
    never guessed from SSID or interface type.

    Updates Phase 3 (U-11), route (ii): no detector ships, so on
    real Windows today this is "unknown" (the WinRT binding the
    sensor needs is not a dependency — Phase 0 A3). The honest
    surface for that is the "metered_unknown" refusal in
    download_and_stage(), not a silent download."""
    try:
        policy = power_policy.current_policy()
    except Exception:  # noqa: BLE001 — unreadable policy: unknown
        return "unknown"
    if not isinstance(policy, dict):
        return "unknown"
    metered = policy.get("metered")
    if metered is True:
        return "metered"
    if metered is False:
        return "unmetered"
    return "unknown"


def _policy_refusal(kind: str) -> str | None:
    """Gate C (master audit P2-2): the power/network policy,
    ENFORCED at the download/update entry points — not flagged
    after the fact. kind "update" gates check() on
    updates_allowed(); kind "download" gates download_and_stage()
    on downloads_allowed(). Returns None when allowed, else the
    plain-words refusal reason. Never raises.

    Two deliberate non-inventions, recorded here because the
    audit brief forbids inventing policy:
    * The policy defines NO battery-based download/update
      refusal — battery only throttles watchers and local
      inference — so battery state never refuses here.
    * An unreadable policy fails OPEN (allowed): power_policy
      itself documents unknown metered state as
      downloads-allowed, because a host without the WinRT
      binding must not lose updates. Only a positively
      detected metered connection refuses. The call goes
      through the power_policy module attribute at call time,
      so suites can monkeypatch core.power_policy.
      current_policy to inject a metered state."""
    try:
        policy = power_policy.current_policy()
    except Exception:  # noqa: BLE001 — unreadable policy: open
        return None
    allowed = (power_policy.updates_allowed(policy) if kind == "update"
               else power_policy.downloads_allowed(policy))
    if allowed:
        return None
    detail = ""
    try:
        detail = str(policy.get("reason") or "")
    except Exception:  # noqa: BLE001 — reason is cosmetic
        detail = ""
    what = "updates" if kind == "update" else "downloads"
    if detail:
        return f"{what} paused by power/network policy ({detail})"
    return f"{what} paused by power/network policy"
