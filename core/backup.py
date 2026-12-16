"""Wave 10 (v5.65) Leaf 3 — PF-27 scheduled automatic backups (STAGED, unwired).

Scheduled snapshot engine: a ZIP bundle of settings + memory +
milestones, a scheduler record persisted in data/, a retention bound,
and a failure record that a status getter reports (never silent).
The schedule tick itself is a pure function (due? -> run -> record)
that the coordinator wires to the existing routine/watcher tick;
this module starts no thread and no background loop.

BUNDLE FORMAT — defined here, and deliberately CONVERGENT with
Leaf 2's portability module (core/portability.py), which was
read (not edited) while writing this module:

  settings.json          the settings snapshot (JSON object)
  memories/<relpath>.md  every .md file under data/memories/
  milestones.jsonl       the exported milestone lines, verbatim
  assistant.db           a consistent snapshot of the assistant
                         memory store (GAPS-27, M-V7 — see below)
  manifest.json          format, counts, and SHA-256 per entry

Manifest fields: ``format`` (``vyuk-portability-1`` — the same
format string Leaf 2 uses, so a PF-27 bundle verifies under
Leaf 2's ``verify_bundle`` and vice versa), ``created_at`` (UTC),
``hashes`` (bundle name -> SHA-256 hex), ``settings_keys``,
``milestone_lines``, ``milestones_skipped_malformed``, plus
backup-only keys ``backup_kind`` (``scheduled``) and
``app_version`` (``5.64.1``, the product version — this module
carries no product-version constant of its own beyond recording
the current one in the manifest).

CONVERGENCE POINT for the coordinator: the two modules share the
format but not code (leaf independence). If a single shared
reader/writer is wanted later, factor the manifest/hash helpers
out of these two modules into one home — do not let the two
format strings drift apart; the suite cross-checks a PF-27
bundle against Leaf 2's verifier.

Real formats (read from the tree, not invented):
- Settings: the QSettings-backed snapshot shape of
  ``core/settings_schema.py`` (``SettingsStore.snapshot()``).
  This module never touches QSettings itself — the caller passes
  a plain ``dict`` snapshot in and applies the restored dict back
  out — so it works with system python, with no Qt present.
- Memory: the Wave 6 file store (``core/memory_files.py``):
  Markdown + frontmatter files under ``data/memories/``.
  Files are copied byte-for-byte; this module never parses
  frontmatter, so it cannot mangle a record.
- Assistant memory (GAPS-27, M-V7): ``data/assistant.db`` —
  the facts/episodes store — IS in the bundle now, as the
  manifest entry ``assistant.db``: a consistent snapshot taken
  through the sqlite3 backup API (a live DB is never copied
  byte-for-byte — a mid-write copy would be corrupt). Before
  GAPS-27 the file was excluded by design ("the file store is
  the memory of record for portability"); the exclusion meant
  a restore could never bring the facts back, so the snapshot
  joins the manifest as a new entry — the layout of the other
  entries is unchanged. A bundle made before GAPS-27 simply
  has no such entry; restore reports it ``missing`` and applies
  the rest. When the file is absent or unsnapshotable at backup
  time it is omitted and the report says so explicitly
  (``assistant_db`` None + ``assistant_db_error``), never
  silently — the milestones-malformed pattern.
- Milestones: ``data/milestones.jsonl`` (``core/milestones.py``):
  append-only JSON Lines, one object per event with an ``event``
  field. Only well-formed lines are exported; malformed lines
  are counted in the report and the manifest, never silently
  dropped from the accounting.

Restore verifies every manifest hash BEFORE applying anything:
a single hash failure applies nothing. Entries present in the
ZIP but absent from the manifest are reported as ``extra`` and
never applied. Sections absent from the bundle are reported as
``missing``, never papered over.

Retention: ``prune_backups`` enforces max count AND max bytes,
oldest first, and NEVER prunes the newest bundle (at least one
bundle always survives, even if it alone exceeds max bytes).

Scheduler record (``data/backup_schedule_v565.json`` by default):
``interval_seconds``, ``last_run``, ``next_due``, ``last_status``
(``ok`` | ``failed`` | ``never``), ``last_bundle``,
``last_failure`` ({``at``, ``error``} or None) and ``total_runs``.
``schedule_tick`` is pure over (record, now, backup callable):
not due -> ``{"ran": False}``; due -> run, record, and on
exception record the failure and return it — never swallow it.
``get_status`` surfaces the last failure verbatim.

Stdlib only. Product VERSION is untouched (still 5.64.1).
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import sqlite3
import sys
import tempfile
import zipfile

from . import store_base
from .plain_errors import plain_error_text
from datetime import datetime, timezone

from .sqlite_utils import sqlite_file_uri

BUNDLE_FORMAT = "vyuk-portability-1"
SETTINGS_NAME = "settings.json"
MILESTONES_NAME = "milestones.jsonl"
ASSISTANT_DB_NAME = "assistant.db"
MANIFEST_NAME = "manifest.json"
MEMORIES_PREFIX = "memories/"
SCHEDULE_FILENAME = "backup_schedule_v565.json"
DEFAULT_INTERVAL_SECONDS = 7 * 24 * 3600  # weekly

# Phase 16 (16f, D-16F-1): the coverage list. The bundle engine was
# right and the manifest was stale — it predates playbooks, routines,
# the timeline, and watches, so a user who restored got their facts
# back and lost everything VYUK had learned how to do. These are
# single files under data/ (entry name == relative path), collected
# by create_backup and applied by restore_bundle with a
# .pre-restore-<timestamp> copy of anything they replace. The disk
# index is derived data (rebuildable from the indexed folders), so
# a torn or missing copy is reported, never fatal. The ledger and
# the receipts are deliberately NOT here — they are never collected.
# User documents and photos are NOT here either (R-16-5): this
# bundle backs up VYUK's data, not the user's files; Windows File
# History covers those, and the loss check says so.
COVERAGE_FILES: tuple[tuple[str, str], ...] = (
    ("playbooks.json", "playbooks.json"),
    ("routines.json", "routines.json"),
    ("timeline.jsonl", "timeline.jsonl"),
    ("watches.json", "watches.json"),
    ("senses_timeline.jsonl", "senses_timeline.jsonl"),
    ("disk_index.sqlite3", "disk_index.sqlite3"),
    ("disk_index_roots.json", "disk_index_roots.json"),
    (SCHEDULE_FILENAME, SCHEDULE_FILENAME),
    ("permission_grants.json", "permission_grants.json"),
    ("permission_folders.json", "permission_folders.json"),
    ("confirm_allowlist.json", "confirm_allowlist.json"),
    ("confirm_allowlist_paused.json", "confirm_allowlist_paused.json"),
    ("always_allow_events.jsonl", "always_allow_events.jsonl"),
    ("browser_site_grants.json", "browser_site_grants.json"),
    ("browser_denylist.json", "browser_denylist.json"),
    ("vision_exclusions.json", "vision_exclusions.json"),
    ("scheduler_reminders.json", "scheduler_reminders.json"),
    ("people_graph.json", "people_graph.json"),
    ("profiles.json", "profiles.json"),
    ("snippets.json", "snippets.json"),
    ("routine_templates.json", "routine_templates.json"),
    ("anticipation_routines.json", "anticipation_routines.json"),
)
# The stores the loss check reports on, in voice order: the
# covered stores first, then the deliberately-uncovered ones the
# check must name as uncovered instead of claiming "nothing lost".
_LOSS_CHECK_STORES: tuple[tuple[str, str], ...] = (
    (ASSISTANT_DB_NAME, "assistant database"),
    ("memories/", "memories"),
    (MILESTONES_NAME, "milestones"),
    ("playbooks.json", "proven workflows"),
    ("routines.json", "taught routines"),
    ("timeline.jsonl", "timeline"),
    ("watches.json", "watches"),
    ("disk_index.sqlite3", "file index"),
    ("senses_timeline.jsonl", "senses log"),
    ("permission_grants.json", "permission grants"),
    ("confirm_allowlist.json", "always-allow list"),
    ("scheduler_reminders.json", "reminders"),
    ("people_graph.json", "people and contacts"),
    ("profiles.json", "profiles"),
    ("snippets.json", "snippets"),
)
# Retention reconciliation (Phase 16 §6c D7): automatic pruning
# under the disclosed 8-bundle / 512 MB policy is retention, not
# overwriting a backup unconfirmed — the refusal covers the
# newest (or only) bundle and restoring over live data. The
# status sentence states it once, so the user sees it, not buried.
RETENTION_NOTE = (
    "I keep the last 8 bundles (512 MB); the newest is never pruned.")
from .version import VERSION as APP_VERSION

# Loophole batch 3 (#10, L-23): the backup is ENCRYPTED.
# A bundle is `VYUKBK1` + salt + nonce + HMAC-CTR ciphertext +
# tag, wrapping the same ZIP the v1 format wrote (whose manifest
# now says "vyuk-backup-v2"). The construction mirrors
# core/secrets_store (PBKDF2-HMAC-SHA256 key derivation,
# HMAC-CTR keystream, encrypt-then-MAC tag) and is implemented
# here, locally, so this module stays stdlib-only. A bundle
# written before encryption (a plain .zip) is refused on verify
# and restore with a plain-words reason — it is never silently
# treated as an encrypted bundle, and never decrypted.
BUNDLE_FORMAT_ENCRYPTED = "vyuk-backup-v2"
BUNDLE_MAGIC = b"VYUKBK1"
BUNDLE_SUFFIX = ".vyukbak"
LEGACY_SUFFIX = ".zip"
_BACKUP_KDF_ITERATIONS = 200_000
_BACKUP_SALT_BYTES = 16
_BACKUP_NONCE_BYTES = 16
_BACKUP_TAG_BYTES = 32  # full HMAC-SHA256 output
PASSPHRASE_FILENAME = "backup_passphrase.bin"
_NO_PASSPHRASE_MSG = (
    "no backup passphrase is set — set one in Settings "
    "(Advanced → Backup passphrase) before backing up; "
    "a backup without a passphrase is refused, never written "
    "in plaintext")


def _utcnow() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_utc(value: str | None):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=timezone.utc)
    except ValueError:
        return None


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _backup_keystream(key: bytes, nonce: bytes, length: int) -> bytes:
    """HMAC-CTR keystream, mirroring core/secrets_store._keystream:
    block i = HMAC-SHA256(key, nonce || i as 8-byte big-endian),
    concatenated and truncated."""
    out = bytearray()
    counter = 0
    while len(out) < length:
        out.extend(hmac.new(
            key, nonce + counter.to_bytes(8, "big"),
            hashlib.sha256).digest())
        counter += 1
    return bytes(out[:length])


def _derive_backup_key(passphrase: str, salt: bytes) -> bytes:
    """PBKDF2-HMAC-SHA256, 200,000 iterations, 32-byte key —
    the same derivation strength as core/secrets_store."""
    return hashlib.pbkdf2_hmac(
        "sha256", passphrase.encode("utf-8"), salt,
        _BACKUP_KDF_ITERATIONS, dklen=32)


def encrypt_backup_blob(plaintext: bytes, passphrase: str) -> bytes:
    """Wrap a ZIP in the encrypted bundle format:
    ``VYUKBK1`` + salt + nonce + ciphertext + tag. The tag is
    HMAC-SHA256(key, b"tag" + nonce + ct) — encrypt-then-MAC,
    mirroring core/secrets_store._machine_key_protect."""
    salt = os.urandom(_BACKUP_SALT_BYTES)
    nonce = os.urandom(_BACKUP_NONCE_BYTES)
    key = _derive_backup_key(passphrase, salt)
    stream = _backup_keystream(key, nonce, len(plaintext))
    ct = bytes(b ^ s for b, s in zip(plaintext, stream))
    tag = hmac.new(key, b"tag" + nonce + ct, hashlib.sha256).digest()
    return BUNDLE_MAGIC + salt + nonce + ct + tag


def decrypt_backup_blob(blob: bytes, passphrase: str) -> bytes:
    """Unwrap an encrypted bundle. The tag is verified FIRST
    (encrypt-then-MAC): no plaintext exists until it verifies.
    Raises ValueError for a wrong magic, a truncated bundle, or
    a tag mismatch (wrong passphrase or tampered bytes)."""
    head = len(BUNDLE_MAGIC) + _BACKUP_SALT_BYTES + _BACKUP_NONCE_BYTES
    if len(blob) < head + _BACKUP_TAG_BYTES:
        raise ValueError("backup bundle is truncated")
    if blob[:len(BUNDLE_MAGIC)] != BUNDLE_MAGIC:
        raise ValueError(
            "not an encrypted VYUK backup — this is a legacy "
            "plain backup, written before encryption; it cannot "
            "be verified or restored")
    salt = blob[len(BUNDLE_MAGIC):len(BUNDLE_MAGIC) + _BACKUP_SALT_BYTES]
    nonce = blob[len(BUNDLE_MAGIC) + _BACKUP_SALT_BYTES:head]
    tag = blob[-_BACKUP_TAG_BYTES:]
    ct = blob[head:-_BACKUP_TAG_BYTES]
    key = _derive_backup_key(passphrase, salt)
    expected = hmac.new(key, b"tag" + nonce + ct, hashlib.sha256).digest()
    if not hmac.compare_digest(tag, expected):
        raise ValueError(
            "backup integrity check failed — wrong passphrase "
            "or tampered backup")
    stream = _backup_keystream(key, nonce, len(ct))
    return bytes(b ^ s for b, s in zip(ct, stream))


def _read_bundle_zip(bundle_path: str, passphrase: str | None
                     ) -> tuple[bytes | None, str | None]:
    """(inner ZIP bytes, error): decrypt an encrypted bundle, or
    refuse a legacy plain ZIP / a missing passphrase with a
    plain-words reason. The error is None on success."""
    try:
        with open(bundle_path, "rb") as fh:
            blob = fh.read()
    except OSError as exc:
        return None, f"bundle-unreadable: {exc}"
    if blob[:2] == b"PK" and blob[:len(BUNDLE_MAGIC)] != BUNDLE_MAGIC:
        return None, (
            "legacy-plain-backup: this backup was written before "
            "encryption and cannot be verified or restored; take "
            "a new encrypted backup instead")
    if not passphrase:
        return None, (
            "passphrase-required: " + _NO_PASSPHRASE_MSG)
    try:
        return decrypt_backup_blob(blob, passphrase), None
    except ValueError as exc:
        return None, str(exc)


def set_backup_passphrase(data_dir: str, passphrase: str) -> str:
    """Store the backup passphrase for this data dir, protected
    by the secrets store (never in plaintext, never inside a
    backup — the backup never collects this file). Returns the
    path written. An empty passphrase clears it instead."""
    from .secrets_store import protect_bytes

    path = os.path.join(data_dir, PASSPHRASE_FILENAME)
    if not passphrase:
        envelope = None
        try:
            with open(path, "rb") as fh:
                envelope = fh.read()
        except OSError:
            envelope = None
        try:
            os.unlink(path)
        except OSError:
            pass
        try:
            from .secrets_store import delete_protected

            delete_protected(
                key_id="backup-passphrase:"
                       + os.path.abspath(data_dir),
                envelope=envelope)
        except Exception:
            pass
        return path
    os.makedirs(data_dir, exist_ok=True)
    blob = protect_bytes(
        passphrase.encode("utf-8"),
        key_id="backup-passphrase:" + os.path.abspath(data_dir))
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, blob)
    finally:
        os.close(fd)
    return path


def get_backup_passphrase(data_dir: str) -> str | None:
    """The stored backup passphrase, or None when none is set.
    A corrupt/unreadable store reads as unset (never partial)."""
    from .secrets_store import unprotect_bytes

    path = os.path.join(data_dir, PASSPHRASE_FILENAME)
    try:
        with open(path, "rb") as fh:
            blob = fh.read()
        return unprotect_bytes(blob).decode("utf-8")
    except Exception:  # noqa: BLE001 — unset, corrupt or unreadable
        return None


def has_backup_passphrase(data_dir: str) -> bool:
    """True when a backup passphrase is stored for this data dir."""
    return get_backup_passphrase(data_dir) is not None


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


def _collect_memories(data_dir: str) -> tuple[dict[str, bytes], list[str]]:
    memories_dir = os.path.join(data_dir, "memories")
    out: dict[str, bytes] = {}
    unreadable: list[str] = []
    if not os.path.isdir(memories_dir):
        return out, unreadable
    for root, dirs, files in os.walk(memories_dir):
        dirs[:] = [d for d in dirs
                   if not os.path.islink(os.path.join(root, d))]
        for name in sorted(files):
            if not name.endswith(".md"):
                continue
            full = os.path.join(root, name)
            if os.path.islink(full):
                unreadable.append(name)
                continue
            rel = _safe_relpath(memories_dir, full)
            if not rel:
                continue
            try:
                with open(full, "rb") as fh:
                    out[MEMORIES_PREFIX + rel.replace(os.sep, "/")] = fh.read()
            except OSError:
                unreadable.append(rel.replace(os.sep, "/"))
    return out, unreadable


def _collect_milestones(data_dir: str) -> tuple[bytes, int, str | None]:
    path = os.path.join(data_dir, "milestones.jsonl")
    if not os.path.isfile(path) or os.path.islink(path):
        return b"", 0, None
    good: list[str] = []
    skipped = 0
    try:
        fh = open(path, "r", encoding="utf-8", errors="replace")
    except OSError as exc:
        return b"", 0, plain_error_text(exc)
    with fh:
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


def _collect_assistant_db(data_dir: str
                          ) -> tuple[bytes | None, str | None, int]:
    """(snapshot bytes, error, transcripts stripped): a consistent
    snapshot of data/assistant.db via the sqlite3 backup API.
    Absent -> (None, "absent", 0); unsnapshotable ->
    (None, <reason>, 0). The
    caller omits the entry and records the reason — a snapshot
    failure never fails the whole bundle."""
    path = os.path.join(data_dir, ASSISTANT_DB_NAME)
    if not os.path.isfile(path):
        return None, "absent", 0
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix="vyuk-assistant-db-",
                                   suffix=".sqlite3")
        os.close(fd)
        src = sqlite3.connect(
            sqlite_file_uri(path, "mode=ro"), uri=True, timeout=5.0)
        try:
            dst = sqlite3.connect(tmp, timeout=5.0)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        # Loophole batch 3 (L-23): the chat history never leaves
        # the machine in a backup — the transcripts are stripped
        # from the SNAPSHOT (the live database is untouched), the
        # freed pages vacuumed so no transcript bytes linger in
        # the file, and the stripped count is reported. Facts,
        # memories and milestones still back up; a restore brings
        # the facts back without the turns that taught them.
        stripped = 0
        conn = sqlite3.connect(tmp, timeout=5.0)
        try:
            try:
                stripped = conn.execute(
                    "SELECT COUNT(*) FROM conversation_logs"
                    ).fetchone()[0]
            except sqlite3.Error:
                stripped = 0
            else:
                if stripped:
                    conn.execute("DELETE FROM conversation_logs")
                    conn.commit()
                    conn.execute("VACUUM")
        finally:
            conn.close()
        with open(tmp, "rb") as fh:
            return fh.read(), None, int(stripped)
    except Exception as exc:  # noqa: BLE001 — the omission +
        return None, str(exc), 0  # reason below is the honest answer
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _snapshot_sqlite(path: str) -> bytes:
    fd, tmp = tempfile.mkstemp(prefix="vyuk-coverage-db-",
                               suffix=".sqlite3")
    os.close(fd)
    try:
        src = sqlite3.connect(
            sqlite_file_uri(path, "mode=ro"), uri=True, timeout=5.0)
        try:
            dst = sqlite3.connect(tmp, timeout=5.0)
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
        with open(tmp, "rb") as fh:
            return fh.read()
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _sqlite_blob_ok(blob: bytes) -> bool:
    if not blob:
        return True
    if not blob.startswith(b"SQLite format 3\x00"):
        return False
    fd, tmp = tempfile.mkstemp(prefix="vyuk-verify-db-",
                               suffix=".sqlite3")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        conn = sqlite3.connect(
            sqlite_file_uri(tmp, "mode=ro"), uri=True, timeout=5.0)
        try:
            row = conn.execute("PRAGMA quick_check").fetchone()
        finally:
            conn.close()
        return bool(row) and row[0] == "ok"
    except Exception:
        return False
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _section_shape_error(name: str, blob: bytes) -> str | None:
    if name == SETTINGS_NAME:
        try:
            value = json.loads(blob.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return f"{name}: not valid JSON"
        if not isinstance(value, dict):
            return f"{name}: not a JSON object"
        return None
    if name == ASSISTANT_DB_NAME or name.endswith((".sqlite3", ".db")):
        if not _sqlite_blob_ok(blob):
            return f"{name}: not a readable database"
        return None
    if name.endswith(".json"):
        try:
            json.loads(blob.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return f"{name}: not valid JSON"
    return None


def create_backup(data_dir: str, settings: dict, out_path: str,
                  passphrase: str | None = None,
                  backup_kind: str = "scheduled") -> dict:
    """Write one scheduled backup bundle; return a creation report.

    ``data_dir`` is read, never written (memories/milestones are
    read from it). ``settings`` must be a JSON-serialisable dict;
    a ValueError is raised rather than exporting a lossy bundle.
    The report carries ``bundle``, ``format``, ``settings_keys``,
    ``memory_files``, ``milestone_lines``,
    ``milestones_skipped_malformed`` and ``size_bytes`` — plus
    ``assistant_db`` (snapshot bytes, or None when the store was
    absent/unsnapshotable) and ``assistant_db_error`` (the reason
    when omitted, else None).

    Loophole batch 3 (#10, L-23): ``passphrase`` is REQUIRED —
    without it the backup refuses (ValueError, plain words) and
    nothing is written, never a plaintext bundle. With it, the
    bundle is encrypted (``VYUKBK1`` format, see the module
    constants) and the report carries ``encrypted: True`` plus
    ``transcripts_stripped`` (chat turns removed from the
    assistant.db snapshot). The ledger and the receipts are
    never collected — they are not in the entries map and never
    enter a bundle.

    Phase 18 §5e (D-EXP-2): ``backup_kind`` names the manifest
    honestly — "scheduled" for the routine tick, "manual" for a
    user-asked export (voice or Settings). The default stays
    "scheduled" so the existing scheduled caller is unchanged.
    """
    if not passphrase:
        raise ValueError(_NO_PASSPHRASE_MSG)
    _data_abs = os.path.abspath(str(data_dir))
    _out_abs = os.path.abspath(str(out_path))
    _backups_abs = os.path.join(_data_abs, "backups")
    if (_out_abs == _data_abs
            or _out_abs.startswith(_data_abs + os.sep)) and not (
            _out_abs.startswith(_backups_abs + os.sep)):
        raise ValueError(
            "Export refused: the bundle cannot overwrite your live "
            "data folder - choose a destination outside it, or in "
            "its backups folder.")
    try:
        settings_blob = json.dumps(
            settings, indent=2, sort_keys=True).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"settings are not JSON-serialisable: {exc}") from exc
    milestones_blob, milestones_skipped, milestones_error = (
        _collect_milestones(data_dir))
    memories, memories_unreadable = _collect_memories(data_dir)
    assistant_blob, assistant_error, transcripts_stripped = (
        _collect_assistant_db(data_dir))
    entries: dict[str, bytes] = {SETTINGS_NAME: settings_blob}
    entries.update(memories)
    entries[MILESTONES_NAME] = milestones_blob
    if assistant_blob is not None:
        entries[ASSISTANT_DB_NAME] = assistant_blob
    # Phase 16 (16f, D-16F-1): the coverage list — the stores the
    # bundle used to lose. Each file present is hashed exactly
    # like the old entries, so verify/restore need no change
    # beyond the list; an absent file is named in the report,
    # never invented.
    coverage_files: list[str] = []
    coverage_missing: list[str] = []
    coverage_unreadable: list[str] = []
    for entry_name, rel_path in COVERAGE_FILES:
        path = os.path.join(str(data_dir), rel_path)
        if not os.path.exists(path):
            coverage_missing.append(entry_name)
            continue
        if not os.path.isfile(path) or os.path.islink(path):
            coverage_unreadable.append(entry_name)
            continue
        try:
            if entry_name.endswith((".sqlite3", ".db")):
                entries[entry_name] = _snapshot_sqlite(path)
            else:
                with open(path, "rb") as fh:
                    entries[entry_name] = fh.read()
            coverage_files.append(entry_name)
        except Exception:
            coverage_unreadable.append(entry_name)
    manifest = {
        "format": BUNDLE_FORMAT_ENCRYPTED,
        "created_at": _utcnow(),
        "backup_kind": backup_kind,
        "app_version": APP_VERSION,
        "hashes": {name: _sha256(blob)
                   for name, blob in entries.items()},
        "settings_keys": sorted(settings.keys()),
        "milestone_lines": (
            len(milestones_blob.decode("utf-8").splitlines())
            if milestones_blob else 0),
        "milestones_skipped_malformed": milestones_skipped,
        "transcripts_stripped": transcripts_stripped,
    }
    manifest_blob = json.dumps(
        manifest, indent=2, sort_keys=True).encode("utf-8")
    parent = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(parent, exist_ok=True)
    inner = io.BytesIO()
    with zipfile.ZipFile(inner, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MANIFEST_NAME, manifest_blob)
        for name in sorted(entries):
            zf.writestr(name, entries[name])
    store_base.atomic_write(
        out_path, encrypt_backup_blob(inner.getvalue(), passphrase))
    return {
        "bundle": out_path,
        "format": BUNDLE_FORMAT_ENCRYPTED,
        "encrypted": True,
        "transcripts_stripped": transcripts_stripped,
        "settings_keys": len(settings),
        "memory_files": len(memories),
        "milestone_lines": manifest["milestone_lines"],
        "milestones_skipped_malformed": milestones_skipped,
        "assistant_db": (len(assistant_blob)
                         if assistant_blob is not None else None),
        "assistant_db_error": assistant_error,
        "coverage_files": coverage_files,
        "coverage_missing": coverage_missing,
        "coverage_unreadable": coverage_unreadable,
        "memories_unreadable": memories_unreadable,
        "milestones_error": milestones_error,
        "size_bytes": os.path.getsize(out_path),
    }


def verify_bundle(bundle_path: str, passphrase: str | None = None
                  ) -> dict:
    """Check a bundle's manifest hashes without applying anything.

    Returns {"ok", "manifest", "failed", "extra", "missing"}:
    ``failed`` lists hash mismatches and unreadable parts,
    ``extra`` lists ZIP entries absent from the manifest,
    ``missing`` lists manifest entries absent from the ZIP.

    Loophole batch 3 (#10): the bundle is decrypted first with
    ``passphrase`` — without one, or for a legacy plain ZIP, or
    when the integrity check fails (wrong passphrase or tampered
    bytes), verification fails and ``ok`` is False; nothing is
    treated as verified on a failed decrypt.
    """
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
        names = set(name_list)
        if len(name_list) != len(names):
            result["failed"] = ["bundle has duplicate entries"]
            return result
        if MANIFEST_NAME not in names:
            result["failed"] = ["manifest-missing"]
            return result
        try:
            manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            result["failed"] = [f"manifest-unreadable: {exc}"]
            return result
        if not isinstance(manifest, dict):
            result["failed"] = ["manifest-not-an-object"]
            return result
        result["manifest"] = manifest
        # Phase 18 §5e: both bundle formats verify here. The
        # scheduled/manual bundle ("vyuk-backup-v2") and the
        # portability bundle ("vyuk-portability-1", the GUI's
        # export) are the same encrypted envelope with the same
        # hash discipline — the format string names the manifest
        # shape, and the restore tolerates a missing section
        # (an assistant.db-less portability bundle restores
        # with assistant.db reported missing, never invented).
        # A format outside this allowlist is still refused: a
        # legacy plain ZIP or a foreign file never verifies.
        if manifest.get("format") not in (
                BUNDLE_FORMAT_ENCRYPTED, BUNDLE_FORMAT):
            result["failed"].append(
                f"format-mismatch: {manifest.get('format')!r} "
                f"!= {BUNDLE_FORMAT_ENCRYPTED!r} or "
                f"{BUNDLE_FORMAT!r}")
        hashes = manifest.get("hashes") or {}
        if not isinstance(hashes, dict) or not all(
                isinstance(k, str) and isinstance(v, str)
                for k, v in hashes.items()):
            result["failed"] = ["manifest-hashes-not-a-mapping"]
            return result
        for name in sorted(names):
            if name == MANIFEST_NAME:
                continue
            if name not in hashes:
                result["extra"].append(name)
        for name in sorted(hashes):
            if name not in names:
                result["missing"].append(name)
                continue
            try:
                blob = zf.read(name)
            except Exception as exc:
                result["failed"].append(f"{name}: unreadable: {exc}")
                continue
            if _sha256(blob) != hashes[name]:
                result["failed"].append(f"{name}: hash-mismatch")
                continue
            shape_error = _section_shape_error(name, blob)
            if shape_error:
                result["failed"].append(shape_error)
    result["ok"] = not result["failed"] and not result["missing"]
    return result


def _drop_sqlite_sidecars(dest: str) -> None:
    for suffix in ("-wal", "-shm"):
        try:
            os.unlink(dest + suffix)
        except OSError:
            pass


def restore_bundle(bundle_path: str, target_data_dir: str,
                   settings_store=None,
                   passphrase: str | None = None) -> dict:
    """Restore a bundle into a data/ directory.

    Verifies hashes first; on ANY verification failure nothing is
    applied. On success: memory files are written under
    ``data/memories/``, milestones replace ``milestones.jsonl``
    (the previous file, if any, is kept as
    ``milestones.jsonl.pre-restore-<UTC timestamp>`` and named in
    the report), assistant.db replaces ``assistant.db`` (the
    previous file, if any, is kept as
    ``assistant.db.pre-restore-<UTC timestamp>`` and named in
    ``assistant_db_backup``), and settings are either returned in
    ``report["settings"]`` or applied to ``settings_store`` when
    one is supplied (a plain dict, or a QSettings-like object
    with ``setValue``/``sync``). Sections absent from the bundle
    are ``missing``, never papered over.

    Loophole batch 3 (#10): the bundle is decrypted with
    ``passphrase`` first — without it, or for a legacy plain
    ZIP, or when the integrity check fails, verification fails
    and nothing is applied.
    """
    report: dict = {"applied": [], "missing": [], "extra": [],
                    "failed": [], "settings": None,
                    "memory_files": 0, "milestone_lines": 0,
                    "milestones_skipped_malformed": 0,
                    "milestones_backup": None,
                    "assistant_db_backup": None,
                    "coverage_restored": [],
                    "coverage_backups": {}}
    check = verify_bundle(bundle_path, passphrase=passphrase)
    manifest = check["manifest"]
    if manifest is None:
        report["failed"] = check["failed"]
        return report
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
        if SETTINGS_NAME in names:
            try:
                settings = json.loads(
                    zf.read(SETTINGS_NAME).decode("utf-8"))
                if not isinstance(settings, dict):
                    raise ValueError("settings.json is not a JSON object")
            except (ValueError, UnicodeDecodeError) as exc:
                report["failed"].append(f"{SETTINGS_NAME}: {exc}")
            else:
                report["settings"] = settings
                if settings_store is not None:
                    if isinstance(settings_store, dict):
                        for key in sorted(settings):
                            settings_store[key] = settings[key]
                    elif callable(getattr(settings_store, "setValue", None)):
                        for key in sorted(settings):
                            settings_store.setValue(key, settings[key])
                        sync = getattr(settings_store, "sync", None)
                        if callable(sync):
                            sync()
                    else:
                        report["failed"].append(
                            "settings_store: not a dict or QSettings-like")
                report["applied"].append(SETTINGS_NAME)
        elif SETTINGS_NAME not in report["missing"]:
            report["missing"].append(SETTINGS_NAME)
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
            try:
                store_base.atomic_write(dest, zf.read(name))
            except OSError as exc:
                report["failed"].append(f"{name}: {exc}")
            else:
                report["memory_files"] += 1
        if report["memory_files"]:
            report["applied"].append("memories/")
        if MILESTONES_NAME in names:
            try:
                blob = zf.read(MILESTONES_NAME)
                os.makedirs(target_data_dir, exist_ok=True)
                dest = os.path.join(target_data_dir, MILESTONES_NAME)
                if os.path.isfile(dest):
                    stamp = _utcnow().replace(":", "").replace("-", "")
                    backup = dest + ".pre-restore-" + stamp
                    with open(dest, "rb") as src:
                        store_base.atomic_write(backup, src.read())
                    report["milestones_backup"] = backup
                store_base.atomic_write(dest, blob)
                report["milestone_lines"] = (
                    len(blob.decode("utf-8").splitlines()) if blob else 0)
            except OSError as exc:
                report["failed"].append(f"{MILESTONES_NAME}: {exc}")
            else:
                report["applied"].append(MILESTONES_NAME)
        elif MILESTONES_NAME not in report["missing"]:
            report["missing"].append(MILESTONES_NAME)
        if ASSISTANT_DB_NAME in names:
            try:
                blob = zf.read(ASSISTANT_DB_NAME)
                os.makedirs(target_data_dir, exist_ok=True)
                dest = os.path.join(target_data_dir, ASSISTANT_DB_NAME)
                if os.path.isfile(dest):
                    stamp = _utcnow().replace(":", "").replace("-", "")
                    backup = dest + ".pre-restore-" + stamp
                    with open(dest, "rb") as src:
                        store_base.atomic_write(backup, src.read())
                    report["assistant_db_backup"] = backup
                store_base.atomic_write(dest, blob)
                _drop_sqlite_sidecars(dest)
            except OSError as exc:
                report["failed"].append(f"{ASSISTANT_DB_NAME}: {exc}")
            else:
                report["applied"].append(ASSISTANT_DB_NAME)
        elif ASSISTANT_DB_NAME not in report["missing"]:
            report["missing"].append(ASSISTANT_DB_NAME)
        # Phase 16 (16f, D-16F-1): the coverage files. The plan's
        # claim that verify/restore "need no change beyond the
        # list" was wrong for restore — restore_bundle applies
        # named sections, it does not iterate the manifest — so
        # this generic loop is the fix, not a second engine: each
        # covered file present in the bundle replaces the live
        # one, keeping the replaced file as a .pre-restore copy
        # exactly like milestones/assistant.db; a file an old
        # bundle never held is reported missing, never invented.
        for entry_name, rel_path in COVERAGE_FILES:
            if entry_name not in names:
                if entry_name not in report["missing"]:
                    report["missing"].append(entry_name)
                continue
            try:
                blob = zf.read(entry_name)
                os.makedirs(target_data_dir, exist_ok=True)
                dest = os.path.join(target_data_dir, rel_path)
                if os.path.isfile(dest):
                    stamp = _utcnow().replace(":", "").replace("-", "")
                    backup = dest + ".pre-restore-" + stamp
                    with open(dest, "rb") as src:
                        store_base.atomic_write(backup, src.read())
                    report["coverage_backups"][entry_name] = backup
                store_base.atomic_write(dest, blob)
                if entry_name.endswith((".sqlite3", ".db")):
                    _drop_sqlite_sidecars(dest)
            except OSError as exc:
                report["failed"].append(f"{entry_name}: {exc}")
            else:
                report["coverage_restored"].append(entry_name)
        if report["coverage_restored"]:
            report["applied"].append("coverage/")
    report["milestones_skipped_malformed"] = manifest.get(
        "milestones_skipped_malformed", 0)
    return report


# ----------------------------------------------------------------------
# Phase 18 §5e — "your data is a folder": the manual export/import
# seams the voice tool and the Settings buttons share. The bundle
# is the encrypted backup above (never a plaintext file, never a
# secret — see D-EXP-2); the passphrase is the stored backup
# passphrase, never a tool argument and never spoken aloud.
# ----------------------------------------------------------------------

SNAPSHOT_PREFIX = "data.pre-restore-"
SNAPSHOT_KEEP = 3

_NO_PASSPHRASE_EXPORT_MSG = (
    "Export refused: no backup passphrase is set — set one in "
    "Settings (Advanced → Backup passphrase) first.")

_NO_PASSPHRASE_IMPORT_MSG = (
    "Import refused: no backup passphrase is set — set one in "
    "Settings (Advanced → Backup passphrase) first.")


def snapshot_data_dir(data_dir: str, *, keep: int = SNAPSHOT_KEEP,
                     ) -> str | None:
    """Copy data/ to a dated sibling before a restore (D-EXP-3).

    Returns the snapshot path, or None when there is nothing live
    to protect (no data/ yet, or only the backups/ archive inside
    it — a fresh PC). The copy excludes ``backups/`` (the bundles
    are themselves backups; the snapshot protects the LIVE state,
    not the archive). Older snapshots prune to ``keep`` (newest
    first). A snapshot that cannot be written raises — the caller
    refuses the restore rather than replacing live data with no
    way back.
    """
    import shutil

    data_dir = os.path.abspath(str(data_dir))
    if not os.path.isdir(data_dir):
        return None
    live = [e for e in os.listdir(data_dir) if e != "backups"]
    if not live:
        return None
    parent = os.path.dirname(data_dir)
    stamp = _utcnow().replace(":", "").replace("-", "")
    dest = os.path.join(parent, SNAPSHOT_PREFIX + stamp)
    # Two restores inside one second must not collide on the same
    # folder name (copytree refuses an existing destination) — a
    # numeric suffix keeps the second snapshot instead of refusing
    # the restore for a clock tick.
    _n = 2
    while os.path.exists(dest):
        dest = os.path.join(parent, "%s%s-%d" % (SNAPSHOT_PREFIX,
                                                 stamp, _n))
        _n += 1
    shutil.copytree(data_dir, dest,
                    ignore=shutil.ignore_patterns("backups"))
    try:
        snaps = sorted(
            e for e in os.listdir(parent)
            if e.startswith(SNAPSHOT_PREFIX)
            and os.path.isdir(os.path.join(parent, e)))
        for old in snaps[:-keep] if keep > 0 else snaps:
            shutil.rmtree(os.path.join(parent, old),
                          ignore_errors=True)
    except Exception:  # noqa: BLE001 — prune is best-effort
        pass
    return dest


def _newest_bundle(data_dir: str) -> str | None:
    """The newest *.vyukbak in data/backups/, or None. A scheduled
    backup is a valid bundle too (same format, same contents plus
    assistant.db) — the default import restores the latest backup,
    whatever made it. The reply always names the file used."""
    import glob

    backups_dir = os.path.join(str(data_dir), "backups")
    cands = glob.glob(os.path.join(backups_dir, "*.vyukbak"))
    if not cands:
        return None
    return max(cands, key=lambda p: os.path.getmtime(p))


def _verify_failure_reason(check: dict) -> str:
    failed = check.get("failed") or []
    if failed:
        return str(failed[0])
    missing = check.get("missing") or []
    if missing:
        return ("the bundle is incomplete - %s listed in its "
                "manifest but missing" % ", ".join(sorted(missing)[:3]))
    return "verification failed"


def export_my_data(destination=None, *, data_dir=None,
                   qsettings_get=None) -> dict:
    """Write one manual export bundle; return the create report
    plus a ``sentence`` (the plain-words reply).

    The settings are the portability allowlist
    (collect_portability_settings: voice/brain/language/theme
    prefs only — no api_key, no groq_api_key, no token, ever).
    ``qsettings_get`` is the GUI's QSettings reader when the
    window is present (the four display prefs); without it the
    export matches the scheduled backup (config-backed only)
    and the sentence says so by naming what the bundle holds.
    The passphrase is the stored one — never an argument, never
    spoken. A missing passphrase refuses with a plain sentence.
    """
    from .profiles import effective_data_dir as _effective

    _DD = _effective()
    from .config import config as _cfg
    from .w10_wiring import BACKUP_DIRNAME, collect_portability_settings

    data_dir = str(data_dir or _DD)
    passphrase = get_backup_passphrase(data_dir)
    if not passphrase:
        raise ValueError(_NO_PASSPHRASE_EXPORT_MSG)
    settings = collect_portability_settings(
        _cfg, qsettings_get=qsettings_get)
    if destination:
        out_path = str(destination)
    else:
        stamp = _utcnow().replace(":", "").replace("-", "")
        out_path = os.path.join(
            data_dir, BACKUP_DIRNAME, f"vyuk-export-{stamp}.vyukbak")
    report = create_backup(data_dir, settings, out_path,
                           passphrase=passphrase, backup_kind="manual")
    # Phase 18 §5e: the export is only claimed after the written
    # bundle re-reads clean (decrypt + hash check) — a bundle
    # that fails its own verification is deleted and the export
    # refused, never left as if it were good (A5-sysreadback).
    check = verify_bundle(out_path, passphrase=passphrase)
    if not check["ok"]:
        try:
            os.unlink(out_path)
        except OSError:
            pass
        raise ValueError(
            "Export failed: the bundle did not verify after "
            "writing (%s) — nothing was kept."
            % _verify_failure_reason(check))
    report["sentence"] = (
        "Exported your data to %s — %d settings, %d memory files, "
        "%d milestone lines, %d data files (routines, reminders, "
        "grants, people, profiles and the rest). It does not "
        "include your Google sign-in, your keys, or which skills "
        "and plugins you trust — you sign in again on a new PC."
        % (os.path.basename(out_path), report["settings_keys"],
           report["memory_files"], report["milestone_lines"],
           len(report.get("coverage_files") or [])))
    _left_out = []
    if report.get("coverage_unreadable"):
        _left_out.append(
            "could not read " + ", ".join(
                sorted(report["coverage_unreadable"])))
    if report.get("memories_unreadable"):
        _left_out.append(
            "could not read memory files " + ", ".join(
                sorted(report["memories_unreadable"])))
    if report.get("milestones_error"):
        _left_out.append("could not read milestones")
    if report.get("assistant_db_error") not in (None, "absent"):
        _left_out.append("could not snapshot the assistant database")
    if _left_out:
        report["sentence"] += (
            " Left out, because the files were locked or "
            "unreadable: " + "; ".join(_left_out) + ".")
    return report


def import_my_data(bundle_path=None, *, data_dir=None,
                   qsettings_set=None) -> dict:
    """Restore a bundle after verifying it; return the restore
    report plus a ``sentence`` (the plain-words reply).

    Order is the D-EXP-3 rule: passphrase, then resolve the
    bundle (named, or the newest in data/backups/), then
    verify_bundle — a corrupt or wrong-passphrase bundle
    refuses and touches NOTHING — then snapshot_data_dir (the
    pre-restore folder, kept as a dated backup), then
    restore_bundle, then the settings application (config-backed
    keys via save_env_setting; QSettings-backed display prefs
    only when ``qsettings_set`` is supplied — without it they
    land in ``settings_skipped`` and the sentence names them,
    so a voice import never silently drops a setting).
    ``restore_bundle`` already keeps the replaced milestones /
    assistant.db files as .pre-restore copies; the folder
    snapshot additionally covers memory files it overwrites.
    A failed snapshot refuses the restore (no way back = no
    restore); a failed apply is reported in the report, never
    hidden, with the snapshot named as the way back.
    """
    from .profiles import effective_data_dir as _effective

    _DD = _effective()
    from .config import save_env_setting as _save_env
    from .w10_wiring import apply_portability_settings

    data_dir = str(data_dir or _DD)
    passphrase = get_backup_passphrase(data_dir)
    if not passphrase:
        raise ValueError(_NO_PASSPHRASE_IMPORT_MSG)
    if bundle_path:
        bundle = str(bundle_path)
        if not os.path.isfile(bundle):
            raise ValueError(
                "Import refused: no bundle at %s — name the bundle "
                "file, or export first." % bundle)
    else:
        bundle = _newest_bundle(data_dir)
        if bundle is None:
            raise ValueError(
                "Import refused: no export found in your backups "
                "folder — export first, or name the bundle file.")
    check = verify_bundle(bundle, passphrase=passphrase)
    if not check["ok"]:
        raise ValueError(
            "Import refused: that bundle failed verification "
            "(%s) — nothing was changed."
            % _verify_failure_reason(check))
    try:
        snapshot = snapshot_data_dir(data_dir)
    except Exception as exc:  # noqa: BLE001 — no way back: refuse
        raise ValueError(
            "Import refused: your current data could not be kept "
            "as a dated backup (%s) — nothing was changed."
            % exc) from exc
    report = restore_bundle(bundle, data_dir, passphrase=passphrase)
    report["bundle"] = bundle
    report["snapshot"] = snapshot
    applied = apply_portability_settings(
        report.get("settings") or {},
        config_save_fn=_save_env, qsettings_set=qsettings_set)
    report["settings_applied"] = applied["applied"]
    report["settings_skipped"] = applied["skipped"]
    _files_restored = (
        int(report.get("memory_files") or 0)
        + len(report.get("coverage_restored") or [])
        + len([a for a in report.get("applied", [])
               if a not in ("memories/", "coverage/")]))
    sentence = (
        "Imported your data from %s — %d files restored, %d "
        "settings applied."
        % (os.path.basename(bundle), _files_restored,
           len(applied["applied"])))
    if report.get("extra"):
        sentence += (
            " %d entries in the bundle were not in its manifest "
            "and were ignored (%s)."
            % (len(report["extra"]),
               ", ".join(sorted(report["extra"])[:3])))
    if report.get("failed"):
        sentence += (
            " %d parts failed (%s) — your previous data is kept at "
            "%s."
            % (len(report["failed"]),
               "; ".join(str(f) for f in report["failed"][:2]),
               os.path.basename(snapshot) if snapshot else "nowhere"))
    elif snapshot:
        sentence += (
            " Your previous data is kept at %s."
            % os.path.basename(snapshot))
    if applied["skipped"]:
        sentence += (
            " The bundle's display choices (%s) weren't applied by "
            "voice — import the same bundle in Settings to apply "
            "them." % ", ".join(sorted(applied["skipped"])))
    sentence += (
        " Your Google sign-in and your keys were never in the "
        "bundle.")
    report["sentence"] = sentence
    return report


def _production_qsettings_get():
    """The GUI's QSettings reader for the voice export, or None.

    Only when a QApplication exists (the window is running) —
    without one (headless tests, a bare funnel call) there is no
    store to read, and the export matches the scheduled backup
    instead of inventing a settings location. Never raises."""
    try:
        from PySide6.QtWidgets import QApplication
        if QApplication.instance() is None:
            return None
        from .config_spec import qsettings_get as _get
        from .config_spec import qsettings_store as _store
        store = _store()
        return lambda k, d=None: _get(k, settings=store)
    except Exception:  # noqa: BLE001 — no store: scheduled parity
        return None


def _production_qsettings_set():
    """The GUI's QSettings writer for the voice import, or None.

    Same rule as _production_qsettings_get: only with a live
    QApplication; without one the display prefs land in
    ``settings_skipped`` and the sentence names them. Never
    raises, and never writes a settings location it did not
    read from the running app."""
    try:
        from PySide6.QtWidgets import QApplication
        if QApplication.instance() is None:
            return None
        from .config_spec import qsettings_set as _set
        from .config_spec import qsettings_store as _store
        store = _store()
        return lambda k, v: _set(k, v, settings=store)
    except Exception:  # noqa: BLE001 — no store: skipped, named
        return None


def _tool_my_data(action=None, destination=None, bundle_path=None):
    """Funnel handler for my_data (Phase 18 §5e): "Export my
    data" / "Import my data" by voice. The passphrase is the
    stored backup passphrase — never a tool argument, never
    spoken aloud. A refusal is returned as its plain sentence
    (the tool result is what the user hears), never raised."""
    act = (action or "").strip().lower()
    if act == "export":
        try:
            report = export_my_data(
                destination,
                qsettings_get=_production_qsettings_get())
        except ValueError as exc:
            return str(exc)
        return report["sentence"]
    if act == "import":
        try:
            report = import_my_data(
                bundle_path,
                qsettings_set=_production_qsettings_set())
        except ValueError as exc:
            return str(exc)
        return report["sentence"]
    return ("Tell me whether to export or import your data — "
            "'export' writes a bundle, 'import' restores one.")


# The funnel-capability guard is applied at registration time
# (register() wraps bare handlers — see tools_registry_core);
# the module-level handler stays a plain function so the seams
# above remain directly testable.


def register_all(registry) -> None:
    """Register the my_data pack (Phase 18 §5e, D-EXP-1..4):
    my_data — "Export my data" / "Import my data" by voice, the
    no-account promise made runnable. One encrypted bundle
    (VYUKBK1, passphrase-required) holds settings, memories,
    milestones and the assistant DB — never a token, never a
    key, never the machine key (they live outside data/ and are
    never collected). Import verifies before it replaces, keeps
    the pre-restore folder as a dated backup, and applies the
    settings. Both actions are T2 (confirm-gated): export writes
    a file, import overwrites local state. The module owns its
    catalogue via register_all (same pattern as the other packs).

    Phase 16 (16f) adds the three backup-voice tools beside it:
    backup_run_status + backup_loss_check (reads — "did my backup
    run?", "did I lose anything?") and restore_deleted_file
    (T2 — Recycle Bin restore by name). The confirm-gated voice
    restore the plan asks for is my_data's import, not a second
    tool: it already picks the newest verified bundle, verifies
    first, snapshots the live data, and keeps .pre-restore
    copies — duplicating it would be a second voice path to the
    same restore.
    """
    registry.register(
        name="my_data",
        description=(
            "Export your data to one encrypted bundle, or import "
            "a bundle back — your memories, routines and settings "
            "with no account and no recovery flow, because your "
            "data is a folder. Export writes a bundle under your "
            "backups folder (or the destination you name); import "
            "restores a bundle (or the newest one) after verifying "
            "it, and keeps your previous data as a dated backup. "
            "Both need the backup passphrase you set in Settings "
            "(Advanced → Backup passphrase) — without one they "
            "refuse, and the passphrase is never spoken or typed "
            "as an argument. Nothing in the bundle is your Google "
            "sign-in or your keys. Use when the user asks to export "
            "or import their data, move to a new PC, or keep a copy "
            "of everything."),
        parameters={
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "description": (
                        "One of: 'export' (write an encrypted "
                        "bundle of your data) or 'import' (restore "
                        "a bundle, replacing current data after "
                        "verification)")},
                "destination": {
                    "type": "string",
                    "description": (
                        "With export, where to write the bundle "
                        "(if left out, the backups folder under "
                        "your data folder)")},
                "bundle_path": {
                    "type": "string",
                    "description": (
                        "With import, which bundle to restore (if "
                        "left out, the newest bundle in your "
                        "backups folder)")},
            },
            "required": ["action"],
        },
        handler=_tool_my_data,
    )
    registry.register(
        name="backup_run_status",
        description=(
            "Ask whether your backup ran — the last backup run, "
            "next due time, bundle size, and any failure. A "
            "failed run is named, never hidden. Use when the user "
            "asks 'did my backup run?' or wants the backup status. "
            "Reads only; it never writes a bundle."),
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=_tool_backup_run_status,
    )
    registry.register(
        name="backup_loss_check",
        description=(
            "Ask 'did I lose anything?' — verifies the newest "
            "backup bundle and checks every store it covers is "
            "present in your live data, naming exactly what is "
            "missing and what the recovery is. It never claims "
            "nothing is lost for a store the backup does not "
            "cover: your documents and photos are not in this "
            "backup (Windows File History covers those). Reads "
            "only; it never restores anything."),
        parameters={
            "type": "object",
            "properties": {},
            "required": [],
        },
        handler=_tool_backup_loss_check,
    )
    registry.register(
        name="restore_deleted_file",
        description=(
            "Get a deleted file back from the Windows Recycle Bin "
            "by name. Asks first (restoring moves the file back "
            "to its original path). If the file is not in the Bin "
            "— permanently deleted or the Bin was emptied — it "
            "says so plainly instead of running a fake recovery. "
            "Windows only. Use when the user asks to get a deleted "
            "file back."),
        parameters={
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": (
                        "The deleted file's name, as it was in "
                        "the Recycle Bin")},
            },
            "required": ["name"],
        },
        handler=_tool_restore_deleted_file,
    )


# --- Scheduler record -------------------------------------------------

def default_schedule_record(interval_seconds: int = DEFAULT_INTERVAL_SECONDS
                            ) -> dict:
    """A fresh scheduler record: never run, due immediately."""
    return {
        "interval_seconds": int(interval_seconds),
        "last_run": None,
        "next_due": None,  # None = due immediately (first run)
        "last_status": "never",
        "last_bundle": None,
        "last_failure": None,
        "total_runs": 0,
    }


def load_schedule_record(data_dir: str) -> dict:
    """Read the persisted scheduler record, or a fresh one."""
    path = os.path.join(data_dir, SCHEDULE_FILENAME)
    try:
        with open(path, "r", encoding="utf-8") as fh:
            record = json.load(fh)
        if not isinstance(record, dict):
            raise ValueError("record is not an object")
    except (OSError, ValueError):
        return default_schedule_record()
    merged = default_schedule_record(
        record.get("interval_seconds", DEFAULT_INTERVAL_SECONDS))
    merged.update({k: v for k, v in record.items() if k in merged})
    return merged


def save_schedule_record(data_dir: str, record: dict) -> str:
    """Persist the scheduler record; returns the path written."""
    path = os.path.join(data_dir, SCHEDULE_FILENAME)
    store_base.save_json_store(
        path, record, expect=dict, indent=2, sort_keys=True)
    return path


def is_due(record: dict, now: datetime) -> bool:
    """True when the schedule says a backup is due at ``now``.

    The record's ``next_due`` is always UTC-aware (``_parse_utc``
    stamps it), but the live RoutineScheduler calls this with
    its default ``now_fn`` — ``datetime.now()``, naive local
    time. Comparing naive >= aware raised TypeError on every
    tick once a ``next_due`` existed, so scheduled backups
    never ran after the first one (GAPS-30). A naive ``now``
    is read as local time and converted to UTC, which is what
    ``schedule_tick`` already does for its stamps.
    """
    nxt = _parse_utc(record.get("next_due"))
    if nxt is None:
        return True
    if now.tzinfo is None:
        now = now.astimezone(timezone.utc)
    return now >= nxt


def schedule_tick(record: dict, now: datetime, backup_fn) -> dict:
    """One pure schedule tick: due? -> run -> record.

    ``backup_fn`` is a zero-argument callable returning a creation
    report (see ``create_backup``) — the coordinator supplies the
    closure over its data dir, settings snapshot and bundle path.
    Not due -> ``{"ran": False, "record": record}`` with the record
    untouched. Due and successful -> the record advances
    (``last_run``/``next_due``/``last_bundle``/``last_status="ok"``,
    ``last_failure`` cleared). Due and failing -> the failure is
    RECORDED on the record (``last_status="failed"``,
    ``last_failure`` = {``at``, ``error``}) and returned — never
    swallowed, never raised past the tick.
    """
    if not is_due(record, now):
        return {"ran": False, "record": record}
    stamp = now.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        report = backup_fn()
    except Exception as exc:  # noqa: BLE001 — failure is the record
        record["last_status"] = "failed"
        record["last_failure"] = {"at": stamp, "error": str(exc)}
        record["total_runs"] = int(record.get("total_runs", 0)) + 1
        return {"ran": True, "ok": False, "record": record,
                "error": str(exc)}
    interval = int(record.get("interval_seconds",
                              DEFAULT_INTERVAL_SECONDS))
    nxt = now.astimezone(timezone.utc).timestamp() + interval
    record["last_run"] = stamp
    record["next_due"] = datetime.fromtimestamp(
        nxt, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    record["last_status"] = "ok"
    record["last_bundle"] = report.get("bundle") if isinstance(
        report, dict) else None
    record["last_failure"] = None
    record["total_runs"] = int(record.get("total_runs", 0)) + 1
    return {"ran": True, "ok": True, "record": record, "report": report}


def get_status(data_dir: str) -> dict:
    """The scheduler status a UI/doctor surface shows.

    Always includes ``last_failure`` (None when the last run
    succeeded) — a failed backup is reported here, never silent.
    """
    record = load_schedule_record(data_dir)
    return {
        "interval_seconds": record["interval_seconds"],
        "last_run": record["last_run"],
        "next_due": record["next_due"],
        "last_status": record["last_status"],
        "last_bundle": record["last_bundle"],
        "last_failure": record["last_failure"],
        "total_runs": record["total_runs"],
    }


# ----------------------------------------------------------------------
# Phase 16 (16f) — voice status, loss check, Recycle Bin restore.
# ----------------------------------------------------------------------

def backup_status_sentence(data_dir: str | None = None) -> str:
    """The spoken answer to "did my backup run?" — one
    get_status() read, no bundle touched. Quiet on success is the
    design (a weekly backup that announces itself is noise); a
    failed run is NOT quiet: the failure is named here and stays
    in get_status() until a run succeeds. Never raises."""
    from .profiles import effective_data_dir as _effective

    _DD = _effective()

    data_dir = str(data_dir or _DD)
    try:
        status = get_status(data_dir)
    except Exception as exc:  # noqa: BLE001 — status never breaks voice
        return "I couldn't read the backup status (%s)." % exc
    if not status.get("last_run"):
        return (
            "No backup has run yet — set a backup passphrase in "
            "Settings (Advanced → Backup passphrase) so the weekly "
            "backup can run. " + RETENTION_NOTE)
    parts = ["Your last backup ran %s" % status["last_run"]]
    if status.get("next_due"):
        parts.append("next due %s" % status["next_due"])
    bundle = status.get("last_bundle")
    if bundle:
        try:
            size = os.path.getsize(bundle)
        except OSError:
            size = None
        if size is not None:
            parts.append("bundle %s (%s)"
                         % (os.path.basename(bundle),
                            _human_backup_size(size)))
        else:
            parts.append("bundle %s (no longer on disk)"
                         % os.path.basename(bundle))
    failure = status.get("last_failure") or {}
    if status.get("last_status") == "failed" and failure:
        parts.append("but the last run failed — %s"
                     % failure.get("error", "unknown reason"))
    return (". ".join(parts) + ". " + RETENTION_NOTE)


def _human_backup_size(size: int) -> str:
    if size < 1024:
        return "%d bytes" % size
    if size < 1024 * 1024:
        return "%.1f KB" % (size / 1024.0)
    return "%.1f MB" % (size / (1024.0 * 1024.0))


def loss_check(data_dir: str | None = None) -> dict:
    """The "did I lose anything?" report (Phase 16 §6c D5): newest
    bundle verified + live stores present/absent + last backup
    status. Never claims "nothing lost" for a store it does not
    cover — uncovered stores are named as uncovered (R-16-5: the
    bundle holds VYUK's data, not the user's documents). Never
    raises; a check that cannot run says why."""
    from .profiles import effective_data_dir as _effective

    _DD = _effective()

    data_dir = str(data_dir or _DD)
    report: dict = {"present": [], "missing": [], "bundle": None,
                    "bundle_verified": None, "bundle_failure": None,
                    "last_run": None, "sentence": ""}
    try:
        status = get_status(data_dir)
    except Exception as exc:  # noqa: BLE001 — report, don't raise
        status = {}
        report["bundle_failure"] = "status unreadable: %s" % exc
    report["last_run"] = status.get("last_run")
    for entry_name, label in _LOSS_CHECK_STORES:
        if entry_name.endswith("/"):
            path = os.path.join(data_dir, entry_name)
            present = os.path.isdir(path) and bool(os.listdir(path))
        else:
            present = os.path.isfile(os.path.join(data_dir, entry_name))
        (report["present"] if present else report["missing"]).append(label)
    newest = _newest_bundle(data_dir)
    report["bundle"] = newest
    if newest is None:
        report["bundle_failure"] = "no bundle in the backups folder"
    else:
        passphrase = get_backup_passphrase(data_dir)
        if not passphrase:
            report["bundle_failure"] = (
                "no backup passphrase is set, so the newest bundle "
                "could not be verified")
        else:
            check = verify_bundle(newest, passphrase=passphrase)
            report["bundle_verified"] = bool(check.get("ok"))
            if not check.get("ok"):
                report["bundle_failure"] = _verify_failure_reason(check)
    bits: list[str] = []
    if report["bundle_verified"]:
        bits.append("your last backup (%s) is verified"
                    % os.path.basename(newest))
    elif report["bundle_failure"]:
        bits.append("your last backup could not be verified (%s)"
                    % report["bundle_failure"])
    if report["missing"]:
        bits.append("missing from your live data: %s"
                    % ", ".join(report["missing"]))
        bits.append("restore the newest bundle to bring back what "
                    "it covers; a folder the backup never covered "
                    "has to be re-indexed or re-taught")
    else:
        bits.append("everything the backup covers is present")
    bits.append("your documents and photos are not in this backup "
                "— Windows File History covers those, not VYUK")
    report["sentence"] = (
        ("Yes — " if report["missing"] or not report["bundle_verified"]
         else "Nothing is lost — ")
        + "; ".join(bits) + ".")
    return report


def loss_check_sentence(data_dir: str | None = None) -> str:
    """The spoken loss-check answer (loss_check, one line)."""
    return loss_check(data_dir)["sentence"]


# --- Recycle Bin restore (16f, D6) ----------------------------------
# The only honest recovery: the Bin. A file not in the Bin is gone
# if it was permanently deleted or the Bin was emptied — no fake
# undelete, no disk-carving tool, no "recovery software" download.
# The restore refuses to run while a Bin-empty is in progress, so
# the two can never race (the flag is set by
# core/desktop/control_plus_files.empty_recycle_bin around the
# SHEmptyRecycleBinW call; the funnel dispatches one tool at a
# time, so the flag covers the GUI-triggered empty too).

_recycle_bin_busy = False


def recycle_bin_busy() -> bool:
    """True while a Recycle Bin empty is in progress."""
    return _recycle_bin_busy


def recycle_bin_empty_started() -> None:
    global _recycle_bin_busy
    _recycle_bin_busy = True


def recycle_bin_empty_finished() -> None:
    global _recycle_bin_busy
    _recycle_bin_busy = False


def _default_recycle_shell():
    """The Windows Shell COM object, or None with the reason."""
    # M1 (Mac catch-up): the Recycle Bin is Windows-only — refuse
    # before even attempting the lazy win32com import, so the
    # darwin path is an explicit honest refusal, not an import
    # error dressed up as one.
    if sys.platform != "win32":
        return None, ("The Recycle Bin is a Windows feature — this "
                      "system is not Windows, so I can't look in the "
                      "Recycle Bin here.")
    try:
        import win32com.client  # noqa: PLC0415 — Windows-only, lazy
    except Exception as exc:  # noqa: BLE001 — no COM: honest refusal
        return None, ("I couldn't reach the Windows Shell to look "
                      "in the Recycle Bin (%s)" % exc)
    try:
        return win32com.client.Dispatch("Shell.Application"), None
    except Exception as exc:  # noqa: BLE001 — COM failed: honest refusal
        return None, ("I couldn't reach the Windows Shell to look "
                      "in the Recycle Bin (%s)" % exc)


def _recycle_bin_items(shell):
    """(items, error): the Recycle Bin's items from a Shell object
    (real COM or an injected test double with .Namespace(0xA))."""
    try:
        namespace = shell.Namespace(0xA)
    except Exception as exc:  # noqa: BLE001 — namespace unreadable
        return None, ("I couldn't open the Recycle Bin (%s)" % exc)
    try:
        return list(namespace.Items()), None
    except Exception as exc:  # noqa: BLE001 — items unreadable
        return None, ("I couldn't list the Recycle Bin (%s)" % exc)


def _restore_verb(item) -> str | None:
    """The restore verb name for one Bin item, or None. The verb
    is locale-dependent, so "restore" is tried first and any verb
    containing "restor" second; the default verb (no argument)
    is the last resort, handled by the caller."""
    try:
        verbs = list(item.Verbs())
    except Exception:  # noqa: BLE001 — no verb list: default verb
        return None
    names = []
    for verb in verbs:
        try:
            names.append(str(verb.Name or ""))
        except Exception:  # noqa: BLE001 — skip an unreadable verb
            continue
    for name in names:
        if name.strip().lower() == "restore":
            return name
    for name in names:
        if "restor" in name.strip().lower():
            return name
    return None


def restore_deleted_file(name: str, *, _shell=None) -> str:
    """Restore one file from the Recycle Bin by name (Phase 16
    §6c D6). Ambiguity asks; a file not in the Bin refuses
    honestly; the restore is verified at the original path
    before it is claimed. Never raises — every outcome is a
    plain sentence. ``_shell`` injects a test double; without
    it the real Windows Shell COM object is used, so this is a
    Windows-only path by construction."""
    wanted = (name or "").strip()
    if not wanted:
        return ("Tell me the file's name — 'get that deleted file "
                "back' needs a name to look for in the Recycle Bin.")
    if recycle_bin_busy():
        return ("The Recycle Bin is being emptied right now — I "
                "won't try to restore while that runs, or the file "
                "could vanish under me. Ask again in a moment.")
    if _shell is None and sys.platform != "win32":
        if sys.platform == "darwin":
            # No Trash restore is implemented: a file in the macOS
            # Trash has no reliable record of its original path
            # once moved, so the honest answer points at Put Back
            # instead of pretending to restore it.
            return ("There's no Windows Recycle Bin on this Mac — "
                    "deleted files go to the Trash. I can't restore "
                    "from the Trash myself; open the Trash, find the "
                    "file, and choose Put Back to return it to where "
                    "it was.")
        return ("The Recycle Bin is a Windows feature — this "
                "system is not Windows, so I can't restore deleted "
                "files here.")
    shell, error = (_shell, None) if _shell is not None else (
        _default_recycle_shell())
    if error is not None:
        return error
    items, error = _recycle_bin_items(shell)
    if error is not None:
        return error
    exact = [it for it in items
             if str(getattr(it, "Name", "") or "").strip().lower()
             == wanted.lower()]
    matches = exact or [
        it for it in items
        if wanted.lower() in str(getattr(it, "Name", "") or "").lower()]
    if not matches:
        return ("I couldn't find '%s' in the Recycle Bin — if it "
                "was permanently deleted or the Bin was emptied, I "
                "can't get it back." % wanted)
    if len(matches) > 1:
        listed = "; ".join(
            "%s (was in %s)" % (
                getattr(it, "Name", "?"),
                os.path.dirname(str(getattr(it, "Path", "") or "")) or "?")
            for it in matches[:5])
        return ("There are %d files in the Recycle Bin matching "
                "'%s': %s. Tell me which one — the full name, or "
                "where it was." % (len(matches), wanted, listed))
    item = matches[0]
    original = str(getattr(item, "Path", "") or "")
    try:
        verb = _restore_verb(item)
        if verb is not None:
            item.InvokeVerb(verb)
        else:
            item.InvokeVerb()
    except Exception as exc:  # noqa: BLE001 — restore failed: say so
        return ("I found '%s' in the Recycle Bin but couldn't "
                "restore it (%s)." % (wanted, exc))
    if original and os.path.isfile(original):
        return ("Restored '%s' to %s."
                % (getattr(item, "Name", wanted), original))
    if original:
        return ("I asked the Recycle Bin to restore '%s', but it "
                "is not at %s yet — check the Recycle Bin; the "
                "restore may still be running." % (wanted, original))
    return ("I asked the Recycle Bin to restore '%s' — I couldn't "
            "verify where it landed, so check the Recycle Bin."
            % wanted)


# --- Funnel handlers (16f) -------------------------------------------

def _tool_backup_run_status() -> str:
    """Funnel handler for backup_run_status (Phase 16, 16f): "Did my
    backup run?" — one status read, never a bundle write."""
    return backup_status_sentence()


def _tool_backup_loss_check() -> str:
    """Funnel handler for backup_loss_check (Phase 16, 16f): "Did
    I lose anything?" — verify + presence check, spoken."""
    return loss_check_sentence()


def _tool_restore_deleted_file(name: str = "") -> str:
    """Funnel handler for restore_deleted_file (Phase 16, 16f):
    "Get that deleted file back" — Recycle Bin restore by name."""
    return restore_deleted_file(name)


# --- Retention ----------------------------------------------------------

def list_backups(backup_dir: str) -> list[dict]:
    """Bundles in ``backup_dir``, newest first, with sizes.

    Loophole batch 3 (#10): both ``.vyukbak`` (encrypted, the
    current format) and legacy ``.zip`` (plain, written before
    encryption) are listed; a legacy entry carries
    ``legacy: True`` and ``encrypted: False`` — it cannot be
    verified or restored, only replaced by a new encrypted
    backup. Encrypted entries carry ``legacy: False`` and
    ``encrypted: True``."""
    if not os.path.isdir(backup_dir):
        return []
    out = []
    for name in sorted(os.listdir(backup_dir)):
        if not (name.endswith(BUNDLE_SUFFIX)
                or name.endswith(LEGACY_SUFFIX)):
            continue
        path = os.path.join(backup_dir, name)
        if not os.path.isfile(path):
            continue
        legacy = name.endswith(LEGACY_SUFFIX)
        out.append({"path": path, "name": name,
                    "size_bytes": os.path.getsize(path),
                    "mtime": os.path.getmtime(path),
                    "legacy": legacy, "encrypted": not legacy})
    out.sort(key=lambda item: (item["mtime"], item["name"]), reverse=True)
    return out


def prune_backups(backup_dir: str, max_count: int, max_bytes: int) -> dict:
    """Prune oldest-first until count AND bytes bounds both hold.

    The newest bundle is NEVER pruned, even if it alone exceeds
    ``max_bytes`` — at least one bundle always survives. Returns
    {"pruned": [paths], "kept": [paths], "kept_bytes": int}.
    ``max_count`` < 1 is treated as 1 (the newest survives);
    ``max_bytes`` < 0 is treated as 0 (still keeps the newest).
    """
    bundles = list_backups(backup_dir)
    if not bundles:
        return {"pruned": [], "kept": [], "kept_bytes": 0}
    max_count = max(1, int(max_count))
    max_bytes = max(0, int(max_bytes))
    kept = bundles[:]  # newest first
    pruned: list[str] = []
    while len(kept) > max_count and len(kept) > 1:
        pruned.append(kept.pop()["path"])
    total = sum(item["size_bytes"] for item in kept)
    while total > max_bytes and len(kept) > 1:
        victim = kept.pop()
        total -= victim["size_bytes"]
        pruned.append(victim["path"])
    for path in pruned:
        try:
            os.remove(path)
        except OSError:
            pass  # a failed delete stays listed as kept below
    actually_pruned = [p for p in pruned if not os.path.exists(p)]
    kept_paths = [item["path"] for item in kept]
    kept_paths.extend(p for p in pruned if os.path.exists(p))
    return {"pruned": actually_pruned, "kept": kept_paths,
            "kept_bytes": sum(os.path.getsize(p) for p in kept_paths
                              if os.path.exists(p))}
