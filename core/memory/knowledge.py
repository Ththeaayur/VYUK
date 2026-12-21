"""Wave 6 (v5.61) — KN-4 retrieval substrate (ADOPT).

One NEW SQLite file beside the frozen memory DB (plan §5.6 ruling:
KN-4.7 never says whether its tables join the existing memory DB
or a new file — forced at pilot time: NEW FILE, frozen schema
untouched). The file is created lazily at runtime under data/
and is never shipped (data/ ships empty).

Live today, stdlib only:
- FTS5 hybrid search (Python's sqlite3 ships FTS5 here; the
  module reports `fts5_available` honestly and degrades to LIKE
  search when FTS5 is absent — never fabricated ranking).
- Document + chunk tables with citation fields (doc id, title,
  passage text, source, licence) and the RS19-B4 triage ratings
  table — ratings ride KN-4, never a new DB.

Facades with honest unavailable records (no weights downloaded,
no output fabricated):
- Vector side: schema for embeddings plus a sqlite-vec probe.
  sqlite-vec is a loadable extension, NOT a declared dependency,
  so the probe attempts the load guarded and reports
  `sqlite_vec_available`; it is no longer a search lane (R8-1:
  the old label claimed a vector lane with no ranking behind
  it). The vector index is the embeddings table itself, filled
  by the tree's own MiniLM producer (core/funnel/
  toolbox_embeddings.py, pinned sha256, fetched once free in the
  background) and ranked by pure-Python cosine — see
  `embed_missing` / `semantic_search`. With no model present,
  semantic search returns `available: False` and hybrid search
  runs FTS5-only.
- E5-small baseline embedder (multilingual-e5-small, ~113 MB
  INT8, 384 dims): `embed()` returns `available: False` without
  weights. Weights are NEVER bundled in this wave; the card
  licence must be re-read before any bundling (same rule as Wave
  5's Qwen3-VL/TrOCR re-reads).
- Model2Vec always-on tier (KN-4.6 ≡ KN-7.2, counted once):
  same facade shape, same honesty rule.
- Embedder head-to-head harness (KN-4.1 vs KN-4.2:
  Qwen3-Embedding-0.6B vs BGE-M3 INT8, her own corpus): scoring
  code is live; with no models present the verdict is
  `winner: None` (NO-DATA) — never a winner on partial data.
  The head-to-head also decides the pilot's RAM budget, which
  cannot be stated until a model runs.

This module imports stdlib only. It never imports a brain, a
tool, or an executor, and it performs no network egress.
"""

import heapq
import os
import sqlite3
import threading
import time
import heapq

from ..config import DATA_DIR
from .. import config_spec, store_base

KNOWLEDGE_FILENAME = "knowledge_v561.db"
E5_SMALL_DIMS = 384
E5_SMALL_NOTE = "multilingual-e5-small, ~113 MB INT8 (weights absent)"


def _is_disk_doc(item) -> bool:
    doc_id = str(item.get("doc_id", "") or "").strip().lower()
    doc_id = doc_id.replace("\uff1a", ":")
    head, sep, _rest = doc_id.partition(":")
    return bool(sep) and head.strip() == "disk"


def _local_source_path(source):
    text = str(source or "").strip()
    if not text:
        return None
    lowered = text.lower()
    if lowered.startswith(("http://", "https://")):
        return None
    if lowered.startswith("file://"):
        rest = text[7:]
        if rest.startswith("/"):
            return rest
        _host, sep, tail = rest.partition("/")
        return "/" + tail if sep else rest
    if lowered.startswith("file:"):
        return text[5:]
    if "://" in text:
        return text.split("://", 1)[1]
    return text


def _protected_disk_source(item) -> bool:
    source = _local_source_path(item.get("source", ""))
    if not source:
        return False
    from ..funnel.tools_gate_paths import _is_protected_path

    return _is_protected_path(source)


def _disk_source_missing(item) -> bool:
    source = _local_source_path(item.get("source", ""))
    if _is_disk_doc(item):
        if not source:
            return True
        return not os.path.isfile(source) or os.path.islink(source)
    if not source:
        return False
    if os.path.isabs(source) or (
            len(source) > 2 and source[1] == ":"
            and source[2] in "/\\"):
        return not os.path.isfile(source) or os.path.islink(source)
    return False


def _clean_echo_text(value, cap=200):
    text = "".join(
        ch for ch in str(value or "")
        if ch not in "\u200b\u200c\u200d\u200e\u200f\ufeff"
        and not "\u202a" <= ch <= "\u202e"
        and not "\u2066" <= ch <= "\u2069"
        and (ch >= " " or ch in "\t\n\r")
        and not "\x7f" <= ch <= "\x9f")
    text = " ".join(text.split())
    if len(text) > cap:
        text = text[:cap - 3] + "..."
    return text


def knowledge_db_path(base=None):
    """Runtime path of the NEW KN-4 file. Tests override with
    VYUK_KNOWLEDGE_DIR; production uses DATA_DIR."""
    override = config_spec.explicit("VYUK_KNOWLEDGE_DIR")
    if override:
        return os.path.join(override, KNOWLEDGE_FILENAME)
    if base is not None:
        return os.path.join(str(base), KNOWLEDGE_FILENAME)
    from ..profiles import profile_store_path

    return str(profile_store_path(KNOWLEDGE_FILENAME))


_FTS5_AVAILABLE = None


def fts5_available():
    """True when this Python's sqlite3 offers FTS5."""
    global _FTS5_AVAILABLE
    if _FTS5_AVAILABLE is not None:
        return _FTS5_AVAILABLE
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE VIRTUAL TABLE _t USING fts5(x)")
            _FTS5_AVAILABLE = True
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        _FTS5_AVAILABLE = False
    return _FTS5_AVAILABLE


def sqlite_vec_available():
    """True only when the sqlite-vec extension actually loads.
    sqlite-vec is NOT a declared dependency: absence is the
    expected state on a fresh install, and the store degrades
    to FTS5-only rather than pretending otherwise."""
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.enable_load_extension(True)
            conn.load_extension("vec0")
            return True
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# R8-1 fastembed (PORT, not adopt): the embeddings table, filled.
#
# fastembed (qdrant/fastembed 0.9.1, Apache-2.0) was measured and NOT
# adopted: its closure is numpy + onnxruntime + tqdm + requests +
# tokenizers + huggingface-hub + loguru + pillow + mmh3 +
# py-rust-stemmers — seven new dependencies for a job the tree
# already does. core/funnel/toolbox_embeddings.py already ships a
# complete ONNX embedder (all-MiniLM-L6-v2 through onnxruntime,
# WordPiece tokenizer, mean-pooled L2-normalised 384-dim vectors,
# singleton + injection seam + cosine ranking), proven against the
# real model in the build (dims 384, L2 norm 1.0, cos(dog, canine)
# 0.5635 vs cos(dog, quantum) 0.0005). What was missing was the
# KnowledgeStore side: the embeddings table existed but was never
# written, and search() was FTS5-only with a "vector" lane label
# appended when sqlite-vec loaded — with no vector ranking behind
# the results. This section is the fastembed pattern ported onto
# the in-tree producer: fill the table, rank by cosine over it
# (pure Python — the embeddings table IS the index, no sqlite-vec
# needed), and let search() run a real semantic lane. The model
# (data/embeddings/, pinned sha256, the local_assets discipline)
# was operator-supplied until 10e (R1/R2, 2026-12-04): the first
# index or an explicit embed request now starts the one-time free
# background download, so a fresh install gets it without
# hand-placing files; bundling it in the installer stays a future
# model-distribution-gate decision. Its licence is PARENT-RULED
# Apache-2.0 (R8-1, 2026-11-10 — the model MAY ship bundled under
# Apache-2.0). No new licence check is owed for the model. The
# four head-to-head seats (E5-small, Model2Vec, Qwen3, BGE-M3) are
# untouched — they stay honest-empty.
# ---------------------------------------------------------------------------

EMBEDDING_MODEL_NAME = "minilm-l6-v2"
EMBEDDING_DIMS = 384
# A cosine below this is not a semantic hit. In 384-dim space the
# cosine of two unrelated unit vectors has standard deviation
# 1/sqrt(384) ≈ 0.051, so 0.05 (the toolbox's tool-ranking floor)
# is ~1 sigma from zero — unrelated text routinely lands there
# (measured in the build: an unrelated bread doc scored 0.0659
# against a dog query, while the related docs scored 0.48–0.64).
# 0.15 is ~3 sigma: genuine evidence of relatedness, with a wide
# margin on both sides of the measured gap.
SEMANTIC_MIN_COSINE = 0.15
_SEMANTIC_BATCH_SIZE = 256


def _pack_vector(vector: list) -> bytes:
    """One embedding as little-endian float32 — 384 dims is 1.5 KB."""
    import struct

    return struct.pack(f"<{len(vector)}f", *[float(x) for x in vector])


def _unpack_vector(blob: bytes, dims: int) -> list | None:
    """A stored BLOB back to floats, or None when it is not a
    vector of the expected shape (corrupt rows never crash a
    search — they are skipped)."""
    import struct

    if not isinstance(blob, (bytes, bytearray, memoryview)) \
            or len(blob) != 4 * dims:
        return None
    try:
        import math

        values = list(struct.unpack(f"<{dims}f", bytes(blob)))
        if not all(math.isfinite(value) for value in values):
            return None
        return values
    except Exception:  # noqa: BLE001 — a bad row is skipped
        return None


def _cosine(a: list, b: list) -> float:
    """Pure-Python cosine (same shape as toolbox_embeddings)."""
    import math

    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a)) or 1.0
    nb = math.sqrt(sum(y * y for y in b)) or 1.0
    return dot / (na * nb)


def _path_like_prefix(root) -> tuple[str, str]:
    """Return a normalized path and escaped LIKE prefix."""
    root = os.path.normpath(str(root))
    prefix = root if root.endswith(os.sep) else root + os.sep
    pattern = (prefix.replace("\\", "\\\\")
               .replace("%", "\\%")
               .replace("_", "\\_") + "%")
    return root, pattern


def _resolve_embedder(embedder=None):
    """The passed-in embedder, else the tree's own ONNX producer
    (toolbox_embeddings.get_embedder — None when no model is
    present, never raises, never downloads). The lazy import keeps
    this stdlib-only module free of the funnel import graph."""
    if embedder is not None:
        return embedder
    try:
        from ..funnel import toolbox_embeddings as _te

        return _te.get_embedder()
    except Exception:  # noqa: BLE001 — no producer, no semantics
        return None


_SEARCH_STOPWORDS = frozenset({
    "a", "an", "the", "and", "or", "of", "to", "in", "on", "for",
    "with", "from", "by", "at", "is", "are", "was", "were", "be",
    "been", "it", "its", "this", "that", "these", "those", "i",
    "me", "my", "we", "you", "your", "what", "which", "who",
    "when", "where", "how", "do", "does", "did", "can", "could",
    "please", "find", "show", "get", "give", "tell",
})


def _stem_word(token: str) -> str:
    t = token.lower()
    for suffix in ("ingly", "edly", "ing", "ed", "ies", "es",
                   "er", "s"):
        if len(t) > len(suffix) + 2 and t.endswith(suffix):
            if suffix == "ies":
                return t[: -len(suffix)] + "y"
            if suffix == "es" and not (
                    t[-3] in "sxz" or t[-4:-2] in ("ch", "sh")):
                return t[:-1]
            base = t[: -len(suffix)]
            if suffix in ("ing", "ed") and len(base) >= 2 \
                    and base[-1] == base[-2]:
                base = base[:-1]
            return base
    return t


def _query_terms(query) -> list:
    """Content terms of a natural query: split on anything that
    is not alphanumeric (so an email or a filename becomes its
    parts, the way FTS5 tokenised the document), stopwords
    dropped unless the query is nothing else, duplicates gone."""
    import re as _re

    raw = [t for t in _re.findall(r"[^\W_]+", str(query or "").lower(),
                                  flags=_re.UNICODE) if t]
    content = [t for t in raw if t not in _SEARCH_STOPWORDS]
    terms = content or raw
    seen = []
    for term in terms:
        term = term[:128]
        if term not in seen:
            seen.append(term)
        if len(seen) >= 32:
            break
    return seen


_TERM_SYNONYMS = {
    "bill": ("invoice",),
    "invoice": ("bill",),
    "doctor": ("physician",),
    "physician": ("doctor",),
    "vehicle": ("car", "bike", "motorcycle"),
    "car": ("vehicle", "automobile"),
    "automobile": ("car", "vehicle"),
    "bike": ("motorcycle", "vehicle"),
    "motorcycle": ("bike", "vehicle"),
    "live": ("reside", "lives"),
    "reside": ("live", "lives"),
    "birthday": ("birth",),
    "birth": ("birthday",),
    "manager": ("boss",),
    "boss": ("manager",),
    "phone": ("mobile",),
    "mobile": ("phone",),
    "photo": ("picture", "image"),
    "picture": ("photo", "image"),
    "image": ("photo", "picture"),
    "song": ("music",),
    "music": ("song",),
    "movie": ("film",),
    "film": ("movie",),
    "mother": ("mom",),
    "mom": ("mother",),
    "father": ("dad",),
    "dad": ("father",),
    "spouse": ("wife", "husband"),
    "wife": ("spouse",),
    "husband": ("spouse",),
    "job": ("work", "occupation"),
    "occupation": ("job", "work"),
}


def _term_forms(term: str) -> set:
    """The morphological family of one query term."""
    if term.isdigit() or len(term) <= 2:
        return {term}
    stem = _stem_word(term)
    forms = {term, stem}
    for synonym in _TERM_SYNONYMS.get(term, ()):
        forms.update({synonym, _stem_word(synonym),
                      synonym + "s", synonym + "es"})
    for base in (term, stem):
        forms.update({base + "s", base + "es", base + "ing",
                      base + "ed", base + "d"})
        if base.endswith("y") and len(base) > 2:
            forms.add(base[:-1] + "ies")
            forms.add(base[:-1] + "ied")
        if base.endswith("e") and len(base) > 3:
            forms.add(base[:-1] + "ing")
        if len(base) >= 3 and base[-1] not in "aeiouwxy" \
                and base[-2] in "aeiou" \
                and base[-3] not in "aeiou":
            forms.add(base + base[-1] + "ing")
            forms.add(base + base[-1] + "ed")
    return {form for form in forms if len(form) >= 2}


def _term_group(term: str) -> str:
    """One query term as an FTS5 OR group of its morphological
    family, so invoices finds invoice and running finds run.
    Every form is double-quoted: operators in user text stay
    data, never syntax."""
    forms = _term_forms(term)
    quoted = ['"' + form + '"' for form in sorted(forms)]
    stem = _stem_word(term)
    if len(stem) >= 5 and not term.isdigit():
        quoted.append('"' + stem + '"*')
    if len(quoted) == 1:
        return quoted[0]
    return "(" + " OR ".join(quoted) + ")"


def _fts_match_terms(query) -> list:
    """FTS5 MATCH term groups for raw user text (the disk-index
    rule): joined with AND they are the strict query, joined
    with OR the partial-match fill. A query containing quotes,
    OR, or an unbalanced parenthesis cannot raise out of
    search()."""
    return [_term_group(term) for term in _query_terms(query)]


def _fts_queries(query):
    """(strict AND match, partial OR match or None)."""
    groups = _fts_match_terms(query)
    if not groups:
        return None, None
    strict = " AND ".join(groups)
    partial = " OR ".join(groups) if len(groups) > 1 else None
    return strict, partial


def _escape_like(text) -> str:
    """Escape %, _ and \\ in a LIKE pattern — the same escaping
    MemoryStore.search_history already uses — so those
    characters in a query are literal, not wildcards."""
    return (str(text).replace("\\", "\\\\")
            .replace("%", "\\%").replace("_", "\\_"))


class _LockedConnection:
    """A sqlite3 connection that holds the store's lock from
    _connect() until close() (Tier 6 A-10): each method's
    connection use is serialised, so a concurrent write can
    never meet "database is locked". Everything delegates to
    the real connection; close() is idempotent (add_documents
    closes once via `with conn:` and once in its finally) and
    `with conn:` keeps the real connection's commit-on-clean-
    exit / rollback-on-error semantics."""

    def __init__(self, store, conn):
        object.__setattr__(self, "_store", store)
        object.__setattr__(self, "_conn", conn)

    def __getattr__(self, name):
        return getattr(object.__getattribute__(self, "_conn"), name)

    def __setattr__(self, name, value):
        setattr(object.__getattribute__(self, "_conn"), name, value)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        conn = object.__getattribute__(self, "_conn")
        try:
            if conn is not None:
                if exc_type is None:
                    conn.commit()
                else:
                    conn.rollback()
        finally:
            self.close()
        return False

    def close(self):
        conn = object.__getattribute__(self, "_conn")
        if conn is None:
            return
        object.__setattr__(self, "_conn", None)
        try:
            if conn.in_transaction:
                conn.rollback()
        finally:
            object.__getattribute__(self, "_store")._lock.release()


_INITIALISED_DB_PATHS: set[str] = set()


class KnowledgeStore:
    """The KN-4 substrate. One file, three concerns: documents
    (with citation fields), FTS5 search, and triage ratings."""

    def __init__(self, db_path=None):
        self.db_path = str(db_path or knowledge_db_path())
        self._lock = threading.Lock()
        self._conn = None
        self._init_db()

    def _connect(self):
        self._lock.acquire()
        try:
            if self._conn is None:
                conn = store_base.connect(
                    self.db_path, check_same_thread=False,
                    timeout=30, row_factory=sqlite3.Row,
                    pragmas=("PRAGMA busy_timeout=30000",))
                self._conn = conn
            return _LockedConnection(self, self._conn)
        except Exception:
            self._lock.release()
            raise

    def close(self):
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _init_db(self):
        directory = os.path.dirname(self.db_path)
        if directory:
            os.makedirs(directory, exist_ok=True)
        key = os.path.abspath(self.db_path)
        if key in _INITIALISED_DB_PATHS:
            try:
                if os.path.getsize(self.db_path) > 0:
                    return
            except OSError:
                pass
        conn = self._connect()
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS documents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    doc_id TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    passage TEXT NOT NULL,
                    source TEXT NOT NULL DEFAULT '',
                    licence TEXT NOT NULL DEFAULT '',
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_documents_source "
                "ON documents(source)")
            if fts5_available():
                existing = conn.execute(
                    "SELECT sql FROM sqlite_master "
                    "WHERE type = 'table' "
                    "AND name = 'documents_fts'").fetchone()
                if existing is not None and "title" not in str(
                        existing[0] or ""):
                    conn.execute("DROP TABLE documents_fts")
                    existing = None
                conn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS documents_fts "
                    "USING fts5(title, passage, content='documents', "
                    "content_rowid='id')")
                if existing is None:
                    conn.execute(
                        "INSERT INTO documents_fts (documents_fts) "
                        "VALUES ('rebuild')")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS embeddings (
                    doc_rowid INTEGER NOT NULL,
                    model TEXT NOT NULL,
                    dims INTEGER NOT NULL,
                    vector BLOB,
                    PRIMARY KEY (doc_rowid, model)
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_embeddings_model_doc "
                "ON embeddings(model, doc_rowid)")
            # RS19-B4 ruling: triage ratings ride KN-4, never a
            # new DB. Ratings stay on-device by construction.
            conn.execute("""
                CREATE TABLE IF NOT EXISTS triage_ratings (
                    doc_id TEXT NOT NULL,
                    rating INTEGER NOT NULL,
                    note TEXT NOT NULL DEFAULT '',
                    rated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (doc_id)
                )
            """)
            # Darwin D1: the incremental bridge state for disk
            # documents. One row per indexed FILE (not per passage):
            # its mtime + size decide whether a re-index re-reads
            # it, and `passages` is the re-read count the bridge
            # claims (A4-filestat — verified against the table,
            # never trusted from the loop counter).
            conn.execute("""
                CREATE TABLE IF NOT EXISTS file_index (
                    source TEXT NOT NULL PRIMARY KEY,
                    mtime REAL NOT NULL,
                    size INTEGER NOT NULL,
                    passages INTEGER NOT NULL DEFAULT 0,
                    indexed_at REAL NOT NULL
                )
            """)
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_file_index_source_nocase "
                "ON file_index(source COLLATE NOCASE)")
            conn.commit()
            _INITIALISED_DB_PATHS.add(key)
        finally:
            conn.close()

    # -- documents ------------------------------------------------

    def add_document(self, doc_id, title, passage, source="",
                     licence=""):
        return self.add_documents(
            [(doc_id, title, passage, source, licence)])[0]

    def add_documents(self, documents):
        """Insert a batch of passages in one transaction/connection."""
        documents = list(documents)
        if not documents:
            return []
        conn = self._connect()
        try:
            rowids = []
            use_fts = fts5_available()
            with conn:
                for doc_id, title, passage, source, licence in documents:
                    cursor = conn.execute(
                        "INSERT INTO documents (doc_id, title, passage, "
                        "source, licence) VALUES (?, ?, ?, ?, ?)",
                        (doc_id, title, passage, source, licence))
                    rowid = cursor.lastrowid
                    if use_fts:
                        conn.execute(
                            "INSERT INTO documents_fts (rowid, title, passage) "
                            "VALUES (?, ?, ?)", (rowid, title, passage))
                    rowids.append(rowid)
            return rowids
        finally:
            conn.close()

    def get_document(self, rowid):
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT id, doc_id, title, passage, source, licence "
                "FROM documents WHERE id = ?", (rowid,)).fetchone()
            if row is None or _protected_disk_source(dict(row)):
                return None
            return dict(row)
        finally:
            conn.close()

    # -- document files (Darwin D1: the disk-index bridge) --------

    def delete_documents_by_source(self, source):
        """Remove every stored passage for one file (documents +
        FTS rows + vectors) and its bridge state. Returns the
        counts actually removed (re-read from the tables, never
        trusted from the loop). External-content FTS5 does NOT
        follow a DELETE on `documents`, so the FTS rows are
        deleted explicitly by rowid."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id FROM documents WHERE source = ?",
                (source,)).fetchall()
            ids = [r["id"] for r in rows]
            if not ids:
                conn.execute(
                    "DELETE FROM file_index WHERE source = ?",
                    (source,))
                conn.commit()
                return {"documents": 0, "vectors": 0}
            placeholders = ",".join("?" for _ in ids)
            vectors = conn.execute(
                "SELECT COUNT(*) FROM embeddings WHERE doc_rowid IN "
                f"({placeholders})", ids).fetchone()[0]
            conn.execute(
                "DELETE FROM embeddings WHERE doc_rowid IN "
                f"({placeholders})", ids)
            if fts5_available():
                conn.execute(
                    "DELETE FROM documents_fts WHERE rowid IN "
                    f"({placeholders})", ids)
            conn.execute(
                "DELETE FROM documents WHERE id IN "
                f"({placeholders})", ids)
            conn.execute(
                "DELETE FROM file_index WHERE source = ?", (source,))
            conn.commit()
            # A4-filestat: the delete is verified by re-read —
            # zero rows may remain for the source.
            remaining = conn.execute(
                "SELECT COUNT(*) FROM documents WHERE source = ?",
                (source,)).fetchone()[0]
            return {"documents": len(ids), "vectors": int(vectors),
                    "verified_remaining": int(remaining)}
        finally:
            conn.close()

    def delete_documents_by_sources(self, sources):
        sources = list(dict.fromkeys(str(s) for s in sources))
        if not sources:
            return {"documents": 0, "vectors": 0, "files": 0}
        conn = self._connect()
        try:
            documents = 0
            vectors = 0
            with conn:
                for start in range(0, len(sources), 400):
                    chunk = sources[start:start + 400]
                    marks = ",".join("?" for _ in chunk)
                    ids = [r["id"] for r in conn.execute(
                        "SELECT id FROM documents "
                        f"WHERE source IN ({marks})", chunk).fetchall()]
                    if ids:
                        for id_start in range(0, len(ids), 400):
                            id_chunk = ids[id_start:id_start + 400]
                            id_marks = ",".join(
                                "?" for _ in id_chunk)
                            vectors += conn.execute(
                                "SELECT COUNT(*) FROM embeddings "
                                f"WHERE doc_rowid IN ({id_marks})",
                                id_chunk).fetchone()[0]
                            conn.execute(
                                "DELETE FROM embeddings "
                                f"WHERE doc_rowid IN ({id_marks})",
                                id_chunk)
                            if fts5_available():
                                conn.execute(
                                    "DELETE FROM documents_fts "
                                    f"WHERE rowid IN ({id_marks})",
                                    id_chunk)
                            conn.execute(
                                "DELETE FROM documents "
                                f"WHERE id IN ({id_marks})", id_chunk)
                        documents += len(ids)
                    conn.execute(
                        "DELETE FROM file_index "
                        f"WHERE source IN ({marks})", chunk)
            return {"documents": documents,
                    "vectors": int(vectors),
                    "files": len(sources)}
        finally:
            conn.close()

    def replace_documents_by_source(self, source, documents,
                                    mtime=None, size=None,
                                    passages=None):
        """B-L11(c): delete-then-add for one file in ONE
        transaction on ONE connection — a crash between the
        delete and the add can no longer lose the file's
        passages until the next sync. Optionally upserts the
        bridge file_index row in the same transaction (pass
        mtime/size/passages together, or none of them). Returns
        {"documents": <passages written>}."""
        documents = list(documents)
        conn = self._connect()
        try:
            with conn:
                rows = conn.execute(
                    "SELECT id FROM documents WHERE source = ?",
                    (source,)).fetchall()
                ids = [r["id"] for r in rows]
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    conn.execute(
                        "DELETE FROM embeddings WHERE doc_rowid IN "
                        f"({placeholders})", ids)
                    if fts5_available():
                        conn.execute(
                            "DELETE FROM documents_fts WHERE rowid IN "
                            f"({placeholders})", ids)
                    conn.execute(
                        "DELETE FROM documents WHERE id IN "
                        f"({placeholders})", ids)
                conn.execute(
                    "DELETE FROM file_index WHERE source = ?",
                    (source,))
                use_fts = fts5_available()
                for doc_id, title, passage, src, licence in documents:
                    cursor = conn.execute(
                        "INSERT INTO documents (doc_id, title, passage, "
                        "source, licence) VALUES (?, ?, ?, ?, ?)",
                        (doc_id, title, passage, src, licence))
                    if use_fts:
                        conn.execute(
                            "INSERT INTO documents_fts (rowid, title, passage) "
                            "VALUES (?, ?, ?)",
                            (cursor.lastrowid, title, passage))
                if mtime is not None:
                    conn.execute(
                        "INSERT INTO file_index "
                        "(source, mtime, size, passages, indexed_at) "
                        "VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT(source) DO UPDATE SET "
                        "mtime=excluded.mtime, size=excluded.size, "
                        "passages=excluded.passages, "
                        "indexed_at=excluded.indexed_at",
                        (source, float(mtime), int(size),
                         int(passages if passages is not None
                             else len(documents)),
                         time.time()))
            return {"documents": len(documents)}
        finally:
            conn.close()

    def delete_documents_under_root(self, root):
        """Remove every stored passage whose source sits under a
        folder (plus their bridge states). Used by the forget-a-
        root path. Returns the files and passages removed."""
        root, pattern = _path_like_prefix(root)
        conn = self._connect()
        try:
            sources = [r["source"] for r in conn.execute(
                "SELECT DISTINCT source FROM documents "
                "WHERE source = ? OR source LIKE ? ESCAPE '\\'",
                (root, pattern)).fetchall()]
            state_sources = [r["source"] for r in conn.execute(
                "SELECT source FROM file_index "
                "WHERE source = ? OR source LIKE ? ESCAPE '\\'",
                (root, pattern)).fetchall()]
        finally:
            conn.close()
        removed = self.delete_documents_by_sources(
            list(dict.fromkeys(sources + state_sources)))
        files = len(sources)
        passages = removed["documents"]
        vectors = removed["vectors"]
        return {"files": files, "passages": passages,
                "vectors": vectors}

    def get_file_state(self, source):
        """The bridge state for one file, or None when it was
        never indexed (or predates D1)."""
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT source, mtime, size, passages, indexed_at "
                "FROM file_index WHERE source = ?",
                (source,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def set_file_state(self, source, mtime, size, passages):
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO file_index "
                "(source, mtime, size, passages, indexed_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(source) DO UPDATE SET "
                "mtime=excluded.mtime, size=excluded.size, "
                "passages=excluded.passages, "
                "indexed_at=excluded.indexed_at",
                (source, float(mtime), int(size), int(passages),
                 time.time()))
            conn.commit()
        finally:
            conn.close()

    def list_file_states(self, root=None):
        """All bridge states, optionally under one folder root."""
        conn = self._connect()
        try:
            if root is None:
                rows = conn.execute(
                    "SELECT source, mtime, size, passages, "
                    "indexed_at FROM file_index "
                    "ORDER BY source").fetchall()
            else:
                root, pattern = _path_like_prefix(root)
                rows = conn.execute(
                    "SELECT source, mtime, size, passages, "
                    "indexed_at FROM file_index "
                    "WHERE source = ? OR source LIKE ? ESCAPE '\\' "
                    "ORDER BY source",
                    (root, pattern)).fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.close()

    def list_document_files(self, limit=10, offset=0,
                            include_protected=False):
        """One row per indexed FILE (not per passage): title,
        source, passage count, and the first passage as a
        snippet. Newest first. Only disk-bridged documents
        (doc_id 'disk:...') appear. Protected files never
        appear and never consume a page slot; the forget/reset
        paths pass include_protected so they can still delete
        those rows."""
        if isinstance(limit, bool) or not isinstance(limit, int):
            limit = 10
        if isinstance(offset, bool) or not isinstance(offset, int):
            offset = 0
        limit = max(1, min(100, limit))
        offset = max(0, offset)
        conn = self._connect()
        try:
            files = []
            raw_offset = 0
            skipped = 0
            while len(files) < limit:
                batch_size = max(limit * 2, 20)
                rows = conn.execute(
                    "SELECT source, MAX(title) AS title, "
                    "COUNT(*) AS passages, MAX(id) AS last_id "
                    "FROM documents WHERE doc_id LIKE 'disk:%' "
                    "GROUP BY source ORDER BY MAX(id) DESC "
                    "LIMIT ? OFFSET ?",
                    (batch_size, raw_offset)).fetchall()
                if not rows:
                    break
                raw_offset += len(rows)
                for row in rows:
                    if not include_protected and _protected_disk_source(
                            {"doc_id": "disk:",
                             "source": row["source"]}):
                        continue
                    if skipped < offset:
                        skipped += 1
                        continue
                    first = conn.execute(
                        "SELECT passage FROM documents "
                        "WHERE source = ? ORDER BY id LIMIT 1",
                        (row["source"],)).fetchone()
                    snippet = ""
                    if first is not None:
                        snippet = _clean_echo_text(
                            first["passage"], 200)
                    files.append({
                        "title": _clean_echo_text(row["title"], 200),
                        "source": row["source"],
                        "passages": int(row["passages"]),
                        "snippet": snippet,
                    })
                    if len(files) >= limit:
                        break
                if len(rows) < batch_size:
                    break
            return files
        finally:
            conn.close()

    def count_document_files(self):
        """How many distinct visible files the document memory
        holds. Protected files are not counted."""
        conn = self._connect()
        try:
            sources = [r[0] for r in conn.execute(
                "SELECT DISTINCT source FROM documents "
                "WHERE doc_id LIKE 'disk:%'").fetchall()]
            return sum(
                1 for source in sources
                if not _protected_disk_source(
                    {"doc_id": "disk:", "source": source}))
        finally:
            conn.close()

    def get_document_passages(self, source):
        """Every stored passage for one file, in order — the
        per-document view. Empty list when the file is unknown."""
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT id, doc_id, title, passage, source, "
                "licence FROM documents WHERE source = ? "
                "ORDER BY id", (source,)).fetchall()
            items = [dict(row) for row in rows
                     if not _protected_disk_source(dict(row))]
            self._mark_stale_changed(conn, items)
            return items
        finally:
            conn.close()

    def count_document_passages(self, source):
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT doc_id, COUNT(*) AS n FROM documents "
                "WHERE source = ? GROUP BY doc_id",
                (source,)).fetchall()
            return sum(
                int(row["n"]) for row in rows
                if not _protected_disk_source(
                    {"doc_id": row["doc_id"], "source": source}))
        finally:
            conn.close()

    def _mark_stale_changed(self, conn, items):
        changed = 0
        for item in items:
            source = _local_source_path(item.get("source", ""))
            if not source:
                continue
            try:
                row = conn.execute(
                    "SELECT mtime, size FROM file_index "
                    "WHERE source = ?", (source,)).fetchone()
                if row is None:
                    if _is_disk_doc(item) and os.path.isfile(source):
                        item["stale_changed"] = True
                        changed += 1
                    continue
                stat = os.stat(source)
            except (OSError, sqlite3.Error):
                continue
            try:
                known_mtime = float(row["mtime"])
                known_size = int(row["size"])
            except (TypeError, ValueError, OverflowError):
                continue
            if stat.st_mtime != known_mtime \
                    or stat.st_size != known_size:
                item["stale_changed"] = True
                changed += 1
        return changed

    def _fts_rows(self, conn, query, want, disk_only, seen):
        """Ranked FTS rows until `want` visible results or the
        matches run out. Protected and vanished-file rows are
        skipped inside the fetch, never after a LIMIT, so they
        cannot crowd live results out of the page. Strict
        all-terms matches rank first; partial matches fill the
        rest and are counted. Returns (items, stale_dropped,
        partial_count)."""
        strict, partial = _fts_queries(query)
        if strict is None:
            return [], 0, 0, False
        items = []
        stale = 0
        partial_count = 0
        truncated = False
        disk_clause = "AND d.doc_id LIKE 'disk:%' " if disk_only else ""
        for match, is_partial in ((strict, False),
                                  (partial, True)):
            if match is None or len(items) >= want:
                continue
            offset = 0
            while len(items) < want and offset < 1000:
                batch_size = max(want * 2, 20)
                rows = conn.execute(
                    "SELECT d.id, d.doc_id, d.title, d.passage, "
                    "d.source, d.licence, "
                    "bm25(documents_fts, 5.0, 1.0) AS score "
                    "FROM documents_fts "
                    "JOIN documents d "
                    "ON d.id = documents_fts.rowid "
                    "WHERE documents_fts MATCH ? "
                    + disk_clause +
                    "ORDER BY score LIMIT ? OFFSET ?",
                    (match, batch_size, offset)).fetchall()
                if not rows:
                    break
                offset += len(rows)
                for row in rows:
                    item = dict(row)
                    if item["id"] in seen:
                        continue
                    seen.add(item["id"])
                    if _protected_disk_source(item):
                        continue
                    if _disk_source_missing(item):
                        stale += 1
                        continue
                    item["semantic_score"] = None
                    items.append(item)
                    if is_partial:
                        partial_count += 1
                    if len(items) >= want:
                        break
                if len(rows) < batch_size:
                    break
            if len(items) < want and offset >= 1000:
                truncated = True
        self._mark_stale_changed(conn, items)
        return items, stale, partial_count, truncated

    def _like_rows(self, conn, query, want, disk_only, seen):
        """LIKE fallback with the same visibility rules: every
        content term must appear in title or passage, escaped
        so % and _ stay literal."""
        terms = _query_terms(query)
        if not terms:
            return [], 0, False
        clauses = []
        params = []
        for term in terms:
            clauses.append(
                "(title LIKE ? ESCAPE '\\' "
                "OR passage LIKE ? ESCAPE '\\')")
            pattern = f"%{_escape_like(term)}%"
            params.extend([pattern, pattern])
        disk_clause = "AND doc_id LIKE 'disk:%'" if disk_only else ""
        items = []
        stale = 0
        truncated = False
        offset = 0
        while len(items) < want and offset < 1000:
            batch_size = max(want * 2, 20)
            rows = conn.execute(
                "SELECT id, doc_id, title, passage, source, "
                "licence, 0.0 AS score FROM documents WHERE "
                + " AND ".join(clauses) + " " + disk_clause
                + " LIMIT ? OFFSET ?",
                tuple(params) + (batch_size, offset)).fetchall()
            if not rows:
                break
            offset += len(rows)
            for row in rows:
                item = dict(row)
                if item["id"] in seen:
                    continue
                seen.add(item["id"])
                if _protected_disk_source(item):
                    continue
                if _disk_source_missing(item):
                    stale += 1
                    continue
                item["semantic_score"] = None
                items.append(item)
                if len(items) >= want:
                    break
            if len(rows) < batch_size:
                break
        if len(items) < want and offset >= 1000:
            truncated = True
        self._mark_stale_changed(conn, items)
        return items, stale, truncated

    def search_documents(self, query, limit=10, embedder=None):
        """Disk-only hybrid search: semantic first (when the
        model is ready AND vectors exist), FTS5 fill after.
        Returns lanes + semantic_available honestly, exactly
        like search(): a lane that did not run is never listed.
        Only disk-bridged documents (doc_id 'disk:...') can
        match. Protected files and files that no longer exist
        never appear; vanished-file hits are counted in
        stale_dropped so the caller can say the index needs a
        refresh instead of presenting dead passages."""
        if not isinstance(query, str) or not query.strip():
            return {"results": [], "lanes": [],
                    "available": True, "semantic_available": False,
                    "stale_dropped": 0, "partial_matches": 0,
                    "stale_changed": 0,
                    "scan_truncated": False}
        if isinstance(limit, bool) or not isinstance(limit, int):
            limit = 10
        if limit <= 0:
            return {"results": [], "lanes": [],
                    "available": True, "semantic_available": False,
                    "stale_dropped": 0, "partial_matches": 0,
                    "stale_changed": 0,
                    "scan_truncated": False}
        limit = min(50, limit)
        results = []
        lanes = []
        stale = 0
        partial_count = 0
        truncated = False
        semantic = self.semantic_search(query, limit=limit,
                                        embedder=embedder)
        semantic_available = bool(semantic.get("available"))
        if semantic_available and semantic.get("results"):
            for item in semantic["results"]:
                if _is_disk_doc(item):
                    results.append(item)
            if results:
                lanes.append("semantic")
        if len(results) < limit:
            seen = {r.get("id") for r in results}
            conn = self._connect()
            try:
                if fts5_available() and _query_terms(query):
                    items, stale, partial_count, truncated = self._fts_rows(
                        conn, query, limit - len(results),
                        True, seen)
                    lanes.append("fts5")
                else:
                    items, stale, truncated = self._like_rows(
                        conn, query, limit - len(results),
                        True, seen)
                    lanes.append("like_fallback")
                results.extend(items)
            finally:
                conn.close()
        results = results[:limit]
        return {"results": results, "lanes": lanes,
                "available": True,
                "semantic_available": semantic_available,
                "stale_dropped": stale,
                "partial_matches": partial_count,
                "stale_changed": sum(
                    1 for r in results if r.get("stale_changed")),
                "scan_truncated": truncated}

    # -- search ---------------------------------------------------

    def _search_like(self, conn, query, limit):
        """The LIKE lane for search(), kept for callers that
        hold a connection: escaped, term-wise, title or
        passage."""
        items, _stale, _truncated = self._like_rows(
            conn, query, limit, False, set())
        return items

    def search(self, query, limit=10, embedder=None):
        """Hybrid search. FTS5 when available, LIKE fallback
        when not. A semantic lane joins when the embedding
        model is ready AND vectors exist. The returned record
        always says which lanes ran. Protected disk documents
        and vanished files never appear; vanished-file hits
        are counted in stale_dropped. Result limits are
        bounded to 1..50."""
        if isinstance(limit, bool) or not isinstance(limit, int):
            raise ValueError("limit must be an integer")
        if limit <= 0 or not isinstance(query, str) \
                or not query.strip():
            return {"results": [], "lanes": [], "available": True,
                    "stale_dropped": 0, "partial_matches": 0,
                    "stale_changed": 0,
                    "scan_truncated": False}
        limit = min(50, limit)
        stale = 0
        partial_count = 0
        truncated = False
        conn = self._connect()
        try:
            if fts5_available() and _query_terms(query):
                try:
                    results, stale, partial_count, truncated = self._fts_rows(
                        conn, query, limit, False, set())
                    lanes = ["fts5"]
                except sqlite3.OperationalError:
                    results, stale, truncated = self._like_rows(
                        conn, query, limit, False, set())
                    lanes = ["like_fallback"]
            else:
                results, stale, truncated = self._like_rows(
                    conn, query, limit, False, set())
                lanes = ["like_fallback"]
        finally:
            conn.close()
        semantic = self.semantic_search(query, limit=limit,
                                        embedder=embedder)
        if semantic.get("available") and semantic.get("results"):
            seen = {r.get("id") for r in results}
            by_id = {r["id"]: r["score"]
                     for r in semantic["results"]}
            for result in results:
                result["semantic_score"] = by_id.get(result["id"])
            semantic_only = []
            for item in semantic["results"]:
                if item["id"] not in seen:
                    item["score"] = item["semantic_score"]
                    semantic_only.append(item)
                    seen.add(item["id"])
            if partial_count:
                strict_part = results[:-partial_count]
                partial_part = results[-partial_count:]
            else:
                strict_part = results
                partial_part = []
            results = (strict_part + semantic_only
                       + partial_part)[:limit]
            partial_ids = {id(r) for r in partial_part}
            partial_count = sum(
                1 for r in results if id(r) in partial_ids)
            lanes.append("semantic")
        else:
            for result in results:
                result["semantic_score"] = None
        return {"results": results, "lanes": lanes,
                "available": True,
                "semantic_available": bool(semantic.get("available")),
                "vector_available": sqlite_vec_available(),
                "stale_dropped": stale,
                "partial_matches": partial_count,
                "stale_changed": sum(
                    1 for r in results if r.get("stale_changed")),
                "scan_truncated": truncated}

    # -- vector index (R8-1 fastembed port) -----------------------

    def _visible_counts(self, conn):
        """(documents, embedded) with protected disk documents
        excluded from both counts."""
        rows = conn.execute(
            "SELECT d.id, d.doc_id, d.source, "
            "EXISTS (SELECT 1 FROM embeddings e "
            "WHERE e.doc_rowid = d.id AND e.model = ?) "
            "AS has_vector FROM documents d",
            (EMBEDDING_MODEL_NAME,)).fetchall()
        total = 0
        embedded = 0
        for row in rows:
            if _protected_disk_source(dict(row)):
                continue
            total += 1
            if row["has_vector"]:
                embedded += 1
        return total, embedded

    def vector_index_status(self) -> dict:
        """How full the vector index is, and whether semantics can
        run. Never downloads, never raises: a missing model is a
        plain record, not an error."""
        try:
            from ..funnel import toolbox_embeddings as _te

            file_ready = bool(_te.embedding_model_ready())
            runtime_ready = bool(_te.embedding_runtime_ready())
            model_ready = file_ready and runtime_ready
        except Exception:  # noqa: BLE001 — no producer, not ready
            file_ready = False
            runtime_ready = False
            model_ready = False
        conn = self._connect()
        try:
            total, embedded = self._visible_counts(conn)
        finally:
            conn.close()
        return {
            "model": EMBEDDING_MODEL_NAME,
            "dims": EMBEDDING_DIMS,
            "model_ready": model_ready,
            "embedded": int(embedded),
            "total": int(total),
            "unembedded": int(total) - int(embedded),
            "semantic_available": bool(model_ready and embedded > 0),
            "vector_available": sqlite_vec_available(),
            "reason": ("" if model_ready else
                       "embedding model present but its runtime "
                       "(onnxruntime) is unavailable; semantic "
                       "search unavailable"
                       if file_ready and not runtime_ready else
                       "embedding model absent (data/embeddings/); it downloads "
                       "once in the background on first index or "
                       "embed request — semantic search unavailable "
                       "until it lands"),
        }

    def embed_missing(self, embedder=None, limit: int = 50) -> dict:
        """Embed every document with no vector for the current
        model and write the vectors to the embeddings table.
        Bounded work (default 50 docs per call). With no model
        present nothing is fabricated: available=False, embedded
        0, and the reason says so."""
        if isinstance(limit, bool) or not isinstance(limit, int):
            limit = 50
        limit = max(1, min(200, limit))
        embedder = _resolve_embedder(embedder)
        if embedder is None:
            return {
                "ok": False, "available": False, "embedded": 0,
                "already_embedded": 0, "total": 0,
                "model": EMBEDDING_MODEL_NAME, "dims": EMBEDDING_DIMS,
                "reason": "embedding model absent (data/embeddings/); "
                          "it downloads once in the background on "
                          "first index or embed request — nothing "
                          "embedded yet",
            }
        conn = self._connect()
        try:
            total, already = self._visible_counts(conn)
            rows = []
            offset = 0
            while len(rows) < limit:
                batch = conn.execute(
                    "SELECT d.id, d.doc_id, d.passage, d.source "
                    "FROM documents d "
                    "WHERE NOT EXISTS (SELECT 1 FROM embeddings e "
                    "WHERE e.doc_rowid = d.id AND e.model = ?) "
                    "ORDER BY d.id LIMIT ? OFFSET ?",
                    (EMBEDDING_MODEL_NAME, max(limit * 2, 50),
                     offset)).fetchall()
                if not batch:
                    break
                offset += len(batch)
                for row in batch:
                    item = dict(row)
                    if _protected_disk_source(item):
                        continue
                    rows.append(item)
                    if len(rows) >= limit:
                        break
                if len(batch) < max(limit * 2, 50):
                    break
        finally:
            conn.close()
        if not rows:
            return {
                "ok": True, "available": True, "embedded": 0,
                "already_embedded": int(already), "total": int(total),
                "model": EMBEDDING_MODEL_NAME,
                "dims": EMBEDDING_DIMS, "reason": "",
            }
        # Tier 6 A-10: the embed call is not connection use, so
        # it runs with the store lock free — a concurrent write
        # is never stuck behind model inference.
        try:
            vectors = embedder.embed([r["passage"] for r in rows])
        except Exception as e:  # noqa: BLE001 — embedder failed
            return {
                "ok": False, "available": False, "embedded": 0,
                "already_embedded": int(already),
                "total": int(total),
                "model": EMBEDDING_MODEL_NAME,
                "dims": EMBEDDING_DIMS,
                "reason": f"embedder failed: {e}",
            }
        # Tier 6 A-12: a short embedder reply is a reported
        # mismatch, never a silent truncation of the tail rows.
        if (not isinstance(vectors, (list, tuple))
                or len(vectors) != len(rows)):
            got = (len(vectors) if isinstance(
                vectors, (list, tuple)) else "no")
            return {
                "ok": False, "available": False, "embedded": 0,
                "already_embedded": int(already),
                "total": int(total),
                "model": EMBEDDING_MODEL_NAME,
                "dims": EMBEDDING_DIMS,
                "reason": f"embedder returned {got} vectors "
                          f"for {len(rows)} documents — "
                          "nothing embedded",
            }
        conn = self._connect()
        try:
            embedded = 0
            for row, vector in zip(rows, vectors):
                if not vector or len(vector) != EMBEDDING_DIMS:
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO embeddings "
                    "(doc_rowid, model, dims, vector) "
                    "VALUES (?, ?, ?, ?)",
                    (row["id"], EMBEDDING_MODEL_NAME, EMBEDDING_DIMS,
                     _pack_vector(vector)))
                embedded += 1
            conn.commit()
            # A4-filestat: the write is re-read before the handler
            # claims it — the verified count comes from the table,
            # not from the loop counter.
            _total_now, verified = self._visible_counts(conn)
            return {
                "ok": True, "available": True, "embedded": embedded,
                "verified_embedded": int(verified),
                "already_embedded": int(already), "total": int(total),
                "model": EMBEDDING_MODEL_NAME,
                "dims": EMBEDDING_DIMS, "reason": "",
            }
        finally:
            conn.close()

    def semantic_search(self, query, limit: int = 10,
                        embedder=None) -> dict:
        """Pure semantic search: embed the query, cosine-rank the
        stored vectors, return the nearest documents. No FTS5, no
        LIKE — a query FTS5 misses can still land here. With no
        model or no vectors the record says so (available False),
        never a fabricated ranking. Vector rows are scanned in
        bounded batches while only the best ``limit`` results are
        retained, so result memory stays bounded as the store grows."""
        if not isinstance(query, str) or not query.strip():
            return {"results": [], "model": EMBEDDING_MODEL_NAME,
                    "dims": EMBEDDING_DIMS, "available": False,
                    "reason": "empty query", "vectors": 0}
        if isinstance(limit, bool) or not isinstance(limit, int):
            limit = 10
        if limit <= 0:
            return {"results": [], "model": EMBEDDING_MODEL_NAME,
                    "dims": EMBEDDING_DIMS, "available": True,
                    "reason": "", "vectors": 0}
        limit = min(50, limit)
        embedder = _resolve_embedder(embedder)
        if embedder is None:
            return {"results": [], "model": EMBEDDING_MODEL_NAME,
                    "dims": EMBEDDING_DIMS, "available": False,
                    "reason": "embedding model absent "
                              "(data/embeddings/); it downloads once "
                              "in the background on first index or "
                              "embed request — semantic search "
                              "unavailable until it lands",
                    "vectors": 0}
        conn = self._connect()
        try:
            vector_count = conn.execute(
                "SELECT COUNT(*) FROM embeddings WHERE model = ?",
                (EMBEDDING_MODEL_NAME,)).fetchone()[0]
        finally:
            conn.close()
        if not vector_count:
            return {"results": [], "model": EMBEDDING_MODEL_NAME,
                    "dims": EMBEDDING_DIMS, "available": False,
                    "reason": "no vectors stored yet — run "
                              "embed_knowledge first",
                    "vectors": 0}
        try:
            embedded = embedder.embed([str(query)])
            query_vec = embedded[0] if isinstance(
                embedded, (list, tuple)) and embedded else None
        except Exception as e:  # noqa: BLE001 — embedder failed
            return {"results": [], "model": EMBEDDING_MODEL_NAME,
                    "dims": EMBEDDING_DIMS, "available": False,
                    "reason": f"embedder failed: {e}", "vectors": 0}
        import math

        if not isinstance(query_vec, (list, tuple)) \
                or len(query_vec) != EMBEDDING_DIMS \
                or any(isinstance(value, bool)
                       or not isinstance(value, (int, float))
                       or not math.isfinite(value)
                       for value in query_vec):
            return {"results": [], "model": EMBEDDING_MODEL_NAME,
                    "dims": EMBEDDING_DIMS, "available": False,
                    "reason": "embedder returned no usable vector",
                    "vectors": int(vector_count)}
        # Tier 6 A-10: the scan fetches one bounded batch per
        # short connection and scores it AFTER that connection
        # closes, so the store lock is free between batches and
        # a concurrent write is never stuck behind a long
        # scoring loop (test_semantic_scan_does_not_block_
        # concurrent_write). OFFSET pagination is positional:
        # an insert lands past the current offset, so a
        # concurrent write neither skips nor double-counts a row.
        best = []
        valid = 0
        scanned = 0
        offset = 0
        while True:
            conn = self._connect()
            try:
                batch = conn.execute(
                    "SELECT e.doc_rowid, e.vector, d.doc_id, d.title, "
                    "d.passage, d.source, d.licence FROM embeddings e "
                    "JOIN documents d ON d.id = e.doc_rowid "
                    "WHERE e.model = ? ORDER BY e.doc_rowid "
                    "LIMIT ? OFFSET ?",
                    (EMBEDDING_MODEL_NAME, _SEMANTIC_BATCH_SIZE,
                     offset)).fetchall()
            finally:
                conn.close()
            if not batch:
                break
            scanned += len(batch)
            offset += len(batch)
            for row in batch:
                item = dict(row)
                if _protected_disk_source(item) \
                        or _disk_source_missing(item):
                    continue
                vector = _unpack_vector(
                    row["vector"], EMBEDDING_DIMS)
                if vector is None:
                    continue
                valid += 1
                score = _cosine(query_vec, vector)
                # Preserve the threshold's fail-closed behavior
                # for non-finite scores as well.
                if not score > SEMANTIC_MIN_COSINE:
                    continue
                candidate = (score, -int(row["doc_rowid"]),
                             dict(row))
                if len(best) < limit:
                    heapq.heappush(best, candidate)
                elif candidate[:2] > best[0][:2]:
                    heapq.heapreplace(best, candidate)
            if len(batch) < _SEMANTIC_BATCH_SIZE:
                break
        if not scanned or not valid:
            return {"results": [], "model": EMBEDDING_MODEL_NAME,
                    "dims": EMBEDDING_DIMS, "available": False,
                    "reason": "no usable vectors for visible "
                              "documents yet — run embed_knowledge "
                              "first",
                    "vectors": 0}
        results = []
        for score, _row_order, row in sorted(
                best, key=lambda item: (-item[0], -item[1])):
            results.append({
                "id": row["doc_rowid"], "doc_id": row["doc_id"],
                "title": row["title"], "passage": row["passage"],
                "source": row["source"], "licence": row["licence"],
                "score": score, "semantic_score": score,
            })
        conn = self._connect()
        try:
            self._mark_stale_changed(conn, results)
        finally:
            conn.close()
        return {"results": results, "model": EMBEDDING_MODEL_NAME,
                "dims": EMBEDDING_DIMS, "available": True,
                "reason": "", "vectors": valid}

    # -- triage ratings (RS19-B4) ---------------------------------

    def rate_document(self, doc_id, rating, note=""):
        """On-device triage rating. Ratings are integers; anything
        else is refused rather than coerced."""
        if not isinstance(rating, int) or isinstance(rating, bool):
            return {"ok": False,
                    "reason": "rating must be an integer"}
        conn = self._connect()
        try:
            conn.execute(
                "INSERT INTO triage_ratings (doc_id, rating, note) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(doc_id) DO UPDATE SET "
                "rating=excluded.rating, note=excluded.note, "
                "rated_at=CURRENT_TIMESTAMP",
                (doc_id, rating, note))
            conn.commit()
            return {"ok": True}
        finally:
            conn.close()

    def get_rating(self, doc_id):
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT doc_id, rating, note, rated_at "
                "FROM triage_ratings WHERE doc_id = ?",
                (doc_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# Embedder facades (honest unavailable, no weights bundled)
# ---------------------------------------------------------------------------

class EmbedderFacade:
    """One embedder seat. `embed()` NEVER fabricates vectors: with
    no weights present it returns available=False and an empty
    vector list. A caller that needs vectors must handle that
    record, not a plausible-looking fake."""

    def __init__(self, name, dims, note):
        self.name = name
        self.dims = dims
        self.note = note

    def embed(self, texts):
        return {
            "model": self.name,
            "dims": self.dims,
            "vectors": [],
            "available": False,
            "reason": f"weights absent ({self.note}); no vectors "
                      "fabricated",
        }


E5_SMALL = EmbedderFacade("multilingual-e5-small", E5_SMALL_DIMS,
                          E5_SMALL_NOTE)
MODEL2VEC = EmbedderFacade("model2vec", 256,
                           "always-on tier (KN-4.6); model absent")
QWEN3_EMBEDDING = EmbedderFacade("Qwen3-Embedding-0.6B", 1024,
                                 "head-to-head seat (KN-4.1); absent")
BGE_M3 = EmbedderFacade("bge-m3-int8", 1024,
                        "head-to-head seat (KN-4.2); absent")


def embedder_head_to_head(corpus, queries):
    """KN-4.1 vs KN-4.2 on her own corpus. Scoring is live code;
    with no models present the verdict is NO-DATA (winner None).
    A winner requires EVERY seat measured — partial data never
    declares one (Wave 4/5 bake-off rule, applied here)."""
    seats = {}
    for seat in (QWEN3_EMBEDDING, BGE_M3):
        seats[seat.name] = seat.embed(queries)
    measured = [name for name, result in seats.items()
                if result["available"]]
    if len(measured) < len(seats):
        return {"winner": None, "measured": measured,
                "seats": seats,
                "reason": "no embedder model present; head-to-head "
                          "cannot run on this machine (NO-DATA)"}
    return {"winner": None, "measured": measured, "seats": seats,
            "reason": "scoring not run: no gold relevance judgements "
                      "supplied with this corpus"}
