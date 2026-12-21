"""R9-3 whoosh PORT: a persistent, ranked whole-disk content index.

The gap it closes: VYUK's only content search was the unindexed
600-file substring grep (`search_file_contents`,
core/skills_system2_processes.py:113 — os.walk, `_SEARCH_FILE_CAP =
600`, walk order, no ranking) and `find_files`
(core/skills_plus_apps_files.py:547 — name patterns only, also an
unindexed os.walk). The tree's only FTS is memory-only: the knowledge
store's `documents_fts` (core/memory/knowledge.py:217) and the
resilience pack's `docs_fts` index knowledge documents, never the
user's disk files. There was no persistent, ranked "find the file
that says X" anywhere in the tree.

Why a PORT, not an adoption of whoosh (mchaput/whoosh 2.7.4,
BSD-2-Clause, 458 KB wheel, zero dependencies — the wheel's own
METADATA has an empty Requires list, verified from the downloaded
wheel in the lab): the tree already has the engine. sqlite3 FTS5 is
stdlib, it is proven in-tree twice (the two indexes above), its
bm25() is real BM25 ranking, and it is maintained — while whoosh
has had no push since 2024-01-03. Adopting a stalled upstream for
a job the stdlib already does would repeat the fastembed mistake
(R8-1). Whoosh's licence was read from the repo LICENSE.txt
(BSD-2-Clause, Copyright 2011 Matt Chaput); nothing is adopted,
so no THIRD_PARTY row is owed.

Design (all three constraints from the brief):
- SCOPE IS USER-CHOSEN ROOTS, OPT-IN. Nothing is indexed until
  the user names folders. No auto-indexing, no whole-disk sweep,
  no background watcher. The roots are remembered in
  data/disk_index_roots.json (paths only) so a later index run can
  refresh them without being told again.
- REBUILDABLE AND REFRESHABLE. Indexing is incremental by default
  (a file is re-read only when its mtime or size changed) and a
  full rebuild is one flag away. Files that vanished since the
  last index are removed from the index on the next run, and a
  search never returns a dead path without saying so: every hit
  is checked against the disk and dead hits are dropped with a
  count in the result.
- RESULTS RANK. The search is FTS5 MATCH ordered by bm25(), with
  an FTS5 snippet per hit — not a grep in a trench coat.

The index lives in data/disk_index.sqlite3 (the tree's own data
dir, never sent anywhere, no network): a `files` table (path,
name, content, mtime, size, indexed_at) plus an external-content
FTS5 table `files_fts` over name + content, the same shape as the
knowledge store's documents_fts (content='files',
content_rowid='id'). Re-indexing a changed file is DELETE then
INSERT on both tables — FTS5 has no UPSERT-friendly unique key
(the resilience pack says so at core/resilience/resilience_offline.py:86).

What is indexed: plain-text files only, the same default extension
set as search_file_contents (.txt .md .py .log .json .csv .ini),
files up to 2 MB, binary files skipped (NUL byte in the first
4 KB, the same test search_file_contents uses). The index DB
itself and the roots file are never indexed. Folders find_files
already skips (.git, node_modules, __pycache__, .venv, AppData,
...) are skipped here too, using its own _FIND_SKIP_DIRS.

If this Python's sqlite3 has no FTS5, every tool refuses honestly
instead of pretending — the probe is the same one knowledge.py
uses (fts5_available, core/memory/knowledge.py:69).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
from functools import wraps
from pathlib import Path

from . import store_base
from .config import DATA_DIR
from .skills_plus_apps_files import _FIND_EXPLICIT_MAX_DEPTH, _FIND_SKIP_DIRS

_INDEX_FILENAME = "disk_index.sqlite3"
_ROOTS_FILENAME = "disk_index_roots.json"
INDEX_OPERATION_LOCK = threading.RLock()


def _serialize_index_operation(function):
    @wraps(function)
    def wrapped(*args, **kwargs):
        with INDEX_OPERATION_LOCK:
            return function(*args, **kwargs)
    return wrapped

# Same defaults as search_file_contents (skills_system2_processes.py).
_INDEX_EXTS = {".txt", ".md", ".py", ".log", ".json", ".csv", ".ini"}
_INDEX_SIZE_CAP = 2 * 1024 * 1024  # skip files larger than 2 MB
_INDEX_PROBE_BYTES = 4096


def _is_protected(path) -> bool:
    from .funnel.tools_gate_paths import _is_protected_path

    return _is_protected_path(str(path))


def _index_db_path() -> Path:
    # Phase 15 (15.5): a per-profile data dir override. When the
    # app selects the active profile at startup, the index (and
    # roots) live under that profile's root — same schema, new
    # path — so one profile's index never sees another's rows.
    # None means the single DATA_DIR (the pre-profile behaviour).
    if _DATA_DIR_OVERRIDE is not None:
        return Path(_DATA_DIR_OVERRIDE) / _INDEX_FILENAME
    return Path(DATA_DIR) / _INDEX_FILENAME


def _roots_path() -> Path:
    if _DATA_DIR_OVERRIDE is not None:
        return Path(_DATA_DIR_OVERRIDE) / _ROOTS_FILENAME
    return Path(DATA_DIR) / _ROOTS_FILENAME


_DATA_DIR_OVERRIDE = None


def set_data_dir(path) -> None:
    """Point the index (and roots) at a per-profile data dir, or
    pass None to go back to DATA_DIR. Phase 15 (15.5) seam: the
    app boot path calls this with the active profile's root."""
    global _DATA_DIR_OVERRIDE
    _DATA_DIR_OVERRIDE = None if path is None else str(path)


_FTS5_AVAILABLE = None


def fts5_available() -> bool:
    """True when this Python's sqlite3 offers FTS5 (knowledge.py:69)."""
    global _FTS5_AVAILABLE
    if _FTS5_AVAILABLE is None:
        from .memory.knowledge import fts5_available as _probe

        _FTS5_AVAILABLE = bool(_probe())
    return _FTS5_AVAILABLE


def _connect() -> sqlite3.Connection:
    path = _index_db_path()
    try:
        if path.is_file() and path.stat().st_size > 0:
            with open(path, "rb") as handle:
                header = handle.read(16)
            if header != b"SQLite format 3\x00":
                aside = path.with_name(
                    path.name + f".corrupt-{int(time.time())}")
                os.replace(path, aside)
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    return store_base.connect(
        str(path), pragmas=("PRAGMA journal_mode=WAL",))


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute("""
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY,
            path TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            content TEXT NOT NULL DEFAULT '',
            mtime REAL NOT NULL,
            size INTEGER NOT NULL,
            indexed_at REAL NOT NULL
        )
    """)
    columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(files)").fetchall()}
    if "ctime" not in columns:
        conn.execute("ALTER TABLE files ADD COLUMN ctime REAL")
    if "ino" not in columns:
        conn.execute("ALTER TABLE files ADD COLUMN ino INTEGER")
    conn.execute("""
        CREATE VIRTUAL TABLE IF NOT EXISTS files_fts
        USING fts5(name, content, content='files', content_rowid='id')
    """)
    # Phase 15 (15.4) Tier 1 — photo metadata. One row per photo:
    # filename, EXIF date/time (+ its source: exif/mtime/none),
    # coarse GPS location, mtime/size for the incremental skip,
    # and caption_status — the Tier 2 slot Phase 17 fills
    # ("none" | "pending" | "done"). The photo_captions table is
    # the reserved slot itself: created empty here, filled only
    # by Phase 17's local captioner. No captioner, no image
    # embedder, no cloud call is built in this phase.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS photos (
            id INTEGER PRIMARY KEY,
            path TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            taken_at REAL,
            taken_source TEXT NOT NULL DEFAULT 'none',
            gps_lat REAL,
            gps_lon REAL,
            location TEXT NOT NULL DEFAULT '',
            mtime REAL NOT NULL,
            size INTEGER NOT NULL,
            caption_status TEXT NOT NULL DEFAULT 'none',
            indexed_at REAL NOT NULL
        )
    """)
    photo_columns = {row[1] for row in conn.execute(
        "PRAGMA table_info(photos)").fetchall()}
    if "ctime" not in photo_columns:
        conn.execute("ALTER TABLE photos ADD COLUMN ctime REAL")
    if "ino" not in photo_columns:
        conn.execute("ALTER TABLE photos ADD COLUMN ino INTEGER")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS index_meta (
            key TEXT PRIMARY KEY,
            value REAL NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS photo_captions (
            photo_path TEXT NOT NULL PRIMARY KEY,
            caption TEXT NOT NULL DEFAULT '',
            content_hash TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL
        )
    """)
    conn.commit()


def _record_refresh(conn, key):
    conn.execute(
        "INSERT INTO index_meta (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, time.time()))
    conn.commit()


def _last_refresh(conn, key, fallback_query):
    import math

    def _sane(value):
        if isinstance(value, bool):
            return None
        try:
            stamp = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        if not math.isfinite(stamp) or stamp <= 0 \
                or stamp > time.time() + 300:
            return None
        return stamp

    row = conn.execute(
        "SELECT value FROM index_meta WHERE key = ?",
        (key,)).fetchone()
    if row is not None:
        stamp = _sane(row[0])
        if stamp is not None:
            return stamp
    return _sane(conn.execute(fallback_query).fetchone()[0])


def _roots_state():
    path = _roots_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return [], False
    except (OSError, ValueError):
        return [], True
    if not isinstance(raw, list):
        return [], True
    if any(not isinstance(p, str) or not p.strip() for p in raw):
        return [], True
    return list(raw), False


def _load_roots() -> list[str]:
    return _roots_state()[0]


def _resolved_key(path) -> str:
    try:
        return str(Path(str(path)).expanduser().resolve()).casefold()
    except (OSError, RuntimeError):
        return os.path.normpath(str(path)).casefold()


def _canonical_roots(remembered, wanted):
    good = []
    bad = []
    aliases = []
    seen_keys = set()
    for root in list(remembered) + list(wanted):
        base = Path(root).expanduser()
        if not base.is_dir():
            if root not in bad:
                bad.append(root)
            continue
        key = _resolved_key(base)
        if key in seen_keys:
            if str(base) not in aliases:
                aliases.append(str(base))
            continue
        seen_keys.add(key)
        good.append(base)
    return good, bad, aliases


def _under_prefixes(path, prefixes) -> bool:
    return any(path == prefix
               or path.startswith(prefix + os.sep)
               for prefix in prefixes)


def _fingerprint_match(stored_ctime, stored_ino, stat,
                       ctime_tolerance=0.0) -> bool:
    if stored_ctime is not None and abs(
            stored_ctime - stat.st_ctime) > ctime_tolerance:
        return False
    if stored_ino and stat.st_ino and stored_ino != stat.st_ino:
        return False
    return True


def _save_roots(roots: list[str]) -> None:
    store_base.save_json_store(
        _roots_path(), sorted(set(roots)), expect=list, indent=2)


def _delete_indexed_paths(predicate: str, params: tuple) -> int:
    """Delete matching files and their external-content FTS rows."""
    db_path = _index_db_path()
    if not db_path.exists():
        return 0
    conn = _connect()
    try:
        _ensure_schema(conn)
        with conn:
            count = int(conn.execute(
                f"SELECT COUNT(*) FROM files WHERE {predicate}",
                params).fetchone()[0])
            if count:
                conn.execute(
                    "DELETE FROM files_fts WHERE rowid IN "
                    "(SELECT id FROM files WHERE " + predicate + ")",
                    params)
                conn.execute(
                    f"DELETE FROM files WHERE {predicate}", params)
        return count
    finally:
        conn.close()



def _root_removal(root):
    root = os.path.normpath(str(root))
    root_key = _resolved_key(root)
    spellings = [root]
    kept = []
    for remembered in _load_roots():
        key = _resolved_key(remembered)
        if key == root_key or key.startswith(root_key + os.sep):
            if remembered not in spellings:
                spellings.append(remembered)
        else:
            kept.append(remembered)
    return root, spellings, kept


def remove_file(path: str) -> int:
    """Remove one path from the persistent keyword index."""
    with INDEX_OPERATION_LOCK:
        return _delete_indexed_paths(
            "path = ?", (os.path.normpath(str(path)),))


def remove_root(root: str) -> bool:
    """Forget a folder from the roots and both persistent indexes."""
    with INDEX_OPERATION_LOCK:
        root, spellings, kept = _root_removal(root)
        for spelling in spellings:
            prefix = (spelling if spelling.endswith(os.sep)
                      else spelling + os.sep)
            _delete_indexed_paths(
                "path = ? OR substr(path, 1, ?) = ?",
                (spelling, len(prefix), prefix))
        roots = _load_roots()
        if len(kept) == len(roots):
            return False
        _save_roots(kept)
        return True


def remove_photo_root(root: str) -> int:
    """Forget a folder's photos from the photo index (W-33).

    remove_root drops file rows only; the photos table needs its
    own delete, or a revoked share keeps answering photo finds.
    Returns the number of photo rows dropped. Also drops the
    folder from the remembered roots, like remove_root.
    """
    with INDEX_OPERATION_LOCK:
        root, spellings, kept = _root_removal(root)
        db_path = _index_db_path()
        dropped = 0
        if db_path.exists():
            conn = _connect()
            try:
                _ensure_schema(conn)
                with conn:
                    for spelling in spellings:
                        prefix = (spelling
                                  if spelling.endswith(os.sep)
                                  else spelling + os.sep)
                        dropped += int(conn.execute(
                            "SELECT COUNT(*) FROM photos WHERE "
                            "path = ? OR substr(path, 1, ?) = ?",
                            (spelling, len(prefix),
                             prefix)).fetchone()[0])
                        conn.execute(
                            "DELETE FROM photos WHERE "
                            "path = ? OR substr(path, 1, ?) = ?",
                            (spelling, len(prefix), prefix))
                        conn.execute(
                            "DELETE FROM photo_captions WHERE "
                            "photo_path = ? OR "
                            "substr(photo_path, 1, ?) = ?",
                            (spelling, len(prefix), prefix))
            finally:
                conn.close()
        roots = _load_roots()
        if len(kept) != len(roots):
            _save_roots(kept)
        return dropped


def _decode_text_bytes(raw: bytes):
    if raw.startswith(b"\xff\xfe\x00\x00") \
            or raw.startswith(b"\x00\x00\xfe\xff"):
        text = raw.decode("utf-32", errors="replace")
        return None if "\x00" in text[:_INDEX_PROBE_BYTES] else text
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        text = raw.decode("utf-16", errors="replace")
        return None if "\x00" in text[:_INDEX_PROBE_BYTES] else text
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    raw = re.sub(rb"\x1b\[[0-9;?]*[ -/]*[@-~]", b"", raw)
    raw = re.sub(rb"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", b"", raw)
    probe = raw[:_INDEX_PROBE_BYTES]
    if b"\x00" in probe:
        sample = probe[:len(probe) - len(probe) % 2]
        pairs = len(sample) // 2
        if pairs >= 4:
            odd_nuls = sample[1::2].count(0)
            even_nuls = sample[0::2].count(0)
            for encoding, hits, misses in (
                    ("utf-16-le", odd_nuls, even_nuls),
                    ("utf-16-be", even_nuls, odd_nuls)):
                if hits >= 4 and hits > pairs * 0.3 \
                        and misses <= pairs * 0.02:
                    text = raw.decode(encoding, errors="replace")
                    if "\x00" not in text[:_INDEX_PROBE_BYTES]:
                        return text
        return None
    controls = sum(1 for byte in probe
                   if byte < 32 and byte not in (9, 10, 12, 13))
    if probe and controls > len(probe) * 0.05:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def _readable_text_reason(path: Path):
    try:
        if path.stat().st_size > _INDEX_SIZE_CAP:
            return None, "too_large"
        with open(path, "rb") as fh:
            raw = fh.read(_INDEX_SIZE_CAP + 1)
    except FileNotFoundError:
        return None, "vanished"
    except OSError:
        return None, "unreadable"
    if len(raw) > _INDEX_SIZE_CAP:
        return None, "too_large"
    text = _decode_text_bytes(raw)
    if text is None:
        return None, "binary"
    return text, ""


def _readable_text(path: Path) -> str | None:
    """File text, or None with the reason it was skipped (binary/large)."""
    return _readable_text_reason(path)[0]


def _parse_folders(folders: str) -> list[str]:
    out: list[str] = []
    for part in (folders or "").split(","):
        part = part.strip()
        if part:
            out.append(part)
    return out


def _coerce_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return False


def _valid_limit(value, default, cap=50):
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return max(1, min(value, cap))


def _clean_echo(value, cap=120):
    text = "".join(
        ch for ch in str(value)
        if ch not in "\u200b\u200c\u200d\u200e\u200f\ufeff"
        and not "\u202a" <= ch <= "\u202e"
        and not "\u2066" <= ch <= "\u2069"
        and (ch >= " " or ch in "\t\n\r")
        and not "\x7f" <= ch <= "\x9f")
    text = " ".join(text.split())
    if len(text) > cap:
        text = text[:cap - 3] + "..."
    return text


def _live_file(path):
    candidate = Path(path)
    return candidate.is_file() and not candidate.is_symlink()


def _fts5_query(query: str) -> str | None:
    """The strict FTS5 MATCH for a natural query, or None when
    it has no searchable words. One builder for every search
    surface lives in core/memory/knowledge.py: stopwords
    dropped, morphological variants grouped, operators in the
    user's text quoted as data."""
    from .memory.knowledge import _fts_queries

    strict, _partial = _fts_queries(query)
    return strict


def _fts5_queries(query: str):
    from .memory.knowledge import _fts_queries

    return _fts_queries(query)


def _format_when(ts: float) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    except (OverflowError, OSError, ValueError):
        return "unknown"


@_serialize_index_operation
def index_files(folders: str = "", rebuild: bool = False,
                knowledge_db_path=None) -> str:
    """Index the given folders (comma-separated) into the local FTS5 index.

    Incremental by default: a file is re-read only when its mtime or
    size changed since the last index run. Pass rebuild=true for a
    full re-index. The folders are remembered as the index roots, so
    a later run with no folders refreshes them.

    Darwin D1: the same walk also feeds the document memory — every
    text, Office and PDF file is written to the KnowledgeStore as
    chunked passages (core/document_memory.py), so the folder is
    searchable by meaning and listed on the Memory page. Images are
    skipped with a named reason (OCR held). A bounded embed pass
    (50 passages) runs at the end when the embedding model is
    present; with no model the summary says so.

    B-M10: `knowledge_db_path` threads through to the document-memory
    bridge (reset/sync/purge + the embed pass), so a caller
    that passes a temp/test knowledge DB indexes THAT DB —
    never silently the production one.
    """
    # Darwin D1: the bridge lives in document_memory; imported here
    # (not at module level) so neither module owns the other at
    # import time.
    from .document_memory import (DOCUMENT_EXTS, purge_file,
                                  purge_vanished,
                                  reset_document_store, sync_file)
    from .memory.knowledge import KnowledgeStore
    if not fts5_available():
        return ("I can't build the search index on this machine — "
                "this Python's SQLite has no FTS5, so there is no "
                "ranked index to build. The live scan "
                "(search_file_contents) still works.")
    if folders is not None and not isinstance(folders, str):
        return ("The folders to index must be given as text - "
                "nothing was indexed.")
    wanted = _parse_folders(folders)
    remembered, roots_corrupt = _roots_state()
    if roots_corrupt and not wanted:
        return ("The remembered index folders file is damaged, so "
                "I don't know which folders to refresh - the "
                "existing index is untouched. Name a folder to "
                "index and I will remember it again.")
    good, bad, aliases = _canonical_roots(remembered, wanted)
    roots = [str(b) for b in good] + bad
    if not roots:
        return ("Tell me which folder to index, e.g. index_files with "
                "folders='C:\\Users\\you\\Documents'. Nothing is indexed "
                "until you choose the folders.")
    if not good:
        if bad:
            return ("Couldn't index — these don't exist as folders "
                    "here: " + ", ".join(bad))
        return "Nothing to index — no usable folder was given."
    sweep_prefixes = [str(b) for b in good] + aliases
    db_path = _index_db_path()
    rebuild = _coerce_bool(rebuild)
    conn = _connect()
    try:
        _ensure_schema(conn)
        before_total = conn.execute(
            "SELECT COUNT(*) FROM files"
        ).fetchone()[0]
        if rebuild:
            conn.execute("DELETE FROM files_fts")
            conn.execute("DELETE FROM files")
            conn.commit()
            before_total = 0
            # Darwin D1: a rebuild re-syncs every document too.
            reset_document_store(db_path=knowledge_db_path)
        indexed_roots_before = 0
        for (old_path,) in conn.execute(
            "SELECT path FROM files"
        ).fetchall():
            if _under_prefixes(old_path, sweep_prefixes):
                indexed_roots_before += 1
        new = updated = unchanged = removed = skipped = 0
        skipped_protected = 0
        skipped_link = 0
        skipped_unreadable = skipped_changing = 0
        kept_existing = 0
        depth_pruned = linked_dirs = 0
        counted: set[str] = set()
        # Darwin D1: the bridge counters ride alongside the FTS
        # ones; doc_skip_reasons names WHY files were skipped
        # (images held for OCR, oversize, …).
        doc_new = doc_updated = doc_unchanged = 0
        doc_removed = doc_skipped = 0
        doc_skip_reasons: dict[str, int] = {}
        seen: set[str] = set()

        def _tally_doc(outcome):
            """Fold one bridge outcome into the D1 counters."""
            nonlocal doc_new, doc_updated, doc_unchanged
            nonlocal doc_removed, doc_skipped
            status = outcome.get("status")
            if status == "new":
                doc_new += 1
            elif status == "updated":
                doc_updated += 1
            elif status == "unchanged":
                doc_unchanged += 1
            elif status == "skipped":
                doc_skipped += 1
                reason = str(outcome.get("reason") or "skipped")
                doc_skip_reasons[reason] = (
                    doc_skip_reasons.get(reason, 0) + 1)
                if outcome.get("removed"):
                    doc_removed += 1
        now = time.time()
        for base in good:
            visited_dirs = set()
            try:
                base_stat = base.stat()
                visited_dirs.add((base_stat.st_dev, base_stat.st_ino))
            except OSError:
                pass
            for dirpath, dirnames, filenames in os.walk(base):
                depth = len(Path(dirpath).relative_to(base).parts)
                kept_dirs = []
                for dirname in sorted(dirnames):
                    if dirname in _FIND_SKIP_DIRS:
                        continue
                    child = Path(dirpath) / dirname
                    if _is_protected(child):
                        skipped_protected += 1
                        continue
                    if child.is_symlink():
                        continue
                    try:
                        child_stat = child.stat()
                    except OSError:
                        continue
                    identity = (child_stat.st_dev, child_stat.st_ino)
                    if identity in visited_dirs:
                        linked_dirs += 1
                        continue
                    visited_dirs.add(identity)
                    kept_dirs.append(dirname)
                if depth >= _FIND_EXPLICIT_MAX_DEPTH:
                    depth_pruned += len(kept_dirs)
                    kept_dirs = []
                dirnames[:] = kept_dirs
                for fname in sorted(filenames):
                    fpath = Path(dirpath) / fname
                    fkey = str(fpath)
                    if fkey == str(db_path) or fkey == str(_roots_path()):
                        continue
                    suffix = fpath.suffix.lower()
                    is_text = suffix in _INDEX_EXTS
                    # Darwin D1: Office / PDF / image files are not
                    # FTS rows, but they ARE document-memory files —
                    # the bridge extracts them (or skips them with a
                    # named reason).
                    is_doc = suffix in DOCUMENT_EXTS
                    if not is_text and not is_doc:
                        continue
                    if _is_protected(fpath):
                        skipped_protected += 1
                        continue
                    # B-L11(e): symlinked FILES are skipped, never
                    # followed — content from outside the
                    # user-chosen roots must not land in the index
                    # (or the document memory) via a link. (os.walk
                    # with followlinks=False already never descends
                    # into symlinked DIRECTORIES.)
                    if fpath.is_symlink():
                        skipped_link += 1
                        continue
                    if fkey in counted:
                        seen.add(fkey)
                        continue
                    counted.add(fkey)
                    try:
                        stat = fpath.stat()
                    except OSError:
                        if os.path.lexists(fpath):
                            seen.add(fkey)
                            skipped_unreadable += 1
                            if is_text and conn.execute(
                                    "SELECT 1 FROM files "
                                    "WHERE path = ?",
                                    (fkey,)).fetchone():
                                kept_existing += 1
                        else:
                            skipped += 1
                        continue
                    seen.add(fkey)
                    if not is_text:
                        _tally_doc(sync_file(fpath, stat=stat, db_path=knowledge_db_path))
                        continue
                    row = conn.execute(
                        "SELECT id, mtime, size, ctime, ino "
                        "FROM files WHERE path = ?",
                        (fkey,),
                    ).fetchone()
                    if (
                        row is not None
                        and row[1] == stat.st_mtime
                        and row[2] == stat.st_size
                        and _fingerprint_match(row[3], row[4], stat)
                    ):
                        if row[3] is None or row[4] is None:
                            conn.execute(
                                "UPDATE files SET ctime = ?, "
                                "ino = ? WHERE id = ?",
                                (stat.st_ctime, stat.st_ino, row[0]))
                        unchanged += 1
                        # The FTS row is unchanged — but the bridge
                        # state may predate D1, so it still syncs
                        # (its own mtime/size check skips the work
                        # when the file is already stored).
                        _tally_doc(sync_file(fpath, stat=stat, db_path=knowledge_db_path))
                        continue
                    text = None
                    reason = "changing"
                    for _attempt in range(2):
                        text, reason = _readable_text_reason(fpath)
                        if text is None:
                            break
                        try:
                            post = fpath.stat()
                        except OSError:
                            text, reason = None, "vanished"
                            break
                        if (post.st_mtime == stat.st_mtime
                                and post.st_size == stat.st_size
                                and post.st_ctime == stat.st_ctime
                                and post.st_ino == stat.st_ino):
                            break
                        stat = post
                        text = None
                        reason = "changing"
                    if text is None and reason in (
                            "unreadable", "changing"):
                        if reason == "unreadable":
                            skipped_unreadable += 1
                            _tally_doc(sync_file(
                                fpath, stat=stat,
                                db_path=knowledge_db_path))
                        else:
                            skipped_changing += 1
                        if row is not None:
                            kept_existing += 1
                        continue
                    if text is None:
                        skipped += 1
                        if row is not None:
                            # Was indexed, now unreadable (binary or
                            # too large): the stale entry leaves the
                            # index rather than lying about content
                            # that is no longer there.
                            conn.execute(
                                "DELETE FROM files_fts WHERE rowid = ?",
                                (row[0],),
                            )
                            conn.execute(
                                "DELETE FROM files WHERE id = ?", (row[0],)
                            )
                            removed += 1
                        # The bridge drops the stale passages too.
                        doc_removed += purge_file(fpath, db_path=knowledge_db_path)["files"]
                        continue
                    if row is not None:
                        conn.execute(
                            "DELETE FROM files_fts WHERE rowid = ?",
                            (row[0],),
                        )
                        conn.execute(
                            "UPDATE files SET name = ?, content = ?, "
                            "mtime = ?, size = ?, indexed_at = ?, "
                            "ctime = ?, ino = ? "
                            "WHERE id = ?",
                            (fname, text, stat.st_mtime, stat.st_size,
                             now, stat.st_ctime, stat.st_ino,
                             row[0]),
                        )
                        conn.execute(
                            "INSERT INTO files_fts (rowid, name, content) "
                            "VALUES (?, ?, ?)",
                            (row[0], fname, text),
                        )
                        updated += 1
                    else:
                        cursor = conn.execute(
                            "INSERT INTO files (path, name, content, "
                            "mtime, size, indexed_at, ctime, ino) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (fkey, fname, text, stat.st_mtime,
                             stat.st_size, now, stat.st_ctime,
                             stat.st_ino),
                        )
                        conn.execute(
                            "INSERT INTO files_fts (rowid, name, content) "
                            "VALUES (?, ?, ?)",
                            (cursor.lastrowid, fname, text),
                        )
                        new += 1
                    # The FTS text is already read — hand it to the
                    # bridge so it does not re-read the file.
                    _tally_doc(sync_file(fpath, stat=stat, text=text,
                                   db_path=knowledge_db_path))
        # Files that vanished since the last index leave the index.
        for (old_path,) in conn.execute("SELECT path FROM files").fetchall():
            if old_path not in seen and _under_prefixes(
                    old_path, sweep_prefixes):
                row = conn.execute(
                    "SELECT id FROM files WHERE path = ?", (old_path,)
                ).fetchone()
                if row is not None:
                    conn.execute(
                        "DELETE FROM files_fts WHERE rowid = ?", (row[0],)
                    )
                conn.execute("DELETE FROM files WHERE path = ?", (old_path,))
                removed += 1
                # Darwin D1: the vanished file's passages leave
                # the document memory too.
                doc_removed += purge_file(old_path, db_path=knowledge_db_path)["files"]
        conn.commit()
        # Darwin D1: bridge states the walk never saw (Office /
        # PDF files have no FTS row to vanish from) are purged
        # here, by the same seen set.
        vanished = purge_vanished(seen, sweep_prefixes, db_path=knowledge_db_path)
        doc_removed += vanished["files"]
        # A4-filestat: the count is re-read before the success line
        # names any number — a write that did not land is reported
        # as a failure, never claimed. Expected: files outside the
        # indexed roots (untouched) + the files indexed under the
        # indexed roots this run (new + updated + unchanged).
        after_total = conn.execute(
            "SELECT COUNT(*) FROM files"
        ).fetchone()[0]
        expected = (
            (before_total - indexed_roots_before)
            + new + updated + unchanged + kept_existing
        )
        if after_total != expected:
            return ("The index write didn't land as expected "
                    f"(counted {after_total} files, expected {expected}) "
                    "— nothing is claimed. Try index_files again with "
                    "rebuild=true.")
        _record_refresh(conn, "files")
    finally:
        conn.close()
    _save_roots([str(b) for b in good] + [r for r in bad if r in remembered])
    # Darwin D1: the bounded embed pass — new passages get vectors
    # when the model is present (50/call). With no model the
    # summary says so; nothing is fabricated, and embedding never
    # breaks indexing.
    embedded = 0
    model_ready = False
    download_note = ""
    try:
        _kstore = KnowledgeStore(db_path=knowledge_db_path)
        _status = _kstore.vector_index_status()
        model_ready = bool(_status.get("model_ready"))
        if model_ready:
            embedded = int(
                _kstore.embed_missing(limit=50).get("embedded", 0))
        elif int(_status.get("total", 0)) > 0:
            # 10e (R2): first index with documents to embed and no
            # model — start the one-time free download in the
            # background (once per process, resumable, never
            # blocking this call). The user asked to index their
            # files; semantic embedding is part of indexing, and
            # the download is disclosed in the summary below —
            # the same first-use discipline local_assets uses
            # for Whisper / Kokoro / the GGUF pack. No documents
            # indexed yet means no download: a fresh install with
            # nothing to embed does not fetch 90 MB for nothing.
            try:
                from .funnel import toolbox_embeddings as _te

                _dl = _te.request_embedding_model_download()
                if _dl.get("started"):
                    download_note = (
                        " The embedding model (~90 MB, free, once) "
                        "is downloading in the background — semantic "
                        "search turns on when it lands.")
            except Exception:  # noqa: BLE001 — the download is optional
                download_note = ""
    except Exception:  # noqa: BLE001 — embedding never breaks indexing
        pass
    parts = [f"Indexed {new + updated} file(s)"]
    if new:
        parts.append(f"{new} new")
    if updated:
        parts.append(f"{updated} updated")
    if unchanged:
        parts.append(f"{unchanged} unchanged")
    if removed:
        parts.append(f"{removed} removed (no longer on disk)")
    if skipped:
        parts.append(f"{skipped} skipped (binary or too large)")
    if skipped_link:
        parts.append(
            f"{skipped_link} linked file(s) skipped "
            "(never followed outside the chosen folders)")
    if skipped_unreadable:
        parts.append(
            f"{skipped_unreadable} unreadable right now (locked or "
            "no permission; any previous index entry was kept)")
    if skipped_changing:
        parts.append(
            f"{skipped_changing} still changing while being read "
            "(previous entry kept; refresh again)")
    if depth_pruned:
        parts.append(
            f"{depth_pruned} folder(s) deeper than "
            f"{_FIND_EXPLICIT_MAX_DEPTH} levels were not indexed")
    if linked_dirs:
        parts.append(
            f"{linked_dirs} linked folder(s) skipped so their "
            "files are indexed once, under the real folder")
    if skipped_protected:
        parts.append(
            f"{skipped_protected} protected file(s)/folder(s) "
            "skipped (never indexed)")
    summary = ", ".join(parts)
    doc_parts = []
    if doc_new:
        doc_parts.append(f"{doc_new} new")
    if doc_updated:
        doc_parts.append(f"{doc_updated} updated")
    if doc_unchanged:
        doc_parts.append(f"{doc_unchanged} unchanged")
    if doc_removed:
        doc_parts.append(f"{doc_removed} removed (no longer on disk)")
    if doc_skipped:
        doc_parts.append(f"{doc_skipped} skipped")
    doc_line = ""
    if doc_parts:
        doc_line = " Document memory: " + ", ".join(doc_parts) + "."
        if doc_skip_reasons:
            top = sorted(doc_skip_reasons.items(),
                         key=lambda kv: -kv[1])[0][0]
            if "images are not indexed yet" in top:
                doc_line += " Images held — OCR unavailable."
            else:
                doc_line += f" Skipped because: {top}."
        if embedded:
            doc_line += (f" {embedded} passage(s) embedded for "
                         "semantic search.")
        elif not model_ready:
            doc_line += (" Semantic search is off — the embedding "
                         "model isn't installed yet.")
            doc_line += download_note
    result = (f"{summary}. The index now holds {after_total} file(s) "
              f"across {len(good)} folder(s).{doc_line}")
    if bad:
        result += (" Note: these folders don't exist right now and "
                   "were skipped: "
                   + ", ".join(_clean_echo(b) for b in bad) + ".")
    if roots_corrupt:
        result += (" Note: the remembered-folders file was "
                   "damaged; it now holds the folder(s) from "
                   "this run.")
    return result


def search_indexed_files(query: str = "", limit: int = 10) -> str:
    """Ranked search over the indexed files (FTS5 bm25, best
    first, filename weighted over content). Strict all-terms
    matches first, partial matches fill and are disclosed.
    Protected files never appear and are never counted back
    to the caller, so a query cannot probe their contents.
    Hits whose file vanished are left out and counted; hits
    whose file changed since indexing are flagged stale."""
    needle = query.strip() if isinstance(query, str) else ""
    if not needle:
        return ("Tell me what text to look for, e.g. "
                "search_indexed_files with query='invoice total'.")
    if not fts5_available():
        return ("I can't search the index on this machine — this "
                "Python's SQLite has no FTS5. The live scan "
                "(search_file_contents) still works.")
    strict, partial = _fts5_queries(needle)
    if strict is None:
        return ("That query has no searchable words in it — give me a "
                "word or two from the file you're looking for.")
    db_path = _index_db_path()
    if not db_path.exists():
        return ("Nothing is indexed yet — index a folder first with "
                "index_files, or use search_file_contents for a live "
                "scan of a folder.")
    if isinstance(limit, int) and not isinstance(limit, bool) \
            and limit <= 0:
        return ("No indexed files shown - the limit was "
                f"{limit}, so nothing was searched.")
    cap = _valid_limit(limit, 10)
    lines: list[str] = []
    dead = 0
    stale = 0
    scan_truncated = False
    last_indexed = None
    partial_count = 0
    seen: set[str] = set()
    total = None
    dead_total = 0
    want = cap + 1
    conn = _connect()
    try:
        _ensure_schema(conn)
        for match, is_partial in ((strict, False), (partial, True)):
            if match is None or len(lines) >= want:
                continue
            offset = 0
            while len(lines) < want and offset < 20000:
                batch_size = max(cap * 2, 20)
                rows = conn.execute(
                    "SELECT f.path, f.mtime, f.size, f.ctime, f.ino, "
                    "bm25(files_fts, 10.0, 1.0) AS rank, "
                    "snippet(files_fts, 1, '', '', ' … ', 24) AS snip "
                    "FROM files_fts JOIN files f "
                    "ON f.id = files_fts.rowid "
                    "WHERE files_fts MATCH ? ORDER BY rank "
                    "LIMIT ? OFFSET ?",
                    (match, batch_size, offset),
                ).fetchall()
                if not rows:
                    break
                offset += len(rows)
                for path, mtime, size, ctime, ino, _rank, snip in rows:
                    if path in seen:
                        continue
                    seen.add(path)
                    if _is_protected(path):
                        continue
                    if not _live_file(path):
                        dead += 1
                        continue
                    try:
                        stat = Path(path).stat()
                    except OSError:
                        dead += 1
                        continue
                    if (stat.st_mtime != mtime
                            or stat.st_size != size
                            or not _fingerprint_match(
                                ctime, ino, stat)) \
                            and len(lines) < cap:
                        stale += 1
                    snippet = _clean_echo(snip or "", 300)
                    shown_path = _clean_echo(path, 300)
                    lines.append(
                        f"{shown_path} — {snippet}"
                        if snippet else shown_path)
                    if is_partial and len(lines) <= cap:
                        partial_count += 1
                    if len(lines) >= want:
                        break
                if len(rows) < batch_size:
                    break
                if offset >= 20000 and len(lines) < want:
                    scan_truncated = True
        last_indexed = _last_refresh(
            conn, "files", "SELECT MAX(indexed_at) FROM files")
        if not lines:
            total = 0
            dead_total = 0
            for (path,) in conn.execute(
                    "SELECT path FROM files").fetchall():
                if _is_protected(path):
                    continue
                total += 1
                if not _live_file(path):
                    dead_total += 1
    except sqlite3.DatabaseError:
        return ("The index query failed — the index may be from an "
                "older build. Rebuild it with index_files and "
                "rebuild=true.")
    finally:
        conn.close()
    has_more = len(lines) > cap
    lines = lines[:cap]
    age_note = ""
    if last_indexed and 86400 < time.time() - float(last_indexed):
        age_note = (
            " The index was last refreshed "
            + _format_when(float(last_indexed))
            + ", so files created or changed since then may not "
            "appear - re-run index_files to refresh.")
    if not lines:
        if not total:
            return ("Nothing is indexed yet — index a folder first with "
                    "index_files, or use search_file_contents for a live "
                    "scan of a folder.")
        if dead:
            return (f"The index mentions '{_clean_echo(needle)}' but "
                    "every hit checked is a file that no longer "
                    "exists — refresh the index with index_files "
                    "and try again." + age_note)
        dead_note = ""
        if dead_total:
            dead_note = (
                f" {dead_total} of those entries are files that "
                "no longer exist.")
        return (f"No indexed file mentions '{_clean_echo(needle)}'. "
                f"The index holds {total} file(s) and protected "
                "files are never searched — try different words, "
                "or refresh it with index_files."
                + dead_note + age_note)
    head = (f"Found {len(lines)} indexed file(s) mentioning "
            f"'{_clean_echo(needle)}' "
            "(best match first; protected files are never shown):")
    if has_more:
        head += (" More matches exist beyond these - add a word "
                 "or raise the limit to see them.")
    if partial_count:
        head += (f" {partial_count} of these match only some of "
                 "the words.")
    checked_all = not has_more and not scan_truncated
    if dead:
        head += (f" {'At least ' if not checked_all else ''}{dead} "
                 "indexed hit(s) were files that no longer exist "
                 "and were left out — re-run index_files to "
                 "refresh.")
    if stale:
        head += (f" {'At least ' if not checked_all else ''}{stale} "
                 "hit(s) changed on disk since indexing, so their "
                 "snippets may be out of date — re-run index_files "
                 "to refresh.")
    if scan_truncated:
        head += (" The search stopped after checking 20000 "
                 "stale hits, so live matches may exist beyond "
                 "them - re-run index_files to refresh.")
    head += age_note
    return head + "\n" + "\n".join(
        f"{i + 1}. {line}" for i, line in enumerate(lines)
    )


def search_files_by_mtime(start, end, query: str = "", limit: int = 20) \
        -> list[dict]:
    """Phase 16 (16c) — the mtime-range wrapper over the disk
    index, shared with Phase 15 item 4 (one index, one search).
    Files whose mtime falls in [start, end] (dates), newest
    first; with ``query`` words, FTS5 ranks the in-range files
    by content, strict matches first and partial matches
    filling. Returns [{name, path, mtime_date}] — paths and
    dates only, never content. Protected files and files that
    no longer exist never appear and never consume a slot.
    An empty index or an unreadable database returns [].
    Never raises."""
    from datetime import datetime as _dt

    if isinstance(limit, int) and not isinstance(limit, bool) \
            and limit <= 0:
        return []
    cap = _valid_limit(limit, 20)
    try:
        if getattr(start, "tzinfo", None) is not None:
            start = start.astimezone().date()
        if getattr(end, "tzinfo", None) is not None:
            end = end.astimezone().date()
        lo = _dt(start.year, start.month, start.day).timestamp()
        hi = _dt(end.year, end.month, end.day).timestamp() + 86400
    except (AttributeError, TypeError, ValueError, OSError,
            OverflowError):
        return []
    db_path = _index_db_path()
    if not db_path.exists():
        return []
    strict = partial = None
    if isinstance(query, str) and query.strip():
        if not fts5_available():
            return []
        strict, partial = _fts5_queries(query)
        if strict is None:
            return []
    out: list[dict] = []
    seen: set[str] = set()
    try:
        conn = _connect()
        try:
            _ensure_schema(conn)
            lanes = [(strict, True), (partial, True)] \
                if strict is not None else [(None, False)]
            for match, is_fts in lanes:
                if match is None and is_fts:
                    continue
                offset = 0
                while len(out) < cap and offset < 20000:
                    batch_size = max(cap * 2, 20)
                    if is_fts:
                        rows = conn.execute(
                            "SELECT f.path, f.name, f.mtime "
                            "FROM files_fts JOIN files f "
                            "ON f.id = files_fts.rowid "
                            "WHERE files_fts MATCH ? "
                            "ORDER BY bm25(files_fts, 10.0, 1.0) "
                            "LIMIT ? OFFSET ?",
                            (match, batch_size, offset),
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            "SELECT path, name, mtime FROM files "
                            "ORDER BY mtime DESC LIMIT ? OFFSET ?",
                            (batch_size, offset),
                        ).fetchall()
                    if not rows:
                        break
                    offset += len(rows)
                    for path, name, mtime in rows:
                        if path in seen:
                            continue
                        seen.add(path)
                        if _is_protected(path):
                            continue
                        if not _live_file(path):
                            continue
                        try:
                            actual = Path(path).stat().st_mtime
                        except OSError:
                            continue
                        if not lo <= actual < hi:
                            continue
                        try:
                            stamp = _dt.fromtimestamp(float(actual))
                        except (TypeError, ValueError, OSError,
                                OverflowError):
                            continue
                        out.append({
                            "name": Path(path).name,
                            "path": str(path),
                            "mtime_date": stamp.date().isoformat()})
                        if len(out) >= cap:
                            break
                    if len(rows) < batch_size:
                        break
                if len(out) >= cap:
                    break
        finally:
            conn.close()
    except sqlite3.Error:
        return []
    return out


def disk_index_status() -> str:
    """What the disk index holds: roots, file count, size, last run."""
    if not fts5_available():
        return ("The disk index is unavailable on this machine — this "
                "Python's SQLite has no FTS5, so no ranked index can "
                "be built here. The live scan (search_file_contents) "
                "still works.")
    db_path = _index_db_path()
    roots, roots_corrupt = _roots_state()
    if not db_path.exists():
        if roots:
            return ("The disk index has folders tracked ("
                    + ", ".join(roots)
                    + ") but no index file yet — run index_files to "
                    "build it.")
        return ("Nothing is indexed yet — index a folder first with "
                "index_files, or use search_file_contents for a live "
                "scan of a folder.")
    conn = _connect()
    try:
        _ensure_schema(conn)
        total = 0
        dead_total = 0
        for (path,) in conn.execute(
                "SELECT path FROM files").fetchall():
            if _is_protected(path):
                continue
            total += 1
            if not _live_file(path):
                dead_total += 1
        last = _last_refresh(
            conn, "files", "SELECT MAX(indexed_at) FROM files")
    except sqlite3.DatabaseError:
        return ("The disk index could not be read - it may be "
                "damaged. Rebuild it with index_files and "
                "rebuild=true.")
    finally:
        conn.close()
    try:
        size = db_path.stat().st_size
    except OSError:
        size = 0
    if total == 0:
        return ("The disk index exists but holds no files — run "
                "index_files on a folder to fill it.")
    last_text = _format_when(last) if last else "unknown"
    result = (f"Disk index: {total} file(s) across {len(roots)} folder(s)"
            + (f" ({', '.join(_clean_echo(r, 200) for r in roots)})"
               if roots else "")
            + f", index file {size} bytes, last indexed {last_text}.")
    if dead_total:
        result += (f" {dead_total} indexed file(s) no longer "
                   "exist - refresh with index_files to drop them.")
    missing = [r for r in roots
               if not Path(r).expanduser().is_dir()]
    if missing:
        result += (" Tracked folder(s) that don't exist right "
                   "now: "
                   + ", ".join(_clean_echo(r, 200) for r in missing)
                   + " - their indexed files are kept until the "
                   "folder returns or you forget it.")
    if roots_corrupt:
        result += (" The remembered-folders file is damaged, so "
                   "the folder list above may be incomplete - "
                   "index a folder to rebuild it.")
    return result

# ---------------------------------------------------------------------------
# Photo metadata index (Phase 15, item 15.4) — Tier 1 only.
#
# Metadata now, OCR with 17, vision with 17, never the cloud (D1).
# Tier 1 searches filename, folder, EXIF date/time, EXIF GPS
# (coarse location) and file type — plus FTS text for documents
# through the files index. It cannot see who is in a photo or what
# it shows, and it says so instead of guessing. A photo with no
# EXIF date is searchable by filename/folder only, and the report
# says which photos were excluded for lack of a date (count, not a
# silent drop). The index is incremental (mtime/size skip), local
# only (the same sqlite file as the text index, in the app data
# dir), and deletable whole on voice confirm. Deleting a photo
# removes its row.
# ---------------------------------------------------------------------------

_PHOTO_EXTS = frozenset({
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".webp",
})


def _photo_row(path, taken_at, taken_source, gps, location, mtime,
               size, indexed_at):
    return {
        "path": str(path), "name": Path(path).name,
        "taken_at": taken_at, "taken_source": taken_source,
        "gps_lat": gps[0] if gps else None,
        "gps_lon": gps[1] if gps else None,
        "location": location or "",
        "mtime": mtime, "size": size,
        "caption_status": "none", "indexed_at": indexed_at,
    }


@_serialize_index_operation
def index_photos(folders: str = "", rebuild: bool = False) -> str:
    """Index photo metadata (EXIF date/GPS + filename) for the given
    folders, or refresh the remembered roots when no folders are
    given. Incremental by mtime/size; rebuild=true re-reads every
    photo. Photos are never uploaded anywhere — the index is local.
    Returns a one-line report (counts + what was skipped)."""
    from .photo_organise import _coarse_location, _read_gps, _read_photo_date
    from .skills_files5_helpers import _load_pil

    if folders is not None and not isinstance(folders, str):
        return ("The folders to index must be given as text - "
                "no photos were indexed.")
    wanted = _parse_folders(folders)
    remembered, roots_corrupt = _roots_state()
    if roots_corrupt and not wanted:
        return ("The remembered index folders file is damaged, so "
                "I don't know which folders to refresh - the "
                "existing photo index is untouched. Name a "
                "folder to index and I will remember it again.")
    good, bad, aliases = _canonical_roots(remembered, wanted)
    roots = [str(b) for b in good] + bad
    if not roots:
        return ("Tell me which folder holds your photos, e.g. "
                "index_photos with folders='C:\\\\Users\\\\you\\\\Pictures'. "
                "Nothing is indexed until you choose the folders.")
    if not good:
        return ("Couldn't index photos — these don't exist as folders "
                "here: " + ", ".join(bad))
    Image, pil_err = _load_pil()
    if Image is None:
        return ("I can't read photo metadata right now: %s"
                % (pil_err or "Pillow is not available"))
    conn = _connect()
    try:
        _ensure_schema(conn)
        if _coerce_bool(rebuild):
            conn.execute("DELETE FROM photos")
            conn.execute("DELETE FROM photo_captions")
            conn.commit()
        new = updated = unchanged = no_date = unreadable = 0
        skipped_link = 0
        changing = depth_pruned = linked_dirs = 0
        seen: set[str] = set()
        counted: set[str] = set()
        sweep_prefixes = [str(b) for b in good] + aliases
        photo_paths = []
        for base in good:
            visited_dirs = set()
            try:
                base_stat = base.stat()
                visited_dirs.add((base_stat.st_dev, base_stat.st_ino))
            except OSError:
                pass
            for dirpath, dirnames, filenames in os.walk(base):
                depth = len(Path(dirpath).relative_to(base).parts)
                kept_dirs = []
                for dirname in sorted(dirnames):
                    child = Path(dirpath) / dirname
                    if child.is_symlink():
                        continue
                    try:
                        child_stat = child.stat()
                    except OSError:
                        continue
                    identity = (child_stat.st_dev, child_stat.st_ino)
                    if identity in visited_dirs:
                        linked_dirs += 1
                        continue
                    visited_dirs.add(identity)
                    kept_dirs.append(dirname)
                if depth >= _FIND_EXPLICIT_MAX_DEPTH:
                    depth_pruned += len(kept_dirs)
                    kept_dirs = []
                dirnames[:] = kept_dirs
                for fname in sorted(filenames):
                    photo_paths.append(Path(dirpath) / fname)
        for path in photo_paths:
            if True:
                if not path.is_file():
                    continue
                if path.suffix.lower() not in _PHOTO_EXTS:
                    continue
                if _is_protected(path):
                    continue
                if path.is_symlink():
                    skipped_link += 1
                    continue
                if str(path) in counted:
                    seen.add(str(path))
                    continue
                counted.add(str(path))
                seen.add(str(path))
                try:
                    stat = path.stat()
                except OSError:
                    unreadable += 1
                    continue
                row = conn.execute(
                    "SELECT mtime, size, ctime, ino FROM photos "
                    "WHERE path = ?",
                    (str(path),)).fetchone()
                if row is not None and not _coerce_bool(rebuild):
                    if (row[0] == stat.st_mtime
                            and row[1] == stat.st_size
                            and _fingerprint_match(
                                row[2], row[3], stat, 2.0)):
                        if row[2] is None or row[3] is None:
                            conn.execute(
                                "UPDATE photos SET ctime = ?, "
                                "ino = ? WHERE path = ?",
                                (stat.st_ctime, stat.st_ino,
                                 str(path)))
                        unchanged += 1
                        continue
                try:
                    with Image.open(path) as image:
                        taken, source = _read_photo_date(image, path)
                        gps = _read_gps(image)
                except Exception:  # noqa: BLE001 — an unreadable photo is skipped, counted
                    unreadable += 1
                    continue
                try:
                    post = path.stat()
                except OSError:
                    unreadable += 1
                    continue
                if (post.st_mtime != stat.st_mtime
                        or post.st_size != stat.st_size
                        or post.st_ctime != stat.st_ctime
                        or post.st_ino != stat.st_ino):
                    changing += 1
                    continue
                if taken is None:
                    no_date += 1
                location = ""
                if gps:
                    try:
                        location = _coarse_location(gps[0], gps[1])
                    except Exception:  # noqa: BLE001
                        location = ""
                record = _photo_row(
                    path,
                    taken.timestamp() if taken is not None else None,
                    source, gps, location, stat.st_mtime, stat.st_size,
                    time.time())
                if row is None:
                    conn.execute(
                        "INSERT INTO photos (path, name, taken_at, "
                        "taken_source, gps_lat, gps_lon, location, "
                        "mtime, size, caption_status, indexed_at, "
                        "ctime, ino) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (record["path"], record["name"], record["taken_at"],
                         record["taken_source"], record["gps_lat"],
                         record["gps_lon"], record["location"],
                         record["mtime"], record["size"],
                         record["caption_status"], record["indexed_at"],
                         stat.st_ctime, stat.st_ino))
                    new += 1
                else:
                    conn.execute(
                        "UPDATE photos SET name=?, taken_at=?, "
                        "taken_source=?, gps_lat=?, gps_lon=?, "
                        "location=?, mtime=?, size=?, "
                        "caption_status='none', indexed_at=?, "
                        "ctime=?, ino=? "
                        "WHERE path=?",
                        (record["name"], record["taken_at"],
                         record["taken_source"], record["gps_lat"],
                         record["gps_lon"], record["location"],
                         record["mtime"], record["size"],
                         record["indexed_at"], stat.st_ctime,
                         stat.st_ino, record["path"]))
                    updated += 1
        # Deleting a photo removes its row (purge_vanished shape).
        removed = 0
        for (old_path,) in conn.execute("SELECT path FROM photos").fetchall():
            if old_path not in seen and _under_prefixes(
                    old_path, sweep_prefixes):
                conn.execute("DELETE FROM photos WHERE path = ?",
                             (old_path,))
                conn.execute("DELETE FROM photo_captions WHERE photo_path = ?",
                             (old_path,))
                removed += 1
        conn.commit()
        _record_refresh(conn, "photos")
        total = _photo_visible_counts(conn)[0]
    finally:
        conn.close()
    # The indexed folders ARE the remembered roots (one shared roots
    # store with the text index — see index_files). Without this the
    # bare 'index my photos' refresh could never work: no folders
    # would ever be remembered, and photo_index_status would report
    # zero folders after indexing. Found by the 15.4 voice-path test.
    _save_roots([str(b) for b in good] + [r for r in bad if r in remembered])
    parts = [f"Photo index: {total} photo(s) across {len(good)} folder(s)"]
    if new:
        parts.append(f"{new} new")
    if updated:
        parts.append(f"{updated} updated")
    if unchanged:
        parts.append(f"{unchanged} unchanged")
    if removed:
        parts.append(f"{removed} removed (deleted photos)")
    if no_date:
        parts.append(f"{no_date} without a usable date "
                     "(searchable by filename/folder only)")
    if unreadable:
        parts.append(f"{unreadable} unreadable")
    if skipped_link:
        parts.append(f"{skipped_link} linked photo(s) skipped "
                     "(never followed outside the chosen folders)")
    if changing:
        parts.append(f"{changing} still changing while being "
                     "read (previous entry kept; refresh again)")
    if depth_pruned:
        parts.append(
            f"{depth_pruned} folder(s) deeper than "
            f"{_FIND_EXPLICIT_MAX_DEPTH} levels were not indexed")
    if linked_dirs:
        parts.append(
            f"{linked_dirs} linked folder(s) skipped so their "
            "photos are indexed once, under the real folder")
    if bad:
        parts.append("not found: " + ", ".join(bad))
    return "; ".join(parts) + "."


def _photo_dict(row):
    taken_at = row[2]
    taken = None
    if taken_at is not None:
        try:
            import datetime as _dt
            taken = _dt.datetime.fromtimestamp(taken_at)
        except (TypeError, ValueError, OSError):
            taken = None
    return {
        "kind": "photo",
        "path": row[0], "name": _clean_echo(row[1] or "", 200),
        "taken_at": taken,
        "taken_source": row[3] or "none",
        "gps_lat": row[4], "gps_lon": row[5],
        "location": _clean_echo(row[6] or "", 200),
        "mtime": row[7], "size": row[8],
        "caption_status": row[9] or "none",
    }


def _photo_visible_counts(conn):
    """(total, no_date, captioned) over visible photos only:
    protected rows are excluded from every count a search or
    status line reports."""
    captioned_paths = {
        row[0] for row in conn.execute(
            "SELECT photo_path FROM photo_captions").fetchall()}
    total = 0
    no_date = 0
    captioned = 0
    for path, taken_at in conn.execute(
            "SELECT path, taken_at FROM photos").fetchall():
        if _is_protected(path):
            continue
        total += 1
        if taken_at is None:
            no_date += 1
        if path in captioned_paths:
            captioned += 1
    return total, no_date, captioned


def _photo_rows(conn, select, where, params, order, cap,
                order_params=(), caption_hash_index=None):
    """Photo rows until `cap` visible results: protected and
    vanished photos are skipped inside the fetch and never
    consume a slot. Returns (rows, stale_dropped, truncated):
    truncated says the 1000-entry scan bound stopped the search
    before the matches ran out, so an empty page is never
    presented as proof that nothing matches."""
    rows = []
    stale = 0
    offset = 0
    while len(rows) < cap and offset < 1000:
        batch_size = max(cap * 2, 20)
        batch = conn.execute(
            select + where + order + " LIMIT ? OFFSET ?",
            tuple(params) + tuple(order_params)
            + (batch_size, offset)).fetchall()
        if not batch:
            break
        offset += len(batch)
        for row in batch:
            if _is_protected(row[0]):
                continue
            if not _live_file(row[0]):
                stale += 1
                continue
            try:
                stat = Path(row[0]).stat()
            except OSError:
                stale += 1
                continue
            if stat.st_mtime != row[7] or stat.st_size != row[8] \
                    or not _fingerprint_match(
                        row[-2] if len(row) > 10 else None,
                        row[-1] if len(row) > 10 else None, stat,
                        2.0):
                stale += 1
                continue
            if caption_hash_index is not None:
                stored_hash = row[caption_hash_index]
                if stored_hash:
                    try:
                        digest = hashlib.sha256(
                            Path(row[0]).read_bytes()).hexdigest()
                    except OSError:
                        stale += 1
                        continue
                    if digest != stored_hash:
                        stale += 1
                        continue
            rows.append(row)
            if len(rows) >= cap:
                break
        if len(batch) < batch_size:
            break
    truncated = len(rows) < cap and offset >= 1000
    return rows, stale, truncated


_PHOTO_SELECT = (
    "SELECT path, name, taken_at, taken_source, gps_lat, "
    "gps_lon, location, mtime, size, caption_status, ctime, ino "
    "FROM photos ")


@_serialize_index_operation
def search_photos_by_date(start, end, *, limit=10, name_hint=""):
    """Photos whose EXIF date falls in [start, end] (datetimes).

    Returns {"results": [photo dicts with why_it_matched],
    "checked": total indexed photos, "roots": [...],
    "no_exif_date": count without a usable date, "available": bool,
    "reason": str}. Ranked by closeness to the middle of the
    window, then filename match on ``name_hint``. Photos without a
    date are never in the results — they are counted, not silently
    dropped.
    """
    roots = _load_roots()
    db_path = _index_db_path()
    if not db_path.exists():
        return {"results": [], "checked": 0, "roots": roots,
                "no_exif_date": 0, "available": False,
                "reason": "no photos are indexed yet — index a photo "
                          "folder first"}
    import math

    try:
        start_ts = float(start.timestamp())
        end_ts = float(end.timestamp())
    except (AttributeError, TypeError, ValueError, OverflowError,
            OSError):
        start_ts = end_ts = float("nan")
    if not math.isfinite(start_ts) or not math.isfinite(end_ts) \
            or end_ts < start_ts:
        return {"results": [], "checked": 0, "roots": roots,
                "no_exif_date": 0, "available": False,
                "reason": "the date window could not be read"}
    hint = name_hint.strip().lower() \
        if isinstance(name_hint, str) else ""
    conn = _connect()
    try:
        _ensure_schema(conn)
        total, no_date, _captioned = _photo_visible_counts(conn)
        mid = (start_ts + end_ts) / 2.0
        from .memory.knowledge import _escape_like

        rows, stale, truncated = _photo_rows(
            conn, _PHOTO_SELECT,
            "WHERE taken_at IS NOT NULL AND taken_at >= ? AND "
            "taken_at <= ? ",
            (start_ts, end_ts),
            "ORDER BY (LOWER(name) LIKE ? ESCAPE '\\') DESC, "
            "ABS(taken_at - ?)",
            _valid_limit(limit, 10),
            order_params=("%" + _escape_like(hint) + "%", mid))
    finally:
        conn.close()
    results = []
    for row in rows:
        photo = _photo_dict(row)
        taken = photo["taken_at"]
        taken_text = taken.strftime("%d %B %Y") if taken else "unknown date"
        why = "EXIF date %s" % taken_text
        if photo["taken_source"] == "mtime":
            why += " (file date, not EXIF — the photo carries no EXIF date)"
        if hint and hint in photo["name"].lower():
            why += "; filename contains %r" % _clean_echo(hint)
        if photo["location"]:
            why += "; near %s" % photo["location"]
        photo["why_it_matched"] = why
        results.append(photo)
    return {"results": results, "checked": total, "roots": roots,
            "no_exif_date": no_date, "available": True,
            "reason": ("the search stopped after checking 1000 "
                       "matching entries, so live matches may "
                       "exist beyond them - refresh the photo "
                       "index" if truncated else ""),
            "stale_dropped": stale, "scan_truncated": truncated}


@_serialize_index_operation
def search_photos_by_month_day(month, day, *, window_days=3, limit=10):
    """Photos taken within ±``window_days`` of a month/day, any year.

    The "dad's birthday" search: a birthday is a month/day, not a
    year, so the window repeats every year. SQLite strftime on the
    stored unix timestamp does the match — the query never walks
    the filesystem. Same return shape as search_photos_by_date,
    plus "birthday": (month, day) and "window_days".
    """
    roots = _load_roots()
    db_path = _index_db_path()
    if not db_path.exists():
        return {"results": [], "checked": 0, "roots": roots,
                "no_exif_date": 0, "available": False,
                "reason": "no photos are indexed yet — index a photo "
                          "folder first"}
    if (isinstance(month, bool) or not isinstance(month, int)
            or isinstance(day, bool) or not isinstance(day, int)
            or isinstance(window_days, bool)
            or not isinstance(window_days, int)):
        return {"results": [], "checked": 0, "roots": roots,
                "no_exif_date": 0, "available": False,
                "reason": "the birthday month/day could not be read"}
    window = max(0, min(window_days, 30))
    import datetime as _dt_check
    try:
        _dt_check.date(2024, month, day)
    except ValueError:
        return {"results": [], "checked": 0, "roots": roots,
                "no_exif_date": 0, "available": False,
                "reason": "the birthday month/day could not be read"}
    import calendar as _calendar
    import datetime as _dt
    # Candidate month/days in the window (handles month boundaries).
    base = _dt.date(2024, month, day)  # 2024 is a leap year: 29 Feb exists
    candidates = set()
    for delta in range(-window, window + 1):
        shifted = base + _dt.timedelta(days=delta)
        candidates.add(shifted.strftime("%m-%d"))
    conn = _connect()
    try:
        _ensure_schema(conn)
        total, no_date, _captioned = _photo_visible_counts(conn)
        placeholders = ",".join("?" for _ in candidates)
        rows, stale, truncated = _photo_rows(
            conn, _PHOTO_SELECT,
            "WHERE taken_at IS NOT NULL AND "
            "strftime('%m-%d', taken_at, 'unixepoch', "
            "'localtime') IN ("
            + placeholders + ") ",
            tuple(sorted(candidates)),
            "ORDER BY taken_at DESC",
            _valid_limit(limit, 10))
    finally:
        conn.close()
    results = []
    for row in rows:
        photo = _photo_dict(row)
        taken = photo["taken_at"]
        taken_text = taken.strftime("%d %B %Y") if taken else "unknown date"
        photo["why_it_matched"] = (
            "EXIF date %s — within %d day(s) of %s %d"
            % (taken_text, window, _calendar.month_name[month], day))
        if photo["taken_source"] == "mtime":
            photo["why_it_matched"] += (" (file date, not EXIF — the photo "
                                        "carries no EXIF date)")
        if photo["location"]:
            photo["why_it_matched"] += "; near %s" % photo["location"]
        results.append(photo)
    return {"results": results, "checked": total, "roots": roots,
            "no_exif_date": no_date, "available": True,
            "reason": ("the search stopped after checking 1000 "
                       "matching entries, so live matches may "
                       "exist beyond them - refresh the photo "
                       "index" if truncated else ""),
            "birthday": (month, day), "window_days": window,
            "stale_dropped": stale, "scan_truncated": truncated}


@_serialize_index_operation
def search_photos_by_name(pattern, *, limit=10):
    """Photos whose filename or folder contains ``pattern``.

    Same return shape as search_photos_by_date. A filename match
    is a checkable reason ("filename contains 'birthday'") — never
    a claim about what the photo shows.
    """
    needle = pattern.strip().lower() \
        if isinstance(pattern, str) else ""
    roots = _load_roots()
    db_path = _index_db_path()
    if not db_path.exists():
        return {"results": [], "checked": 0, "roots": roots,
                "no_exif_date": 0, "available": False,
                "reason": "no photos are indexed yet — index a photo "
                          "folder first"}
    if not needle:
        return {"results": [], "checked": 0, "roots": roots,
                "no_exif_date": 0, "available": False,
                "reason": "give a word from the photo's name"}
    from .memory.knowledge import _escape_like, _query_terms

    terms = _query_terms(needle) or [needle]
    clauses = []
    params = []
    for term in terms:
        clauses.append(
            "(LOWER(name) LIKE ? ESCAPE '\\' "
            "OR LOWER(path) LIKE ? ESCAPE '\\')")
        pattern = "%" + _escape_like(term) + "%"
        params.extend([pattern, pattern])
    name_score = " + ".join(
        "(LOWER(name) LIKE ? ESCAPE '\\')" for _term in terms)
    conn = _connect()
    try:
        _ensure_schema(conn)
        total, no_date, _captioned = _photo_visible_counts(conn)
        rows, stale, truncated = _photo_rows(
            conn, _PHOTO_SELECT,
            "WHERE " + " AND ".join(clauses) + " ",
            tuple(params),
            "ORDER BY (" + name_score + ") DESC, "
            "taken_at IS NULL, taken_at DESC",
            _valid_limit(limit, 10),
            order_params=tuple(
                "%" + _escape_like(term) + "%" for term in terms))
    finally:
        conn.close()
    results = []
    for row in rows:
        photo = _photo_dict(row)
        if all(term in photo["name"].lower() for term in terms):
            photo["why_it_matched"] = (
                "filename contains %r" % _clean_echo(needle))
        else:
            photo["why_it_matched"] = (
                "folder path contains %r" % _clean_echo(needle))
        if photo["taken_at"] is not None:
            photo["why_it_matched"] += ("; taken %s"
                                        % photo["taken_at"].strftime("%d %B %Y"))
        results.append(photo)
    return {"results": results, "checked": total, "roots": roots,
            "no_exif_date": no_date, "available": True,
            "reason": ("the search stopped after checking 1000 "
                       "matching entries, so live matches may "
                       "exist beyond them - refresh the photo "
                       "index" if truncated else ""),
            "stale_dropped": stale, "scan_truncated": truncated}


# ---------------------------------------------------------------------------
# Wave 4f (W-28) — Tier 2 photo captions: the captioner that
# fills the photo_captions table Phase 15 reserved empty, and
# the search that reads it.
#
# The captioner runs the Phase 17 vision seam
# (describe_image, kind="photo") over each indexed photo
# whose caption_status is not "done", stores the caption
# (INSERT OR REPLACE, keyed by path, with the file's SHA-256
# so a changed file is re-captioned and an unchanged one is
# never re-read), and marks the photo done. A photo the
# vision seam cannot describe stays "pending" — never a
# guessed caption, never a silent skip: the report counts it.
# ---------------------------------------------------------------------------

#: Test seam (the Phase 20 _PHASE20_INJECT pattern): tests
#: supply {"describe": fn(image_bytes, question) -> the
#: describe_image result}. Production leaves it empty.
_CAPTION_DESCRIBE_INJECT: dict = {}


def _caption_describe(image_bytes: bytes, question: str) -> dict:
    """One photo through the Phase 17 meaning layer. Never raises."""
    if "describe" in _CAPTION_DESCRIBE_INJECT:
        try:
            return _CAPTION_DESCRIBE_INJECT["describe"](
                image_bytes, question)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": "vision error: %s" % exc,
                    "rung": "cannot-tell"}
    try:
        from .vision_backend import describe_image

        return describe_image(image_bytes, question, kind="photo")
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": "vision error: %s" % exc,
                "rung": "cannot-tell"}


@_serialize_index_operation
def store_photo_caption(photo_path: str, caption: str,
                        content_hash: str = "") -> bool:
    """Store one caption (INSERT OR REPLACE) and mark the photo
    done. Returns False when the photo is not indexed or the
    caption is empty — a caption for a photo VYUK never indexed
    is not stored."""
    caption = str(caption or "").strip()
    if not caption or _is_protected(photo_path):
        return False
    db_path = _index_db_path()
    if not db_path.exists():
        return False
    conn = _connect()
    try:
        _ensure_schema(conn)
        known = conn.execute(
            "SELECT COUNT(*) FROM photos WHERE path = ?",
            (str(photo_path),)).fetchone()[0]
        if not known:
            return False
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO photo_captions "
                "(photo_path, caption, content_hash, created_at) "
                "VALUES (?, ?, ?, ?)",
                (str(photo_path), caption, str(content_hash or ""),
                 time.time()))
            conn.execute(
                "UPDATE photos SET caption_status = 'done' "
                "WHERE path = ?", (str(photo_path),))
        return True
    finally:
        conn.close()


def search_photos_by_caption(query, *, limit=10):
    """Photos whose stored caption contains ``query``.

    Same return shape as search_photos_by_name, plus the
    caption on each result and a why_it_matched that names the
    caption match — never a claim about what the photo shows
    beyond the stored caption. A photo with no caption cannot
    match: the captioner (caption_photos) is what fills the
    table, and the answer says so when nothing is captioned yet.
    """
    needle = query.strip().lower() \
        if isinstance(query, str) else ""
    roots = _load_roots()
    db_path = _index_db_path()
    if not db_path.exists():
        return {"results": [], "checked": 0, "roots": roots,
                "no_exif_date": 0, "available": False,
                "reason": "no photos are indexed yet — index a photo "
                          "folder first"}
    if not needle:
        return {"results": [], "checked": 0, "roots": roots,
                "no_exif_date": 0, "available": False,
                "reason": "give a word from the photo's caption"}
    from .memory.knowledge import _escape_like, _query_terms

    terms = _query_terms(needle) or [needle]
    clauses = []
    params = []
    for term in terms:
        clauses.append("LOWER(c.caption) LIKE ? ESCAPE '\\'")
        params.append("%" + _escape_like(term) + "%")
    conn = _connect()
    try:
        _ensure_schema(conn)
        total, no_date, captioned = _photo_visible_counts(conn)
        rows, stale, truncated = _photo_rows(
            conn,
            "SELECT p.path, p.name, p.taken_at, p.taken_source, "
            "p.gps_lat, p.gps_lon, p.location, p.mtime, p.size, "
            "p.caption_status, c.caption, c.content_hash, "
            "p.ctime, p.ino "
            "FROM photos p "
            "JOIN photo_captions c ON c.photo_path = p.path ",
            "WHERE " + " AND ".join(clauses) + " ",
            tuple(params),
            "ORDER BY p.taken_at IS NULL, p.taken_at DESC",
            _valid_limit(limit, 10), caption_hash_index=11)
    finally:
        conn.close()
    results = []
    for row in rows:
        photo = _photo_dict(row[:10])
        photo["caption"] = _clean_echo(row[10] or "", 500)
        photo["why_it_matched"] = (
            "caption contains %r" % _clean_echo(needle))
        if photo["taken_at"] is not None:
            photo["why_it_matched"] += ("; taken %s"
                                        % photo["taken_at"].strftime(
                                            "%d %B %Y"))
        results.append(photo)
    reason = ""
    if truncated:
        reason = ("the search stopped after checking 1000 "
                  "matching entries, so live matches may exist "
                  "beyond them - refresh the photo index")
    if not results and captioned == 0 and not truncated:
        reason = ("no photos have captions yet — say 'caption my "
                  "photos' first, then search again")
    return {"results": results, "checked": total, "roots": roots,
            "no_exif_date": no_date, "available": True,
            "reason": reason, "captioned": captioned,
            "stale_dropped": stale, "scan_truncated": truncated}


@_serialize_index_operation
def caption_photos(folders: str = "", limit: int = 10) -> str:
    """Caption the indexed photos that have none yet (or whose
    file changed since its caption), oldest first, up to
    ``limit`` (default 10 — a caption is one local vision run
    per photo, so a batch is bounded by design). Photos are
    never uploaded anywhere: the vision seam runs on-device
    first and the caption is stored locally. Returns a one-line
    report (captioned / still pending / unreadable)."""
    if folders is not None and not isinstance(folders, str):
        return ("The folders to caption must be given as text - "
                "nothing was captioned.")
    if not _index_db_path().exists():
        return ("No photos are indexed yet — index a photo folder "
                "first with index_photos.")
    limit = _valid_limit(limit, 10, cap=100)
    wanted = _parse_folders(folders)
    prefixes = []
    if wanted:
        good, bad, aliases = _canonical_roots([], wanted)
        if bad:
            return ("Couldn't caption photos - these don't exist "
                    "as folders here: "
                    + ", ".join(_clean_echo(b) for b in bad) + ".")
        prefixes = [str(b) for b in good] + aliases
    conn = _connect()
    try:
        _ensure_schema(conn)
        rows = conn.execute(
            "SELECT path, mtime, size FROM photos "
            "WHERE caption_status != 'done' "
            "ORDER BY taken_at IS NULL, taken_at").fetchall()
        if prefixes:
            rows = [row for row in rows
                    if _under_prefixes(row[0], prefixes)]
        rows = rows[:limit]
        stored = {
            row[0]: row[1]
            for row in conn.execute(
                "SELECT photo_path, content_hash FROM photo_captions"
            ).fetchall()}
    finally:
        conn.close()
    if not rows:
        if prefixes:
            return ("Every indexed photo in those folders "
                    "already has a caption.")
        return "Every indexed photo already has a caption."
    captioned = pending = unreadable = 0
    for path, _mtime, _size in rows:
        if _is_protected(path):
            pending += 1
            continue
        if not _live_file(path):
            unreadable += 1
            continue
        try:
            image_bytes = Path(str(path)).expanduser().read_bytes()
        except OSError:
            unreadable += 1
            continue
        content_hash = hashlib.sha256(image_bytes).hexdigest()
        if stored.get(str(path)) == content_hash:
            # Unchanged since its caption, but the status says
            # otherwise (a rebuild reset it): re-mark done
            # without spending a vision run on it.
            caption = _stored_caption(path)
            if caption and store_photo_caption(
                    path, caption, content_hash):
                captioned += 1
            else:
                pending += 1
            continue
        described = _caption_describe(
            image_bytes,
            "Describe what this photo shows in one short sentence.")
        if not isinstance(described, dict) or not described.get("ok"):
            pending += 1
            continue
        text = str(described.get("text") or "").strip()
        if not text:
            pending += 1
            continue
        if store_photo_caption(path, text, content_hash):
            captioned += 1
        else:
            pending += 1
    parts = []
    if captioned:
        parts.append(f"{captioned} captioned")
    if pending:
        parts.append(f"{pending} still without a caption "
                     "(the vision read couldn't describe them)")
    if unreadable:
        parts.append(f"{unreadable} unreadable")
    return "Captioned photos: " + "; ".join(parts) + "."


def _stored_caption(photo_path: str) -> str:
    if _is_protected(photo_path):
        return ""
    """The stored caption for one photo, or '' — the helper the
    unchanged-file fast path in caption_photos uses. Never raises."""
    try:
        conn = _connect()
        try:
            _ensure_schema(conn)
            row = conn.execute(
                "SELECT caption FROM photo_captions WHERE photo_path = ?",
                (str(photo_path),)).fetchone()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 — no stored caption reads as none
        return ""
    return str((row or [None])[0] or "")


@_serialize_index_operation
def remove_photo(path: str) -> int:
    """Remove one photo's index row (deleting the photo removes it).
    Returns rows removed."""
    db_path = _index_db_path()
    if not db_path.exists():
        return 0
    conn = _connect()
    try:
        _ensure_schema(conn)
        with conn:
            count = int(conn.execute(
                "SELECT COUNT(*) FROM photos WHERE path = ?",
                (str(path),)).fetchone()[0])
            if count:
                conn.execute("DELETE FROM photos WHERE path = ?",
                             (str(path),))
                conn.execute(
                    "DELETE FROM photo_captions WHERE photo_path = ?",
                    (str(path),))
        return count
    finally:
        conn.close()


@_serialize_index_operation
def forget_photo_index() -> int:
    """Drop the whole photo index (photos + reserved captions).

    The voice confirm names the count first — this function is the
    drop itself. The text index is untouched. Returns rows dropped.
    """
    db_path = _index_db_path()
    if not db_path.exists():
        return 0
    conn = _connect()
    try:
        _ensure_schema(conn)
        with conn:
            count = int(conn.execute(
                "SELECT COUNT(*) FROM photos").fetchone()[0])
            conn.execute("DELETE FROM photos")
            conn.execute("DELETE FROM photo_captions")
        return count
    finally:
        conn.close()


def photo_index_status() -> str:
    """What the photo index holds: roots, photo count, dated count."""
    roots = _load_roots()
    db_path = _index_db_path()
    if not db_path.exists():
        return ("No photos are indexed yet — index a photo folder "
                "first with index_photos.")
    conn = _connect()
    try:
        _ensure_schema(conn)
        total, no_date, captioned = _photo_visible_counts(conn)
        dated = total - no_date
    except sqlite3.DatabaseError:
        return ("The photo index could not be read - it may be "
                "damaged. Rebuild it with index_photos and "
                "rebuild=true.")
    finally:
        conn.close()
    line = (f"Photo index: {total} photo(s) across {len(roots)} folder(s), "
            f"{dated} with a usable date")
    if captioned:
        line += f", {captioned} captioned"
    else:
        line += ", none captioned yet"
    return line + "."
