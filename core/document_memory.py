"""Darwin D1 — document memory: the bridge from the disk index
into the KnowledgeStore.

The two substrates existed but were disconnected: core/disk_index.py
holds a ranked FTS5 index over user-chosen folders (keyword-only),
and core/memory/knowledge.py holds documents + vectors with a real
semantic lane (nothing ever fed disk files into it). This module
connects them: every file the disk index walks is also written to
the KnowledgeStore as chunked passages (doc_id ``disk:<hash>:<n>``),
so the same folder is searchable by meaning (``search_documents``)
and listed on the Memory page (``list_documents``).

Scope (brief ruling 3): text first — plain text plus Office
documents through the existing extraction path
(core/desktop/document_convert.py, proven real) and PDFs through
pypdf. Scanned documents and photos need OCR, and OCR is HELD:
``ocr_file`` (Tesseract via pytesseract) is unproven in the lab
(no pytesseract, no tesseract binary), so image files are skipped
with a named reason, never faked as indexed.

Discipline: opt-in stands — only user-chosen roots, no watcher,
no whole-disk sweep, documents never leave the PC. Incremental
like the disk index (a file is re-read only when its mtime or
size changed; vanished files leave both stores). The embedding
model is fetched once, free, in the background (10e R2 — the
first index or an explicit embed request starts the download;
this module itself never downloads or bundles weights);
embedding runs through the KnowledgeStore's ``embed_missing``
(bounded, 50/call), which is honest when the model is absent.
"""

import hashlib
import math
import os
import re
from pathlib import Path

from .disk_index import (
    INDEX_OPERATION_LOCK, _load_roots, _readable_text,
    _readable_text_reason, index_files, remove_file, remove_root)
from .memory.knowledge import KnowledgeStore

# Plain text: mirrors disk_index._INDEX_EXTS — the FTS index and
# the document memory read the same files. Pinned by the D1 suite:
# if either side drifts, the test fails.
TEXT_EXTS = frozenset(
    {".txt", ".md", ".py", ".log", ".json", ".csv", ".ini"})
# Office, through the existing document_convert path (proven real).
OFFICE_EXTS = frozenset({".docx", ".pptx", ".xlsx"})
# PDFs, through pypdf (read_pdf_text's engine).
PDF_EXTS = frozenset({".pdf"})
# Images: OCR-held — skipped with a named reason, never indexed.
IMAGE_EXTS = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp",
     ".tif", ".tiff"})
DOCUMENT_EXTS = TEXT_EXTS | OFFICE_EXTS | PDF_EXTS | IMAGE_EXTS

# Passages are capped so one huge file cannot flood the store with
# a single row, and so a semantic hit points at a readable chunk.
CHUNK_CHARS = 2000
# A file larger than this is skipped, the same cap the disk index
# applies to text (its _readable_text enforces it for text; the
# Office/PDF legs enforce it here).
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_EXTRACT_CHARS = 2 * 1024 * 1024
MAX_PDF_PAGES = 2000

OCR_HELD_REASON = (
    "images are not indexed yet — OCR (Tesseract) is not "
    "available in this build, so scanned documents and photos "
    "are held, not faked as indexed")

# The owner's own files carry no third-party licence; "local"
# marks the provenance as this machine's documents.
LOCAL_LICENCE = "local"


_STORE_CACHE: dict[str, KnowledgeStore] = {}
_STORE_CACHE_MAX = 8


def _store(db_path=None):
    from .memory.knowledge import knowledge_db_path

    key = os.path.abspath(str(db_path or knowledge_db_path()))
    store = _STORE_CACHE.pop(key, None)
    if store is not None and not os.path.exists(key):
        store.close()
        store = None
    if store is None:
        store = KnowledgeStore(db_path=db_path)
    _STORE_CACHE[key] = store
    while len(_STORE_CACHE) > _STORE_CACHE_MAX:
        oldest_key = next(iter(_STORE_CACHE))
        if oldest_key == key:
            break
        _STORE_CACHE.pop(oldest_key).close()
    return store


def _is_protected(path) -> bool:
    from .funnel.tools_gate_paths import _is_protected_path

    return _is_protected_path(str(path))


def _path_text(path):
    if isinstance(path, os.PathLike):
        path = os.fspath(path)
    if not isinstance(path, str) or not path.strip():
        return None
    return path


def _expand_path_text(text):
    from .funnel.tools_gate_paths import _expand_env_vars

    return os.path.expanduser(_expand_env_vars(text))


def _normalise_spelling(text):
    expanded = _expand_path_text(text)
    drive, tail = os.path.splitdrive(expanded)
    parts = []
    for part in re.split(r"[\\/]+", tail):
        if part in ("", "."):
            continue
        cleaned = part.rstrip(" .") if part.strip(" .") else part
        parts.append(cleaned or part)
    if tail.startswith(("/", "\\")):
        joined = os.sep + os.sep.join(parts)
    else:
        joined = os.sep.join(parts) or "."
    return drive + joined


def _resolve_spelling(text):
    expanded = _expand_path_text(text)
    if os.path.lexists(expanded):
        return expanded
    return _normalise_spelling(text)


def _compare_key(text):
    return _normalise_spelling(str(text)).replace(
        "\\", "/").casefold()


def _stored_sources(store):
    sources = []
    seen = set()
    offset = 0
    while True:
        batch = store.list_document_files(
            limit=100, offset=offset, include_protected=True)
        if not batch:
            break
        for entry in batch:
            source = entry.get("source")
            if isinstance(source, str) and source not in seen:
                seen.add(source)
                sources.append(source)
        offset += len(batch)
    for state in store.list_file_states():
        source = state.get("source")
        if isinstance(source, str) and source not in seen:
            seen.add(source)
            sources.append(source)
    return sources


def _matching_stored(store, source):
    variants = {_compare_key(source),
                _compare_key(os.path.realpath(source))}
    exact = [stored for stored in _stored_sources(store)
             if stored == source]
    if exact:
        return exact
    return [stored for stored in _stored_sources(store)
            if _compare_key(stored) in variants]


def _stored_under(store, folder):
    keys = {_compare_key(folder),
            _compare_key(os.path.realpath(folder))}
    matched = []
    for stored in _stored_sources(store):
        key = _compare_key(stored)
        if any(key == root or key.startswith(
                root if root.endswith("/") else root + "/")
               for root in keys):
            matched.append(stored)
    return matched


def _is_filesystem_root(text):
    cleaned = str(text or "").strip()
    if re.fullmatch(r"[A-Za-z]:[\\/]?", cleaned):
        return True
    drive, tail = os.path.splitdrive(cleaned)
    if drive and tail in ("", "/", "\\"):
        return True
    return cleaned in ("/", "\\")


def _finite_stat_number(value):
    if isinstance(value, bool) \
            or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, ValueError):
        return False


def _visible_passage_total(store):
    total = 0
    offset = 0
    while True:
        batch = store.list_document_files(limit=100, offset=offset)
        if not batch:
            break
        for entry in batch:
            passages = entry.get("passages")
            if isinstance(passages, int) \
                    and not isinstance(passages, bool) \
                    and passages > 0:
                total += passages
        offset += len(batch)
    return total


def doc_id_for(source, index):
    """Stable id for one chunk: the file's path hash + chunk
    number. The same file re-indexed after an edit gets the same
    ids, so a re-sync replaces rather than duplicates. B-L11(d):
    the path is normalised + casefolded before hashing, so the
    same file spelled with different case (or separators)
    yields one id, not duplicate passages."""
    norm = os.path.normpath(str(source)).casefold()
    digest = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
    return f"disk:{digest}:{index}"


def chunk_text(text):
    """Split text into passages of at most CHUNK_CHARS, at
    paragraph boundaries where possible; a single paragraph
    longer than the cap is hard-split. Empty passages are
    dropped."""
    if not isinstance(text, str) or not text.strip():
        return []
    chunks = []
    current = ""
    normalised = text.replace("\r\n", "\n").replace("\r", "\n")
    for paragraph in normalised.split("\n\n"):
        paragraph = paragraph.strip()
        if not paragraph:
            continue
        while len(paragraph) > CHUNK_CHARS:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(paragraph[:CHUNK_CHARS])
            paragraph = paragraph[CHUNK_CHARS:].strip()
        if not paragraph:
            continue
        if current and len(current) + 2 + len(paragraph) > CHUNK_CHARS:
            chunks.append(current)
            current = paragraph
        elif current:
            current = current + "\n\n" + paragraph
        else:
            current = paragraph
    if current:
        chunks.append(current)
    return chunks


def extract_file_text(path):
    """One file's text, or (None, reason) with the reason it was
    skipped. Text uses the disk index's own reader (same cap,
    same binary probe); Office uses document_convert; PDFs use
    pypdf; images are OCR-held; anything else is unsupported."""
    path_text = _path_text(path)
    if path_text is None:
        return None, "no file given"
    path = Path(_resolve_spelling(path_text))
    if _is_protected(path):
        return None, "protected file - never indexed"
    suffix = Path(path.name.rstrip(" .")).suffix.lower()
    if suffix in TEXT_EXTS:
        text, reason = _readable_text_reason(path)
        if text is None:
            if reason == "unreadable":
                return None, ("unreadable: the file could not be "
                              "read (locked or no permission)")
            if reason == "vanished":
                return None, "unreadable: the file vanished"
            return None, "binary or larger than 2 MB"
        if not text.strip():
            return None, ("no extractable text: the file is empty "
                          "or whitespace only")
        return text, ""
    if suffix in IMAGE_EXTS:
        return None, OCR_HELD_REASON
    try:
        size = path.stat().st_size
    except OSError as exc:
        return None, f"unreadable: {exc}"
    if size > MAX_FILE_BYTES:
        return None, "larger than 2 MB"
    if suffix in OFFICE_EXTS:
        from .desktop import document_convert

        result = document_convert.convert(path)
        if not isinstance(result, dict) or result.get("ok") is not True:
            reason = result.get("reason") if isinstance(
                result, dict) else None
            return None, str(reason or "Office conversion failed")
        text = result.get("markdown")
        if not isinstance(text, str):
            return None, "Office conversion failed"
        if not text.strip():
            return None, "no extractable text"
        if len(text) > MAX_EXTRACT_CHARS:
            return None, ("extracted text larger than 2 MB of "
                          "characters; the file was not read in "
                          "part or presented as complete")
        return text, ""
    if suffix in PDF_EXTS:
        try:
            from pypdf import PdfReader
        except Exception:  # noqa: BLE001 — engine absent
            return None, ("PDF reading unavailable in this build "
                          "(pypdf not installed)")
        try:
            from . import pdf_common
            import types

            reader, _note, error = pdf_common.open_pdf_reader(
                types.SimpleNamespace(PdfReader=PdfReader), path)
            if error == "encrypted":
                return None, ("PDF is password-protected; its text "
                              "cannot be read without the password")
            if reader is None:
                return None, error or "PDF unreadable"
            total_pages = len(reader.pages)
            if total_pages == 0:
                return None, "no extractable text: the PDF has no pages"
            pages = []
            total_chars = 0
            any_text = False
            for number, page in enumerate(
                    reader.pages[:MAX_PDF_PAGES], start=1):
                try:
                    page_text = page.extract_text() or ""
                except Exception:
                    page_text = (f"[page {number} could not be "
                                 "read; its text is missing]")
                if not isinstance(page_text, str):
                    page_text = (f"[page {number} could not be "
                                 "read; its text is missing]")
                elif not page_text.strip():
                    page_text = (f"[page {number} had no "
                                 "extractable text; it may be "
                                 "blank or scanned]")
                else:
                    any_text = True
                total_chars += len(page_text)
                if total_chars > MAX_EXTRACT_CHARS:
                    return None, ("extracted text larger than 2 MB "
                                  "of characters; the file was not "
                                  "read in part or presented as "
                                  "complete")
                pages.append(page_text)
            if total_pages > MAX_PDF_PAGES:
                pages.append(
                    f"[only the first {MAX_PDF_PAGES} of "
                    f"{total_pages} pages were read; the rest is "
                    "missing]")
        except Exception as exc:
            return None, f"PDF unreadable: {exc}"
        text = "\n".join(pages)
        if not any_text or not text.strip():
            return None, "no extractable text"
        return text, ""
    return None, f"unsupported file type {suffix!r}"


def sync_file(path, stat=None, text=None, db_path=None):
    """Bring one file's stored passages up to date. `text` is the
    already-read text when the caller has it (the disk index's
    text files); otherwise the file is extracted here. Returns a
    record with a status in new / updated / unchanged / skipped
    and the passage count re-read from the store (A4-filestat)."""
    path_text = _path_text(path)
    if path_text is None:
        return {"ok": False, "status": "skipped", "source": "",
                "passages": 0, "reason": "no file given"}
    source = _resolve_spelling(path_text)
    store = _store(db_path=db_path)
    if _is_protected(source):
        removed = store.delete_documents_by_source(source)
        return {"ok": True, "status": "skipped",
                "source": source, "passages": 0,
                "reason": "protected file - never indexed",
                "removed": removed["documents"]}
    try:
        stat = stat if stat is not None else Path(source).stat()
    except OSError as exc:
        return {"ok": False, "status": "skipped",
                "source": source, "passages": 0,
                "reason": f"unreadable: {exc}"}
    mtime = getattr(stat, "st_mtime", None)
    size = getattr(stat, "st_size", None)
    if not _finite_stat_number(mtime) \
            or not _finite_stat_number(size) or size < 0:
        return {"ok": False, "status": "skipped",
                "source": source, "passages": 0,
                "reason": "unreadable: the file's size and "
                          "modified time could not be read"}
    if text is not None:
        suffix = Path(Path(source).name.rstrip(" .")).suffix.lower()
        if not Path(source).is_file() \
                or suffix not in (TEXT_EXTS | OFFICE_EXTS | PDF_EXTS):
            removed = store.delete_documents_by_source(source)
            if suffix in IMAGE_EXTS and Path(source).is_file():
                reason = OCR_HELD_REASON
            elif not Path(source).is_file():
                reason = "not a file - never indexed"
            else:
                reason = f"unsupported file type {suffix!r}"
            return {"ok": True, "status": "skipped",
                    "source": source, "passages": 0,
                    "reason": reason,
                    "removed": removed["documents"]}
    state = store.get_file_state(source)
    if (state is not None
            and state["mtime"] == stat.st_mtime
            and state["size"] == stat.st_size):
        if text is None:
            if store.count_document_passages(source) == int(
                    state["passages"]):
                return {"ok": True, "status": "unchanged",
                        "source": source,
                        "passages": int(state["passages"]),
                        "reason": ""}
        if text is not None:
            stored = [row["passage"] for row in
                      store.get_document_passages(source)]
            if stored == chunk_text(text):
                return {"ok": True, "status": "unchanged",
                        "source": source,
                        "passages": int(state["passages"]),
                        "reason": ""}
    if text is None:
        text, reason = extract_file_text(source)
        if text is None:
            if str(reason).startswith("unreadable"):
                return {"ok": True, "status": "skipped",
                        "source": source,
                        "passages": int(state["passages"])
                        if state is not None else 0,
                        "reason": reason, "removed": 0}
            # Was stored, now unextractable: the stale passages
            # leave the store rather than lying about content
            # that is no longer there.
            removed = store.delete_documents_by_source(source)
            return {"ok": True, "status": "skipped",
                    "source": source, "passages": 0,
                    "reason": reason,
                    "removed": removed["documents"]}
    if text is not None and not isinstance(text, str):
        removed = store.delete_documents_by_source(source)
        return {"ok": True, "status": "skipped",
                "source": source, "passages": 0,
                "reason": "extracted text was not text; "
                          "not indexed",
                "removed": removed["documents"]}
    if isinstance(text, str) and len(text) > MAX_EXTRACT_CHARS:
        removed = store.delete_documents_by_source(source)
        return {"ok": True, "status": "skipped",
                "source": source, "passages": 0,
                "reason": "extracted text larger than 2 MB of "
                          "characters; not indexed in part",
                "removed": removed["documents"]}
    chunks = chunk_text(text)
    if not chunks:
        removed = store.delete_documents_by_source(source)
        return {"ok": True, "status": "skipped",
                "source": source, "passages": 0,
                "reason": "no extractable text",
                "removed": removed["documents"]}
    status = "updated" if state is not None else "new"
    title = Path(source).name
    # B-L11(c): delete-then-add in ONE transaction (plus the
    # bridge state row) — a crash mid-sync can no longer lose
    # the file's passages until the next sync.
    store.replace_documents_by_source(
        source,
        [(doc_id_for(source, index), title, passage, source,
          LOCAL_LICENCE)
         for index, passage in enumerate(chunks)],
        mtime=stat.st_mtime, size=stat.st_size,
        passages=len(chunks))
    verified = store.count_document_passages(source)
    if verified != len(chunks):
        # The write did not land as expected — correct the
        # bridge state to the verified count, never claim more.
        store.set_file_state(source, stat.st_mtime, stat.st_size,
                             verified)
    return {"ok": True, "status": status, "source": source,
            "passages": verified, "reason": ""}


def purge_file(path, db_path=None):
    """Remove one file's stored passages + bridge state.
    Returns the counts actually removed."""
    path_text = _path_text(path)
    if path_text is None:
        return {"ok": False, "source": "", "files": 0,
                "passages": 0, "vectors": 0,
                "reason": "no file given"}
    source = _resolve_spelling(path_text)
    store = _store(db_path=db_path)
    matched = _matching_stored(store, source)
    if len(matched) > 1 and source not in matched:
        return {"ok": False, "source": source, "files": 0,
                "passages": 0, "vectors": 0,
                "reason": "that name matches more than one "
                          "indexed file; nothing was removed",
                "candidates": matched}
    targets = matched or [source]
    removed = store.delete_documents_by_sources(targets)
    return {"ok": True, "source": source,
            "files": 1 if removed["documents"] else 0,
            "passages": removed["documents"],
            "vectors": removed["vectors"]}


def purge_vanished(seen, roots, db_path=None):
    """Remove bridge states for files under the indexed roots
    that the walk did not see (vanished since the last index).
    `seen` is the set of paths the walk visited this run."""
    if not isinstance(seen, (list, tuple, set, frozenset)) \
            or not isinstance(roots, (list, tuple, set, frozenset)) \
            or any(not isinstance(p, str) for p in seen) \
            or any(not isinstance(r, str) or not r.strip()
                   for r in roots):
        return {"files": 0, "passages": 0}
    store = _store(db_path=db_path)
    # root used to mean vanished files were never purged and
    # kept returning search hits. The seen set is casefolded
    # too, for the same reason.
    seen_cf = {_compare_key(p) for p in seen}
    roots_cf = [_compare_key(r) for r in roots]
    vanished = []
    for state in store.list_file_states():
        source = state["source"]
        source_cf = _compare_key(source)
        if source_cf in seen_cf:
            continue
        if any(source_cf == root
               or source_cf.startswith(
                   root if root.endswith("/") else root + "/")
               for root in roots_cf):
            vanished.append(source)
    removed = store.delete_documents_by_sources(vanished)
    return {"files": len(vanished),
            "passages": removed["documents"]}


def reset_document_store(db_path=None):
    """Drop every disk-bridged document + bridge state (the
    rebuild path: a full re-index re-syncs everything)."""
    store = _store(db_path=db_path)
    states = store.list_file_states()
    state_sources = {s["source"] for s in states}
    removed = store.delete_documents_by_sources(
        [s["source"] for s in states])
    files = len(states)
    passages = removed["documents"]
    # Orphans: documents with no bridge state (a state row lost
    # under an older build) still leave the store. B-L11(a): the
    # sweep paginates past list_document_files' per-call cap
    # (100) — past that cap, orphans used to survive a "reset".
    # Sources are collected first, then deleted, so paging
    # offsets stay stable while deleting.
    orphans = []
    offset = 0
    while True:
        batch = store.list_document_files(
            limit=100, offset=offset, include_protected=True)
        if not batch:
            break
        for entry in batch:
            if entry["source"] not in state_sources:
                orphans.append(entry["source"])
        offset += len(batch)
    if orphans:
        removed = store.delete_documents_by_sources(orphans)
        files += len(orphans)
        passages += removed["documents"]
    return {"files": files, "passages": passages}


def document_store_exists(db_path=None):
    """True when the knowledge DB file already exists. The Memory
    page checks this before listing, so merely opening the page
    never creates the store file (no knowledge.db exists in a
    fresh data/ until the first index or search)."""
    from .memory.knowledge import knowledge_db_path

    if db_path is not None:
        return Path(str(db_path)).exists()
    return Path(knowledge_db_path()).exists()


def list_documents(limit=10, offset=0, db_path=None):
    """The Memory page's Documents list: one row per file, with
    the embedding status so the page can say honestly whether
    semantic search is available."""
    if isinstance(limit, bool) or not isinstance(limit, int):
        limit = 10
    if isinstance(offset, bool) or not isinstance(offset, int):
        offset = 0
    limit = max(1, min(100, limit))
    offset = max(0, offset)
    store = _store(db_path=db_path)
    files = [f for f in store.list_document_files(
        limit=limit, offset=offset)
        if not _is_protected(f.get("source", ""))]
    total_files = store.count_document_files()
    total_passages = _visible_passage_total(store)
    status = store.vector_index_status()
    return {"files": files, "total_files": total_files,
            "total_passages": total_passages,
            "model_ready": bool(status.get("model_ready")),
            "semantic_available": bool(
                status.get("semantic_available")),
            "reason": str(status.get("reason") or "")}


def search_documents(query, limit=10, db_path=None, embedder=None):
    """Semantic-first search over the user's documents only.
    Lanes disclosed; with no model the FTS lane runs and the
    record says semantics was unavailable — never a fabricated
    ranking."""
    if isinstance(limit, bool) or not isinstance(limit, int):
        limit = 10
    if limit <= 0:
        return {"results": [], "lanes": [], "available": True,
                "semantic_available": False, "stale_dropped": 0,
                "partial_matches": 0, "stale_changed": 0,
                "scan_truncated": False, "model_ready": False,
                "reason": ""}
    limit = min(50, limit)
    if not isinstance(query, str):
        query = ""
    query = query[:10000]
    store = _store(db_path=db_path)
    fetch = limit
    while True:
        result = store.search_documents(query, limit=fetch,
                                        embedder=embedder)
        raw = result.get("results", [])
        if not isinstance(raw, list):
            raw = []
        visible = [
            r for r in raw
            if isinstance(r, dict)
            and not _is_protected(r.get("source", ""))]
        if len(visible) >= limit or len(raw) < fetch \
                or fetch >= 50:
            break
        fetch = min(50, fetch * 2 + 1)
    result["results"] = visible[:limit]
    status = store.vector_index_status()
    result["model_ready"] = bool(status.get("model_ready"))
    if not status.get("model_ready"):
        result["reason"] = str(status.get("reason") or
                               "embedding model absent")
    else:
        result["reason"] = ""
    return result


def get_document_passages(source, db_path=None):
    """Every stored passage for one file, in order — the
    per-document view."""
    source_text = _path_text(source)
    if source_text is None:
        return {"source": "", "passages": [], "count": 0}
    source = _resolve_spelling(source_text)
    if _is_protected(source) or _is_protected(
            os.path.realpath(source)):
        return {"source": source, "passages": [], "count": 0}
    store = _store(db_path=db_path)
    targets = _matching_stored(store, source)
    if len(targets) > 1:
        return {"source": source, "passages": [], "count": 0,
                "ambiguous": True, "candidates": targets}
    if len(targets) != 1:
        return {"source": source, "passages": [], "count": 0}
    passages = store.get_document_passages(targets[0])
    return {"source": targets[0], "passages": passages,
            "count": len(passages)}


def forget_documents(source, db_path=None):
    """The document forget path (confirm-gated at the funnel).
    A file forgets that file; a folder forgets every document
    under it from both local indexes, and a folder is dropped
    from remembered roots so a later refresh cannot re-index it.
    A file or folder already deleted from disk still forgets
    its stored passages. "Forget everything learned" stays
    facts-only - this is the document half."""
    if not isinstance(source, str) or not source.strip():
        return {"ok": False, "reason": "no file or folder given"}
    source = _resolve_spelling(source.strip())
    if _is_filesystem_root(source):
        return {"ok": False,
                "reason": "that is the root of the drive; "
                          "forget a named folder instead, so "
                          "the whole index is not dropped by "
                          "one broad name"}
    path = Path(source)
    with INDEX_OPERATION_LOCK:
        store = _store(db_path=db_path)
        if path.is_dir():
            targets = _stored_under(store, source)
            before = {target: store.count_document_passages(target)
                      for target in targets}
            removed = store.delete_documents_by_sources(targets)
            extra_files = 0
            for target in {source, os.path.realpath(source)}:
                extra = store.delete_documents_under_root(target)
                removed["documents"] += extra["passages"]
                removed["vectors"] += extra["vectors"]
                extra_files += extra["files"]
            root_removed = False
            for target in {source, os.path.realpath(source)}:
                root_removed = remove_root(target) or root_removed
            return {"ok": True, "kind": "folder", "source": source,
                    "files_removed": extra_files + sum(
                        1 for count in before.values() if count),
                    "passages_removed": removed["documents"],
                    "vectors_removed": removed["vectors"],
                    "root_removed": root_removed}
        exact = _matching_stored(store, source)
        if len(exact) > 1 and source not in exact:
            return {"ok": False, "kind": "file",
                    "source": source,
                    "reason": "that name matches more than one "
                              "indexed file; name the exact "
                              "file, so the wrong one is not "
                              "forgotten",
                    "candidates": exact}
        if path.is_file() or exact:
            targets = list(dict.fromkeys(
                exact + [source, os.path.realpath(source)]))
            removed = store.delete_documents_by_sources(targets)
            for target in targets:
                remove_file(target)
            remaining = sum(
                store.count_document_passages(target)
                for target in targets)
            return {"ok": True, "kind": "file", "source": source,
                    "files_removed": 1 if removed["documents"] else 0,
                    "passages_removed": removed["documents"],
                    "vectors_removed": removed["vectors"],
                    "verified_remaining": remaining,
                    "root_removed": False}
        under = _stored_under(store, source)
        root_match = any(
            _compare_key(root) == _compare_key(source)
            for root in _load_roots())
        if under or root_match:
            before = {target: store.count_document_passages(target)
                      for target in under}
            removed = store.delete_documents_by_sources(under)
            extra_files = 0
            for target in {source, os.path.realpath(source)}:
                extra = store.delete_documents_under_root(target)
                removed["documents"] += extra["passages"]
                removed["vectors"] += extra["vectors"]
                extra_files += extra["files"]
            root_removed = False
            for target in {source, os.path.realpath(source)}:
                root_removed = remove_root(target) or root_removed
            return {"ok": True, "kind": "folder", "source": source,
                    "files_removed": extra_files + sum(
                        1 for count in before.values() if count),
                    "passages_removed": removed["documents"],
                    "vectors_removed": removed["vectors"],
                    "root_removed": root_removed}
    return {"ok": False, "reason": f"no such file or folder: {source}"}


def document_memory_status(db_path=None):
    """Counts for the Memory page + the status tool: files,
    passages, vectors, model readiness, and the roots."""
    store = _store(db_path=db_path)
    status = store.vector_index_status()
    return {
        "files": store.count_document_files(),
        "passages": _visible_passage_total(store),
        "embedded": int(status.get("embedded", 0)),
        "total": int(status.get("total", 0)),
        "unembedded": int(status.get("unembedded", 0)),
        "model_ready": bool(status.get("model_ready")),
        "semantic_available": bool(status.get("semantic_available")),
        "reason": str(status.get("reason") or ""),
        "roots": _load_roots(),
    }


def index_folder(folder, db_path=None):
    """Index one folder into document memory (the GUI's "Add
    folder" path): the disk index walk + the bridge + the
    bounded embed pass, all through index_files. B-M10: db_path
    is threaded through to the disk index, so a caller passing
    a temp/test DB indexes THAT DB — never silently the
    production knowledge DB."""
    folder_text = _path_text(folder)
    if folder_text is None:
        return ("No folder was given, so nothing was indexed. "
                "Choose a folder to add it to document memory.")
    folder = _normalise_spelling(folder_text)
    if _is_filesystem_root(folder):
        return ("That is the root of the drive, so nothing was "
                "indexed. Choose a named folder instead - VYUK "
                "does not sweep a whole drive.")
    if not Path(folder).is_dir():
        return (f"That is not a folder I can index: {folder}. "
                "Nothing was indexed.")
    return index_files(folders=folder,
                         knowledge_db_path=db_path)


def refresh_documents(db_path=None):
    """Re-index the remembered roots (the GUI's Refresh path)."""
    return index_files(folders="", knowledge_db_path=db_path)
