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
    from .backup import _secret_setting_keys, _valid_passphrase
    from .backup import encrypt_backup_blob

    if not _valid_passphrase(passphrase):
        raise ValueError(_NO_PASSPHRASE_MSG)
    if not isinstance(settings, dict) or not all(
            isinstance(k, str) for k in settings):
        raise ValueError(
            "settings must be an object with text keys - "
            "nothing was written")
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
    _secret_keys = _secret_setting_keys(settings)
    if _secret_keys:
        raise ValueError(
            "settings carry secret-shaped keys (%s) - a bundle "
            "never holds keys or tokens, so nothing was written"
            % ", ".join(_secret_keys))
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
        _parse_utc, _read_bundle_zip, _secret_setting_keys,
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
            manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
        except (KeyError, ValueError, UnicodeDecodeError) as exc:
            result["failed"] = [f"manifest-unreadable: {exc}"]
            return result
        if not isinstance(manifest, dict):
            result["failed"] = ["manifest-not-an-object"]
            return result
        result["manifest"] = manifest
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
                    value = json.loads(blob.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    result["failed"].append(
                        f"{name}: not valid JSON")
                else:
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
                        secret_keys = _secret_setting_keys(value)
                        if secret_keys:
                            result["failed"].append(
                                "settings carry secret-shaped "
                                "keys (%s) - a bundle never "
                                "holds keys or tokens"
                                % ", ".join(secret_keys))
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
            settings = json.loads(
                blobs[SETTINGS_NAME].decode("utf-8"))
            if not isinstance(settings, dict):
                raise ValueError(
                    "settings.json is not a JSON object")
        except (ValueError, UnicodeDecodeError) as exc:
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
    from .backup import _secret_setting_keys

    if not isinstance(settings, dict):
        raise TypeError("settings must be a dict")
    secret_keys = _secret_setting_keys(settings)
    if secret_keys:
        raise ValueError(
            "settings carry secret-shaped keys (%s) - a bundle "
            "never holds keys or tokens, so nothing was applied"
            % ", ".join(secret_keys))
    written = []
    if isinstance(store, dict):
        for key in sorted(settings):
            store[key] = settings[key]
            written.append(key)
        return written
    set_value = getattr(store, "setValue", None)
    if callable(set_value):
        for key in sorted(settings):
            set_value(key, settings[key])
            written.append(key)
        sync = getattr(store, "sync", None)
        if callable(sync):
            sync()
        return written
    raise TypeError("store must be a dict or a QSettings-like object")
