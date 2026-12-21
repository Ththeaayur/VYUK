"""Wave 10 (v5.65) Leaf 2 — PF-4 data portability (STAGED, unwired).

Export a complete, importable ZIP bundle of settings + memory +
milestones, and import it on a fresh install. No live file is
edited by this module and no runtime path calls it; the coordinator
wires it into a UI action.

Real formats (read from the tree, not invented):
- Settings: the QSettings-backed snapshot shape of
  ``core/settings_schema.py`` (``SettingsStore.snapshot()``:
  model field name -> value). This module never touches QSettings
  itself — the caller passes a plain ``dict`` snapshot in and
  applies the restored dict back out (see ``apply_settings``) —
  so export/import work with system python, with no Qt present.
- Memory: the Wave 6 file store (``core/memory_files.py``):
  Markdown + frontmatter files under ``data/memories/``, one per
  (category, key). Files are copied byte-for-byte; this module
  never parses frontmatter, so it cannot mangle a record.
- Milestones: ``data/milestones.jsonl`` (``core/milestones.py``):
  append-only JSON Lines, one object per event with an ``event``
  field. Only well-formed lines (a JSON object carrying ``event``)
  are exported; malformed lines are counted in the export report
  and in the bundle manifest, never silently dropped from the
  accounting.

Bundle layout (inside the ZIP):
  settings.json          the settings snapshot (JSON object)
  memories/<relpath>.md  every .md file under data/memories/
  milestones.jsonl       the exported milestone lines, verbatim
  manifest.json          format, counts, and SHA-256 per entry

Import verifies every manifest hash BEFORE applying anything: a
single hash failure applies nothing and is listed in the report.
Entries present in the ZIP but absent from the manifest are
reported as ``extra`` and are never applied. Sections absent from
the bundle are reported as ``missing``, never papered over.
Import returns a report dict; it never hides a failure.

Stdlib only. Product VERSION is untouched (still 5.64.1); this
module carries no product-version constant of its own.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
from datetime import datetime, timezone

BUNDLE_FORMAT = "vyuk-portability-1"
SETTINGS_NAME = "settings.json"
MILESTONES_NAME = "milestones.jsonl"
MANIFEST_NAME = "manifest.json"
MEMORIES_PREFIX = "memories/"


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_relpath(base: str, path: str) -> str:
    """Relative path of ``path`` under ``base``, or '' if it escapes."""
    base_abs = os.path.abspath(base)
    path_abs = os.path.abspath(path)
    rel = os.path.relpath(path_abs, base_abs)
    if rel == "." or rel.startswith(".." + os.sep) or rel == "..":
        return ""
    if os.path.isabs(rel):
        return ""
    return rel


def _collect_memories(data_dir: str):
    from .backup import _collect_memories as _collect

    return _collect(data_dir)


def _collect_milestones(data_dir: str):
    from .backup import _collect_milestones as _collect

    return _collect(data_dir)


def _bad_text_char(ch: str) -> bool:
    code = ord(ch)
    return (
        (code < 32 and ch not in "\n\t")
        or 127 <= code <= 159
        or 0x202A <= code <= 0x202E
        or 0x2060 <= code <= 0x206F
        or 0xD800 <= code <= 0xDFFF
        or 0xE0000 <= code <= 0xE0FFF
        or code in (0x200B, 0xFEFF, 0x180E))


def _consent_setting_keys(settings) -> list[str]:
    try:
        from .settings_portability import (
            _CONSENT_KEYS, _CONSENT_PREFIXES, _STATE_KEYS)
    except Exception:
        _CONSENT_KEYS = frozenset()
        _CONSENT_PREFIXES = ()
        _STATE_KEYS = frozenset()
    extra = {"PRIVATE_MODE", "FEEDBACK_REPORTING_ENABLED",
             "telemetry_enabled"}
    held_names = {name.casefold() for name in
                  _CONSENT_KEYS | _STATE_KEYS | extra}
    prefixes = tuple(
        prefix.casefold() for prefix in _CONSENT_PREFIXES) + (
        "suggestions/auto_act", "coach_marks/", "firstrun/")
    held = []
    for key in settings:
        text = str(key)
        folded = text.strip().replace("\\", "/").casefold()
        if folded in ("watchers/enabled", "memory/view"):
            continue
        if folded in held_names or folded.startswith(prefixes):
            held.append(text)
    return sorted(held)


def _secret_keys_union(settings) -> list[str]:
    from .backup import _secret_setting_keys

    found = set(_secret_setting_keys(settings))
    try:
        from .settings_portability import secret_shaped_key
    except Exception:
        return sorted(found)
    seen: set[int] = set()
    stack = [(settings, "")]
    while stack:
        value, prefix = stack.pop()
        if isinstance(value, dict):
            if id(value) in seen:
                continue
            seen.add(id(value))
            for key, item in value.items():
                path = "%s.%s" % (prefix, key) if prefix \
                    else str(key)
                if secret_shaped_key(key):
                    found.add(path)
                stack.append((item, path))
        elif isinstance(value, (list, tuple)):
            if id(value) in seen:
                continue
            seen.add(id(value))
            for index, item in enumerate(value):
                stack.append((item, "%s[%d]" % (prefix, index)))
    return sorted(found)


def _settings_value_problems(settings) -> list[str]:
    problems = []
    stack = [(settings, "", 0)]
    while stack:
        value, path, depth = stack.pop()
        if depth > 10:
            problems.append(path or "settings")
            continue
        if isinstance(value, dict):
            folded_seen = set()
            for key, item in value.items():
                item_path = "%s.%s" % (path, key) if path else str(key)
                if not isinstance(key, str):
                    problems.append(item_path)
                    continue
                if not key.strip() or len(key) > 500 or any(
                        _bad_text_char(ch) or ch in "\n\t"
                        for ch in key):
                    problems.append(item_path)
                    continue
                if key.casefold() in folded_seen:
                    problems.append(item_path)
                    continue
                folded_seen.add(key.casefold())
                stack.append((item, item_path, depth + 1))
        elif isinstance(value, (list, tuple)):
            if len(value) > 1000:
                problems.append(path or "settings")
                continue
            for index, item in enumerate(value):
                stack.append(
                    (item, "%s[%d]" % (path, index), depth + 1))
        elif isinstance(value, str):
            if len(value) > 262144 or any(
                    _bad_text_char(ch) for ch in value):
                problems.append(path or "settings")
        elif isinstance(value, bool) or value is None \
                or isinstance(value, int):
            continue
        elif isinstance(value, float):
            if value != value or value in (float("inf"),
                                           float("-inf")):
                problems.append(path or "settings")
        else:
            problems.append(path or "settings")
    return sorted(set(problems))


def _loads_object(blob: bytes):
    duplicates: list[str] = []

    def _pairs(pairs):
        obj = {}
        for name, value in pairs:
            if name in obj:
                duplicates.append(str(name))
            obj[name] = value
        return obj

    value = json.loads(blob.decode("utf-8"), object_pairs_hook=_pairs)
    return value, duplicates


def export_bundle(data_dir: str, settings: dict, out_path: str,
                  passphrase: str | None = None) -> dict:
    """Write a portability bundle and return an export report.

    ``data_dir`` is the install's data/ directory (memories and
    milestones are read from it; it is never written). ``settings``
    is a JSON-serialisable snapshot dict (e.g. SettingsStore
    snapshot). Raises ValueError when settings are not JSON
    serialisable, rather than exporting a lossy bundle.

    Loophole batch 3 (#10): ``passphrase`` is REQUIRED — without
    it the export refuses (ValueError, plain words) and nothing
    is written. With it, the bundle is encrypted with the same
    ``VYUKBK1`` envelope as a scheduled backup (see
    core/backup.py); the report carries ``encrypted: True``.
    """
    from .backup import _NO_PASSPHRASE_MSG
    from .backup import _valid_passphrase
    from .backup import encrypt_backup_blob

    if not _valid_passphrase(passphrase):
        raise ValueError(_NO_PASSPHRASE_MSG)
    if not isinstance(settings, dict) or not all(
            isinstance(k, str) for k in settings):
        raise ValueError(
            "settings must be an object with text keys - "
            "nothing was written")
    if not isinstance(data_dir, str) or not data_dir.strip() \
            or not isinstance(out_path, str) \
            or not out_path.strip():
        raise ValueError(
            "the data folder and bundle destination must be "
            "named - nothing was written")
    _data_abs = os.path.realpath(str(data_dir))
    _out_parent = os.path.realpath(
        os.path.dirname(os.path.abspath(str(out_path))))
    _out_abs = os.path.join(
        _out_parent, os.path.basename(str(out_path)))
    _backups_abs = os.path.join(_data_abs, "backups")
    if (_out_abs == _data_abs
            or _out_abs.startswith(_data_abs + os.sep)) and not (
            _out_abs.startswith(_backups_abs + os.sep)):
        raise ValueError(
            "Export refused: the bundle cannot overwrite your "
            "live data folder - choose a destination outside "
            "it, or in its backups folder.")
    if os.path.isdir(out_path):
        raise ValueError(
            "Export refused: %s is a folder - name a bundle "
            "file to write instead." % out_path)
    _secret_keys = _secret_keys_union(settings)
    if _secret_keys:
        raise ValueError(
            "settings carry secret-shaped keys (%s) - a bundle "
            "never holds keys or tokens, so nothing was written"
            % ", ".join(_secret_keys))
    _consent_keys = _consent_setting_keys(settings)
    if _consent_keys:
        raise ValueError(
            "settings carry choices that must be made on the "
            "other PC (%s) - consent does not travel in a "
            "bundle, so nothing was written"
            % ", ".join(_consent_keys))
    _value_problems = _settings_value_problems(settings)
    if _value_problems:
        raise ValueError(
            "settings carry values in the wrong shape (%s) - "
            "nothing was written"
            % ", ".join(_value_problems[:5]))
    try:
        settings_blob = json.dumps(
            settings, indent=2, sort_keys=True,
            allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValueError(f"settings are not JSON-serialisable: {exc}") from exc
    memories, memories_unreadable, memories_skipped = (
        _collect_memories(data_dir))
    milestones_blob, milestones_skipped, milestones_error = (
        _collect_milestones(data_dir))
    for name in sorted(memories):
        if any(_bad_text_char(ch) for ch in name):
            del memories[name]
            memories_unreadable.append(
                "%s (name carries hidden characters)"
                % name[len(MEMORIES_PREFIX):])

    entries: dict[str, bytes] = {SETTINGS_NAME: settings_blob}
    entries.update(memories)
    entries[MILESTONES_NAME] = milestones_blob
    manifest = {
        "format": BUNDLE_FORMAT,
        "exported_at": _utcnow(),
        "settings_keys": sorted(settings.keys()),
        "memory_files": sorted(memories.keys()),
        "milestone_lines": len(milestones_blob.decode("utf-8").splitlines()) if milestones_blob else 0,
        "milestones_skipped_malformed": milestones_skipped,
        "incomplete": list(memories_unreadable) + (
            [milestones_error] if milestones_error else []),
        "hashes": {name: _sha256(blob) for name, blob in entries.items()},
    }
    manifest_blob = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")

    parent = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(parent, exist_ok=True)
    replaced_existing = os.path.isfile(out_path)
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(entries):
            zf.writestr(name, entries[name])
        zf.writestr(MANIFEST_NAME, manifest_blob)
    fd, tmp = tempfile.mkstemp(
        dir=parent, prefix=".vyuk-portability-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(encrypt_backup_blob(
                inner.getvalue(), passphrase))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, out_path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return {
        "bundle": out_path,
        "format": BUNDLE_FORMAT,
        "encrypted": True,
        "settings_keys": len(settings),
        "memory_files": len(memories),
        "memories_unreadable": memories_unreadable,
        "memories_skipped": memories_skipped,
        "milestone_lines": manifest["milestone_lines"],
        "milestones_skipped_malformed": milestones_skipped,
        "milestones_error": milestones_error,
        "total_entries": len(entries),
        "replaced_existing": replaced_existing,
    }


def verify_bundle(bundle_path: str, passphrase: str | None = None
                  ) -> dict:
    """Check a bundle's manifest hashes without applying anything.

    Returns {"ok": bool, "manifest": dict|None, "failed": [...],
    "extra": [...], "missing": [...]}. ``failed`` lists entries
    whose bytes do not match the manifest; ``extra`` lists ZIP
    entries absent from the manifest; ``missing`` lists manifest
    entries absent from the ZIP.

    Loophole batch 3 (#10): the bundle is decrypted first with
    ``passphrase`` — without one, or for a legacy plain ZIP, or
    when the integrity check fails, verification fails.
    """
    from .backup import (
        _MAX_BUNDLE_ENTRIES, _MAX_BUNDLE_UNCOMPRESSED_BYTES,
        _parse_utc, _read_bundle_zip,
        _unsafe_entry_name)

    result: dict = {"ok": False, "manifest": None, "failed": [],
                    "extra": [], "missing": []}
    inner, error = _read_bundle_zip(bundle_path, passphrase)
    if error is not None:
        result["failed"] = [error]
        return result
    try:
        zf = zipfile.ZipFile(io.BytesIO(inner))
    except (zipfile.BadZipFile, OSError) as exc:
        result["failed"] = [f"bundle-unreadable: {exc}"]
        return result
    with zf:
        name_list = zf.namelist()
        if len(name_list) > _MAX_BUNDLE_ENTRIES:
            result["failed"] = [
                "bundle-too-many-entries: %d entries exceeds "
                "the %d entry restore limit"
                % (len(name_list), _MAX_BUNDLE_ENTRIES)]
            return result
        if len(name_list) != len(set(name_list)):
            result["failed"] = ["bundle has duplicate entries"]
            return result
        if len({n.casefold() for n in name_list}) != len(name_list):
            result["failed"] = [
                "bundle has entries that differ only by letter "
                "case, which would overwrite each other on "
                "Windows"]
            return result
        if sum(info.file_size for info in zf.infolist()) > \
                _MAX_BUNDLE_UNCOMPRESSED_BYTES:
            result["failed"] = [
                "bundle-too-large: uncompressed size exceeds "
                "the restore limit"]
            return result
        try:
            manifest, manifest_duplicates = _loads_object(
                zf.read(MANIFEST_NAME))
        except (KeyError, ValueError, UnicodeDecodeError,
                RecursionError) as exc:
            result["failed"] = [f"manifest-unreadable: {exc}"]
            return result
        if manifest_duplicates:
            result["failed"] = [
                "manifest lists the same entry more than once (%s)"
                % ", ".join(sorted(set(manifest_duplicates))[:5])]
            return result
        if not isinstance(manifest, dict):
            result["failed"] = ["manifest-not-an-object"]
            return result
        result["manifest"] = manifest
        known_manifest_keys = {
            "format", "exported_at", "created_at", "backup_kind",
            "app_version", "settings_keys", "memory_files",
            "milestone_lines", "milestones_skipped_malformed",
            "incomplete", "hashes", "transcripts_stripped"}
        extra_manifest_keys = sorted(
            str(key) for key in manifest
            if key not in known_manifest_keys)
        if extra_manifest_keys:
            shown = [
                "".join(ch for ch in key
                        if not _bad_text_char(ch))[:80]
                for key in extra_manifest_keys[:5]]
            result["failed"].append(
                "manifest carries entries a VYUK bundle does "
                "not hold (%s)" % ", ".join(shown))
        if manifest.get("format") not in (
                BUNDLE_FORMAT, "vyuk-backup-v2"):
            result["failed"].append(
                "format-mismatch: %r is not a VYUK bundle format"
                % (manifest.get("format"),))
        for stamp_key in ("created_at", "exported_at"):
            stamp = manifest.get(stamp_key)
            parsed = _parse_utc(
                stamp if isinstance(stamp, str) else "")
            if stamp is not None and parsed is None:
                result["failed"].append(
                    "manifest-%s-unreadable: %r"
                    % (stamp_key, stamp))
            elif parsed is not None and (
                    parsed.timestamp()
                    > datetime.now(timezone.utc).timestamp()
                    + 86400):
                result["failed"].append(
                    "manifest-%s-in-the-future: %r"
                    % (stamp_key, stamp))
        for count_key in ("milestones_skipped_malformed",
                          "milestone_lines"):
            count = manifest.get(count_key)
            if count is not None and (
                    not isinstance(count, int)
                    or isinstance(count, bool) or count < 0):
                result["failed"].append(
                    "manifest-%s-not-a-count: %r"
                    % (count_key, count))
        incomplete = manifest.get("incomplete")
        if incomplete is not None and (
                not isinstance(incomplete, list)
                or not all(isinstance(item, str) and item
                           and len(item) <= 500
                           for item in incomplete)):
            result["failed"].append(
                "manifest-incomplete-not-a-list: %r"
                % (incomplete,))
        hashes = manifest.get("hashes") or {}
        if not isinstance(hashes, dict) or not all(
                isinstance(k, str) and isinstance(v, str)
                and re.fullmatch(r"[0-9a-f]{64}", v)
                for k, v in hashes.items()):
            result["failed"] = ["manifest-hashes-not-a-mapping"]
            return result
        if not hashes or SETTINGS_NAME not in hashes:
            result["failed"].append(
                "manifest-incomplete: the bundle lists no "
                "settings section, so it is not a complete "
                "VYUK bundle")
        names = set(name_list)
        for name in sorted(names | set(hashes)):
            if name != MANIFEST_NAME and _unsafe_entry_name(name):
                result["failed"].append(
                    "%s: entry name is not safe on Windows" % name)
        for name in sorted(hashes):
            if manifest.get("format") == BUNDLE_FORMAT and \
                    name not in (SETTINGS_NAME, MILESTONES_NAME) and \
                    not name.startswith(MEMORIES_PREFIX):
                result["failed"].append(
                    "%s: section this import does not restore, "
                    "so it would be silently dropped" % name)
        result["extra"] = sorted(n for n in names
                                 if n != MANIFEST_NAME and n not in hashes)
        result["missing"] = sorted(n for n in hashes if n not in names)
        blobs: dict[str, bytes] = {}
        for name, expected in hashes.items():
            if name not in names:
                continue
            try:
                blob = zf.read(name)
            except Exception as exc:
                result["failed"].append(f"{name}: unreadable ({exc})")
                continue
            if _sha256(blob) != expected:
                result["failed"].append(name)
                continue
            blobs[name] = blob
            if name == SETTINGS_NAME:
                try:
                    value, duplicates = _loads_object(blob)
                except (ValueError, UnicodeDecodeError,
                        RecursionError):
                    result["failed"].append(
                        f"{name}: not valid JSON")
                else:
                    if duplicates:
                        result["failed"].append(
                            "%s: lists the same setting more "
                            "than once (%s)"
                            % (name, ", ".join(
                                sorted(set(duplicates))[:5])))
                    if not isinstance(value, dict):
                        result["failed"].append(
                            f"{name}: not a JSON object")
                    else:
                        claimed = manifest.get("settings_keys")
                        if claimed is not None and claimed != sorted(
                                value.keys()):
                            result["failed"].append(
                                "manifest-settings_keys-mismatch: "
                                "the manifest does not list the "
                                "settings the bundle holds")
                        secret_keys = _secret_keys_union(value)
                        if secret_keys:
                            result["failed"].append(
                                "settings carry secret-shaped "
                                "keys (%s) - a bundle never "
                                "holds keys or tokens"
                                % ", ".join(secret_keys))
                        consent_keys = _consent_setting_keys(value)
                        if consent_keys:
                            result["failed"].append(
                                "settings carry choices that "
                                "must be made on this PC (%s) - "
                                "consent does not travel in a "
                                "bundle" % ", ".join(consent_keys))
                        value_problems = _settings_value_problems(
                            value)
                        if value_problems:
                            result["failed"].append(
                                "settings carry values in the "
                                "wrong shape (%s)"
                                % ", ".join(value_problems[:5]))
            elif name.startswith(MEMORIES_PREFIX):
                if any(_bad_text_char(ch) for ch in name):
                    result["failed"].append(
                        "%s: memory file name carries hidden "
                        "characters" % "".join(
                            ch for ch in name
                            if not _bad_text_char(ch))[:200])
                elif not name.lower().endswith(".md") \
                        or os.path.basename(name).startswith("."):
                    result["failed"].append(
                        "%s: not a memory file this import "
                        "restores" % name)
                else:
                    try:
                        blob.decode("utf-8")
                    except UnicodeDecodeError:
                        result["failed"].append(
                            "%s: memory file is not UTF-8 "
                            "text" % name)
            elif name == MILESTONES_NAME and blob:
                try:
                    lines = blob.decode("utf-8").splitlines()
                except UnicodeDecodeError:
                    result["failed"].append(
                        "%s: milestones are not UTF-8 text"
                        % name)
                else:
                    for line in lines:
                        if not line.strip():
                            continue
                        try:
                            event, line_duplicates = _loads_object(
                                line.encode("utf-8"))
                        except (ValueError, UnicodeDecodeError,
                                RecursionError):
                            event, line_duplicates = None, []
                        if line_duplicates \
                                or not isinstance(event, dict) \
                                or not isinstance(
                                    event.get("event"), str) \
                                or not event["event"].strip():
                            result["failed"].append(
                                "%s: milestone line is not a "
                                "recorded event" % name)
                            break
        claimed_memories = manifest.get("memory_files")
        if claimed_memories is not None and claimed_memories != sorted(
                n for n in hashes
                if n.startswith(MEMORIES_PREFIX)):
            result["failed"].append(
                "manifest-memory_files-mismatch: the manifest "
                "does not list the memory files the bundle holds")
        claimed_lines = manifest.get("milestone_lines")
        if isinstance(claimed_lines, int) and not isinstance(
                claimed_lines, bool) \
                and MILESTONES_NAME in blobs:
            blob = blobs[MILESTONES_NAME]
            actual = (len(blob.decode(
                "utf-8", errors="replace").splitlines())
                if blob else 0)
            if claimed_lines != actual:
                result["failed"].append(
                    "manifest-milestone_lines-mismatch: the "
                    "manifest counts %d lines, the bundle holds "
                    "%d" % (claimed_lines, actual))
    result["ok"] = not result["failed"] and not result["missing"]
    return result


def import_bundle(bundle_path: str, target_data_dir: str,
                  passphrase: str | None = None) -> dict:
    """Restore a bundle into a fresh install's data/ directory.

    Verifies hashes first; on ANY verification failure nothing is
    applied. On success: settings are returned (apply them with
    ``apply_settings``), memory files are written under
    ``data/memories/``, and milestones replace ``milestones.jsonl``.
    The returned report lists ``applied``, ``missing``, ``extra``
    and ``failed`` — a section is never dropped without a line
    here. Sections absent from the bundle (e.g. a hand-made bundle
    with no milestones file) are ``missing``; the other sections
    still restore.

    Loophole batch 3 (#10): the bundle is decrypted with
    ``passphrase`` — without it, or for a legacy plain ZIP, or
    when the integrity check fails, import refuses and applies
    nothing.
    """
    from .backup import _read_bundle_zip

    report: dict = {"applied": [], "missing": [], "extra": [],
                    "failed": [], "settings": None,
                    "memory_files": 0, "milestone_lines": 0,
                    "milestones_skipped_malformed": 0}
    if not isinstance(target_data_dir, str) \
            or not target_data_dir.strip():
        report["failed"] = [
            "the target data folder must be named - "
            "nothing was applied"]
        return report
    check = verify_bundle(bundle_path, passphrase=passphrase)
    manifest = check["manifest"]
    if manifest is None:
        report["failed"] = check["failed"]
        return report
    # Hash failures are fatal and apply nothing. Extra entries and
    # missing manifest entries are reported, not fatal, except
    # that a missing settings section means settings cannot restore.
    fatal = [f for f in check["failed"]]
    if check["missing"]:
        fatal = fatal + [
            f"{name}: listed in the manifest but missing from "
            "the bundle" for name in check["missing"]]
    if fatal:
        report["failed"] = fatal
        report["extra"] = check["extra"]
        report["missing"] = check["missing"]
        return report
    report["extra"] = check["extra"]
    report["missing"] = check["missing"]
    incomplete = manifest.get("incomplete")
    if isinstance(incomplete, list):
        for item in incomplete:
            if isinstance(item, str) and item:
                report["missing"].append(
                    "incomplete in bundle: %s" % item)
    manifest_names = set((manifest.get("hashes") or {}).keys())

    inner, error = _read_bundle_zip(bundle_path, passphrase)
    if error is not None:
        report["failed"] = [error]
        return report
    with zipfile.ZipFile(io.BytesIO(inner)) as zf:
        names = set(zf.namelist()) & manifest_names
        blobs = {name: zf.read(name) for name in sorted(names)}
    settings = None
    if SETTINGS_NAME in names:
        try:
            settings, duplicates = _loads_object(
                blobs[SETTINGS_NAME])
            if duplicates:
                raise ValueError(
                    "settings.json lists a setting twice")
            if not isinstance(settings, dict):
                raise ValueError(
                    "settings.json is not a JSON object")
        except (ValueError, UnicodeDecodeError,
                RecursionError) as exc:
            report["failed"].append(
                f"{SETTINGS_NAME}: not readable as settings")
    elif SETTINGS_NAME not in report["missing"]:
        report["missing"].append(SETTINGS_NAME)
    memories_dir = os.path.join(target_data_dir, "memories")
    plan: list[tuple[str, str]] = []
    for name in sorted(names):
        if name == SETTINGS_NAME:
            continue
        if name == MILESTONES_NAME:
            plan.append((name, os.path.join(
                target_data_dir, MILESTONES_NAME)))
            continue
        if not name.startswith(MEMORIES_PREFIX):
            report["failed"].append(
                "%s: section this import does not restore, "
                "not applied" % name)
            continue
        rel = name[len(MEMORIES_PREFIX):]
        if not rel or rel.startswith("/") or ".." in rel.split("/"):
            report["failed"].append(
                f"{name}: unsafe path, not applied")
            continue
        dest = os.path.join(memories_dir, *rel.split("/"))
        if _safe_relpath(memories_dir, dest) == "":
            report["failed"].append(
                f"{name}: escapes memories dir")
            continue
        plan.append((name, dest))
    if MILESTONES_NAME not in names and \
            MILESTONES_NAME not in report["missing"]:
        report["missing"].append(MILESTONES_NAME)
    for name, dest in plan:
        base = (memories_dir if name.startswith(MEMORIES_PREFIX)
                else target_data_dir)
        real_base = os.path.realpath(base)
        ancestor = os.path.dirname(os.path.abspath(dest))
        rest = []
        while not os.path.exists(ancestor):
            rest.append(os.path.basename(ancestor))
            ancestor = os.path.dirname(ancestor)
        resolved_parent = os.path.join(
            os.path.realpath(ancestor), *reversed(rest))
        if resolved_parent != real_base and not \
                resolved_parent.startswith(real_base + os.sep):
            report["failed"].append(
                f"{name}: destination escapes the data folder "
                "through a link, not applied")
        elif os.path.isdir(dest) and not os.path.islink(dest):
            report["failed"].append(
                f"{name}: a folder sits where the restored "
                "file belongs, not applied")
        elif os.path.islink(dest):
            report["failed"].append(
                f"{name}: destination is a link, not applied")
    if report["failed"]:
        report["milestones_skipped_malformed"] = manifest.get(
            "milestones_skipped_malformed", 0)
        return report
    written: list[tuple[str, bytes | None]] = []
    try:
        for name, dest in plan:
            prior = None
            if os.path.isfile(dest):
                with open(dest, "rb") as fh:
                    prior = fh.read()
            written.append((dest, prior))
            parent = os.path.dirname(os.path.abspath(dest))
            os.makedirs(parent, exist_ok=True)
            fd, tmp = tempfile.mkstemp(
                dir=parent, prefix=".vyuk-import-", suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as fh:
                    fh.write(blobs[name])
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, dest)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            if name.startswith(MEMORIES_PREFIX):
                report["memory_files"] += 1
            elif name == MILESTONES_NAME:
                blob = blobs[name]
                report["milestone_lines"] = (
                    len(blob.decode("utf-8").splitlines())
                    if blob else 0)
    except (OSError, UnicodeDecodeError) as exc:
        for dest, prior in reversed(written):
            try:
                if prior is None:
                    if os.path.isfile(dest):
                        os.unlink(dest)
                else:
                    with open(dest, "wb") as fh:
                        fh.write(prior)
            except OSError:
                pass
        report["failed"].append(
            "import failed part-way and was rolled back: %s"
            % exc)
        report["memory_files"] = 0
        report["milestone_lines"] = 0
        report["milestones_skipped_malformed"] = manifest.get(
            "milestones_skipped_malformed", 0)
        return report
    if settings is not None:
        report["settings"] = settings
        report["applied"].append(SETTINGS_NAME)
    if report["memory_files"]:
        report["applied"].append("memories/")
    if MILESTONES_NAME in names:
        report["applied"].append(MILESTONES_NAME)
    report["milestones_skipped_malformed"] = manifest.get(
        "milestones_skipped_malformed", 0)
    return report


def apply_settings(settings: dict, store) -> list[str]:
    """Apply a restored settings dict to a store.

    ``store`` may be a plain dict (assigned in place) or a
    QSettings-like object with ``setValue``/``sync``. Returns the
    sorted list of keys written. This is the caller's one-line
    bridge back into the real QSettings store; import_bundle
    deliberately does not touch QSettings itself.
    """
    if not isinstance(settings, dict):
        raise TypeError("settings must be a dict")
    secret_keys = _secret_keys_union(settings)
    if secret_keys:
        raise ValueError(
            "settings carry secret-shaped keys (%s) - a bundle "
            "never holds keys or tokens, so nothing was applied"
            % ", ".join(secret_keys))
    consent_keys = _consent_setting_keys(settings)
    if consent_keys:
        raise ValueError(
            "settings carry choices that must be made on this "
            "PC (%s) - consent does not travel in a bundle, so "
            "nothing was applied" % ", ".join(consent_keys))
    value_problems = _settings_value_problems(settings)
    if value_problems:
        raise ValueError(
            "settings carry values in the wrong shape (%s) - "
            "nothing was applied"
            % ", ".join(value_problems[:5]))
    written = []
    if isinstance(store, dict):
        prior = {key: store.get(key, _ABSENT) for key in settings}
        try:
            for key in sorted(settings):
                store[key] = copy.deepcopy(settings[key])
                written.append(key)
        except Exception:
            for key, old in prior.items():
                if old is _ABSENT:
                    store.pop(key, None)
                else:
                    store[key] = old
            raise
        return written
    set_value = getattr(store, "setValue", None)
    if callable(set_value):
        value_fn = getattr(store, "value", None)
        all_keys_fn = getattr(store, "allKeys", None)
        stored = set()
        if callable(all_keys_fn):
            try:
                stored = set(str(key) for key in all_keys_fn())
            except Exception:
                stored = set()
        prior = {}
        for key in settings:
            if callable(value_fn) and key in stored:
                try:
                    prior[key] = value_fn(key)
                except Exception:
                    prior[key] = _ABSENT
            else:
                prior[key] = _ABSENT
        remove_fn = getattr(store, "remove", None)
        try:
            for key in sorted(settings):
                set_value(key, copy.deepcopy(settings[key]))
                written.append(key)
            sync = getattr(store, "sync", None)
            if callable(sync):
                sync_result = sync()
                if sync_result is not None \
                        and sync_result is not True:
                    raise RuntimeError(
                        "the settings could not be saved")
            status_fn = getattr(store, "status", None)
            if callable(status_fn):
                status = status_fn()
                name = getattr(status, "name", None) or str(status)
                if status is not None and name not in (
                        "0", "Status.NoError", "NoError"):
                    raise RuntimeError(
                        "the settings could not be saved "
                        "(QSettings status %s)" % (name,))
        except Exception as exc:
            rollback_failed = []
            for key in written:
                try:
                    if prior[key] is _ABSENT:
                        if callable(remove_fn):
                            remove_fn(key)
                        else:
                            rollback_failed.append(key)
                    else:
                        set_value(key, prior[key])
                except Exception:
                    rollback_failed.append(key)
            sync = getattr(store, "sync", None)
            if callable(sync):
                try:
                    sync()
                except Exception:
                    rollback_failed.append("sync")
            if rollback_failed:
                raise RuntimeError(
                    "applying settings failed and these could "
                    "not be put back: %s"
                    % ", ".join(sorted(set(rollback_failed))[:5])
                ) from exc
            raise
        return written
    raise TypeError("store must be a dict or a QSettings-like object")


class _Absent:
    pass


_ABSENT = _Absent()
