"""Durable update records — split for updates Phase 4 (U-07/U-08).

Three small JSON files in data/, all owned here so the modules
that write them never import each other (updater_apply,
updater_rollback and updater_first_boot all need at least one
of them; a leaf module keeps that acyclic):

* ``update_bad_versions.json`` — versions that were tried and
  failed their first-boot health gate. Keyed by (version,
  zip sha256): the same version published again with different
  bytes is a different feed state and may be offered again; the
  same bytes are never re-offered. check() consults it,
  download_and_stage() and apply_staged() refuse it.
* ``update_startup_notice.json`` — one plain-words notice for
  the next window to show, written by apply-time rollbacks
  (first-boot gate, user rollback completing, interrupted
  apply, mid-swap failure) and consumed once by main.py after
  the window opens. A file, not a return value, because the
  apply runs before any window exists to show it in.
* ``update_last_rollback.json`` — WHY the last rollback
  happened (reason code + versions + time), so Settings and
  voice can say "rolled back because 6.4.0 wouldn't start"
  instead of "rolled back".

Nothing here raises across its public API: a record that
cannot be read is an empty record, and a record that cannot
be written is a log line, never a broken startup.
"""
from __future__ import annotations

import json
from pathlib import Path

from .. import store_base
from ..version import canonical_version
from .updater_paths import (_data_dir, _flatten_text, _log, _now_iso,
                            _parse_state_json, _quarantine_state_file,
                            _read_state_text)

_BAD_NAME = "update_bad_versions.json"
_NOTICE_NAME = "update_startup_notice.json"
_LAST_ROLLBACK_NAME = "update_last_rollback.json"

# Rollback reasons (Phase 4). The code is the durable fact; the
# sentence is the human wording, built by
# rollback_reason_sentence() so every surface says the same thing.
ROLLBACK_REASONS = ("revoked", "would_not_start", "user_requested",
                    "interrupted", "apply_failed")


def _read_json(name: str) -> dict | None:
    try:
        data = _parse_state_json(_read_state_text(_data_dir() / name))
    except Exception:  # noqa: BLE001 — absent/corrupt = no record
        return None
    return data if isinstance(data, dict) else None


def _write_json(name: str, record: dict) -> bool:
    try:
        path = _data_dir() / name
        path.parent.mkdir(parents=True, exist_ok=True)
        store_base.atomic_write(
            path, json.dumps(record, indent=2, sort_keys=True))
        return True
    except Exception as exc:  # noqa: BLE001 — record loss is logged
        _log(f"update record {name} could not be written: {exc}")
        return False


# ---------------------------------------------------------------------------
# Bad versions (first-boot gate, U-07)
# ---------------------------------------------------------------------------


def _bad_record_corrupt() -> bool:
    path = _data_dir() / _BAD_NAME
    if not path.exists():
        return False
    record = _read_json(_BAD_NAME)
    return not isinstance(record, dict) or \
        not isinstance(record.get("versions"), list)


def bad_versions() -> list[dict]:
    """Every version marked bad, newest first. Never raises."""
    record = _read_json(_BAD_NAME)
    entries = record.get("versions") if record else None
    if not isinstance(entries, list):
        return []
    return [e for e in entries[:200] if isinstance(e, dict)]


def is_version_bad(version: str | None,
                   sha256: str | None = None) -> bool:
    """True when (version, sha256) was marked bad. With no sha256
    given, any bad entry for that version matches — the apply
    path uses this form when all it has is a version, and it is
    the conservative answer (a fixed rebuild under the same
    version number is refused at apply time; the feed path,
    which always has the sha, is the precise one). Never raises."""
    if not isinstance(version, str) or not version:
        return False
    if _bad_record_corrupt():
        return True
    want_sha = sha256.strip().lower() \
        if isinstance(sha256, str) else None
    want_sha = want_sha or None
    want_version = canonical_version(version) or version
    for entry in bad_versions():
        if (canonical_version(entry.get("version"))
                or str(entry.get("version") or "")) != want_version:
            continue
        if want_sha is None:
            return True
        raw_sha = entry.get("sha256")
        entry_sha = raw_sha.strip().lower() \
            if isinstance(raw_sha, str) else ""
        if not entry_sha or entry_sha == want_sha:
            return True
    return False


def mark_version_bad(version: str, sha256: str | None = None, *,
                     reason_code: str = "would_not_start",
                     from_version: str | None = None) -> dict | None:
    """Record that `version` (zip `sha256`) failed its first boot.
    Replaces any older entry for the same (version, sha256) pair.
    Returns the stored entry, or None when it could not be
    written. Never raises."""
    if not isinstance(version, str) or \
            canonical_version(version) is None:
        return None
    if sha256 is not None and not isinstance(sha256, str):
        return None
    clean_sha = sha256.strip().lower() if isinstance(sha256, str) else ""
    if len(clean_sha) != 64 or any(
            c not in "0123456789abcdef" for c in clean_sha):
        clean_sha = ""
    from_version = canonical_version(from_version) \
        if isinstance(from_version, str) else None
    if _bad_record_corrupt() and not _quarantine_state_file(
            _data_dir() / _BAD_NAME):
        return None
    entries = [e for e in bad_versions()
               if not ((canonical_version(e.get("version"))
                        or str(e.get("version") or ""))
                       == (canonical_version(version) or str(version))
                       and str(e.get("sha256") or "").strip().lower()
                       == clean_sha)]
    entry = {"version": canonical_version(version) or str(version),
             "sha256": clean_sha or None,
             "reason_code": reason_code
             if reason_code in ROLLBACK_REASONS else "would_not_start",
             "from_version": from_version,
             "marked_at": _now_iso()}
    entries.insert(0, entry)
    if _write_json(_BAD_NAME, {"versions": entries[:200]}):
        _log(f"update {version} marked bad "
             f"({entry['reason_code']}) — it will not be offered "
             f"again from the same feed state")
        return entry
    return None


def clear_bad_version(version: str,
                      sha256: str | None = None) -> bool:
    """Forget a bad mark (owner recovery only — no UI or voice
    path calls this; a fixed rebuild normally ships as a new
    version). With no sha256, clears every entry for the
    version. Never raises."""
    if not isinstance(version, str) or not version:
        return False
    if _bad_record_corrupt():
        return _quarantine_state_file(_data_dir() / _BAD_NAME)
    want_sha = sha256.strip().lower() \
        if isinstance(sha256, str) else None
    want_sha = want_sha or None
    kept = []
    removed = False
    want_version = canonical_version(version) or version
    for entry in bad_versions():
        if (canonical_version(entry.get("version"))
                or str(entry.get("version") or "")) != want_version:
            kept.append(entry)
            continue
        if want_sha is not None and \
                str(entry.get("sha256") or "").strip().lower() \
                != want_sha:
            kept.append(entry)
            continue
        removed = True
    if removed:
        return _write_json(_BAD_NAME, {"versions": kept})
    return False


# ---------------------------------------------------------------------------
# Startup notice (one-shot, for the window to show)
# ---------------------------------------------------------------------------


def write_startup_notice(text: str) -> bool:
    """Stage one plain-words notice for main.py to show after
    the window opens. Overwrites any unread notice — only the
    latest apply outcome matters at startup. Never raises."""
    cleaned = _flatten_text(text, 2000).strip()
    if not cleaned:
        return False
    return _write_json(_NOTICE_NAME,
                       {"text": cleaned, "at": _now_iso()})


def read_startup_notice() -> str | None:
    """The staged notice without consuming it, or None."""
    record = _read_json(_NOTICE_NAME)
    if not record:
        return None
    text = _flatten_text(record.get("text"), 2000).strip()
    return text or None


def read_and_clear_startup_notice() -> str | None:
    """Read the staged notice and delete it, so it is shown
    exactly once. Returns the text, or None when there is none.
    Never raises."""
    text = read_startup_notice()
    if text is None:
        return None
    try:
        (_data_dir() / _NOTICE_NAME).unlink(missing_ok=True)
    except Exception:  # noqa: BLE001 — a stale notice re-shows
        pass
    return text


# ---------------------------------------------------------------------------
# Rollback reasons (Phase 4)
# ---------------------------------------------------------------------------


def rollback_reason_sentence(reason_code: str, *,
                             from_version: str | None = None,
                             to_version: str | None = None) -> str:
    """The plain-words sentence for a rollback reason. Every
    surface (Settings label, startup notice, voice) builds its
    line from this one function, so the reason never drifts
    between surfaces. `from_version` is the build that was
    left; `to_version` is the build now running."""
    code = reason_code if reason_code in ROLLBACK_REASONS \
        else "user_requested"
    bad = _flatten_text(from_version, 64).strip() or "that version"
    good = _flatten_text(to_version, 64).strip() \
        or "the previous build"
    if code == "revoked":
        return (f"VYUK {bad} was pulled back, so you're back on "
                f"{good}.")
    if code == "would_not_start":
        return (f"VYUK {bad} wouldn't start, so you're back on "
                f"{good}.")
    if code == "interrupted":
        return (f"The update to VYUK {bad} was interrupted "
                f"partway, so you're back on {good}.")
    if code == "apply_failed":
        return (f"VYUK {bad} couldn't be installed, so you're "
                f"back on {good}.")
    return (f"You asked to leave VYUK {bad} and go back to "
            f"{good}.")


def record_rollback(reason_code: str, *, from_version: str | None,
                    to_version: str | None) -> dict | None:
    """Persist WHY a rollback happened. Returns the stored
    record, or None when it could not be written. Never raises."""
    record = {"reason_code": reason_code
              if reason_code in ROLLBACK_REASONS else "user_requested",
              "from_version": canonical_version(from_version)
              if isinstance(from_version, str) else None,
              "to_version": canonical_version(to_version)
              if isinstance(to_version, str) else None,
              "at": _now_iso()}
    record["sentence"] = rollback_reason_sentence(
        record["reason_code"],
        from_version=record["from_version"],
        to_version=record["to_version"])
    if _write_json(_LAST_ROLLBACK_NAME, record):
        _log(f"rolled back {from_version} -> {to_version} "
             f"({record['reason_code']})")
        return record
    return None


def last_rollback() -> dict | None:
    """The last recorded rollback (reason + versions), or None
    when no rollback has ever been recorded. Never raises."""
    record = _read_json(_LAST_ROLLBACK_NAME)
    if not record or record.get("reason_code") \
            not in ROLLBACK_REASONS:
        return None
    from_version = record.get("from_version")
    to_version = record.get("to_version")
    if from_version is not None:
        from_version = canonical_version(from_version) \
            if isinstance(from_version, str) else None
        if from_version is None:
            return None
    if to_version is not None:
        to_version = canonical_version(to_version) \
            if isinstance(to_version, str) else None
        if to_version is None:
            return None
    at = record.get("at")
    return {"reason_code": record["reason_code"],
            "from_version": from_version,
            "to_version": to_version,
            "at": _flatten_text(at, 64).strip() or None,
            "sentence": rollback_reason_sentence(
                record["reason_code"], from_version=from_version,
                to_version=to_version)}
