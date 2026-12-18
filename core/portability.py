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
    memories_dir = os.path.join(data_dir, "memories")
    out: dict[str, bytes] = {}
    unreadable: list[str] = []
    skipped: list[str] = []
    if os.path.islink(memories_dir):
        unreadable.append("memories (a link, not followed)")
        return out, unreadable, skipped
    if os.path.exists(memories_dir) and not os.path.isdir(memories_dir):
        unreadable.append("memories (not a folder)")
        return out, unreadable, skipped
    if not os.path.isdir(memories_dir):
        return out, unreadable, skipped
    for root, dirs, files in os.walk(memories_dir):
        dirs[:] = [d for d in dirs
                   if not os.path.islink(os.path.join(root, d))]
        for name in sorted(files):
            full = os.path.join(root, name)
            rel = _safe_relpath(memories_dir, full)
            if not rel:
                continue
            rel = rel.replace(os.sep, "/")
            if not name.lower().endswith(".md"):
                skipped.append(rel)
                continue
            if os.path.islink(full):
                unreadable.append(rel)
                continue
            try:
                with open(full, "rb") as fh:
                    out[MEMORIES_PREFIX + rel] = fh.read()
            except OSError:
                unreadable.append(rel)
    return out, unreadable, skipped


def _collect_milestones(data_dir: str):
    """(verbatim valid lines, count of skipped malformed lines)."""
    path = os.path.join(data_dir, "milestones.jsonl")
    if os.path.islink(path):
        return b"", 0, "milestones is a link, not followed"
    if os.path.exists(path) and not os.path.isfile(path):
        return b"", 0, "milestones is not a file"
    if not os.path.isfile(path):
        return b"", 0, None
    good: list[str] = []
    skipped = 0
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            stripped = line.strip()
            if not stripped:
                continue
            try:
                item = json.loads(stripped)
            except (ValueError, TypeError):
                skipped += 1
                continue
            if isinstance(item, dict) and item.get("event"):
                good.append(stripped)
            else:
                skipped += 1
    blob = ("\n".join(good) + "\n").encode("utf-8") if good else b""
    return blob, skipped, None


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
    from .backup import _SECRET_SETTING_KEY
    from .backup import encrypt_backup_blob

    if not passphrase:
        raise ValueError(_NO_PASSPHRASE_MSG)
    _secret_keys = sorted(
        str(k) for k in settings
        if _SECRET_SETTING_KEY.search(str(k)))
    if _secret_keys:
        raise ValueError(
            "settings carry secret-shaped keys (%s) - a bundle "
            "never holds keys or tokens, so nothing was written"
            % ", ".join(_secret_keys))
    try:
        settings_blob = json.dumps(settings, indent=2, sort_keys=True).encode("utf-8")
    except (TypeError, ValueError) as exc:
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
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in sorted(entries):
            zf.writestr(name, entries[name])
        zf.writestr(MANIFEST_NAME, manifest_blob)
    with open(out_path, "wb") as fh:
        fh.write(encrypt_backup_blob(inner.getvalue(), passphrase))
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
    from .backup import _read_bundle_zip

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
        if len(name_list) != len(set(name_list)):
            result["failed"] = ["bundle has duplicate entries"]
            return result
        if len({n.casefold() for n in name_list}) != len(name_list):
            result["failed"] = [
                "bundle has entries that differ only by letter "
                "case, which would overwrite each other on "
                "Windows"]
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
        _skipped_count = manifest.get("milestones_skipped_malformed")
        if _skipped_count is not None and (
                not isinstance(_skipped_count, int)
                or isinstance(_skipped_count, bool)
                or _skipped_count < 0):
            result["failed"].append(
                "manifest-milestones_skipped_malformed-not-a-count: "
                "%r" % (_skipped_count,))
        hashes = manifest.get("hashes") or {}
        if not isinstance(hashes, dict) or not all(
                isinstance(k, str) and isinstance(v, str)
                for k, v in hashes.items()):
            result["failed"] = ["manifest-hashes-not-a-mapping"]
            return result
        names = set(name_list)
        result["extra"] = sorted(n for n in names
                                 if n != MANIFEST_NAME and n not in hashes)
        result["missing"] = sorted(n for n in hashes if n not in names)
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
        # Settings.
        if SETTINGS_NAME in names:
            try:
                settings = json.loads(zf.read(SETTINGS_NAME).decode("utf-8"))
                if not isinstance(settings, dict):
                    raise ValueError("settings.json is not a JSON object")
            except (ValueError, UnicodeDecodeError) as exc:
                report["failed"].append(f"{SETTINGS_NAME}: {exc}")
            else:
                report["settings"] = settings
                report["applied"].append(SETTINGS_NAME)
        else:
            if SETTINGS_NAME not in report["missing"]:
                report["missing"].append(SETTINGS_NAME)
        # Memories (byte-for-byte, traversal-guarded).
        memories_dir = os.path.join(target_data_dir, "memories")
        for name in sorted(names):
            if not name.startswith(MEMORIES_PREFIX):
                continue
            rel = name[len(MEMORIES_PREFIX):]
            if not rel or rel.startswith("/") or ".." in rel.split("/"):
                report["failed"].append(f"{name}: unsafe path, not applied")
                continue
            dest = os.path.join(memories_dir, *rel.split("/"))
            if _safe_relpath(memories_dir, dest) == "":
                report["failed"].append(f"{name}: escapes memories dir")
                continue
            _real_base = os.path.realpath(memories_dir)
            _real_dest = os.path.realpath(dest)
            if _real_dest != _real_base and not _real_dest.startswith(
                    _real_base + os.sep):
                report["failed"].append(
                    f"{name}: destination escapes the memories "
                    "folder through a link, not applied")
                continue
            try:
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as fh:
                    fh.write(zf.read(name))
            except OSError as exc:
                report["failed"].append(f"{name}: {exc}")
            else:
                report["memory_files"] += 1
        if report["memory_files"]:
            report["applied"].append("memories/")
        # Milestones (fresh-install replace).
        if MILESTONES_NAME in names:
            try:
                blob = zf.read(MILESTONES_NAME)
                dest = os.path.join(target_data_dir, MILESTONES_NAME)
                os.makedirs(target_data_dir, exist_ok=True)
                with open(dest, "wb") as fh:
                    fh.write(blob)
                report["milestone_lines"] = (
                    len(blob.decode("utf-8").splitlines()) if blob else 0)
            except (OSError, UnicodeDecodeError) as exc:
                report["failed"].append(f"{MILESTONES_NAME}: {exc}")
            else:
                report["applied"].append(MILESTONES_NAME)
        else:
            if MILESTONES_NAME not in report["missing"]:
                report["missing"].append(MILESTONES_NAME)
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
