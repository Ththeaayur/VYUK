"""RL-5.x offline depth: a floor, not a download manager (wave 25, §5.18).

- RL-5.3 FTS5 knowledge pack (native, stdlib sqlite3 FTS5, OWN file):
  the lite tier's labelled knowledge floor. Cached answers must never
  be mistakable for facts in the audit trail — every served answer
  carries its cached-at label, and search results carry it too.
- RL-5.2 resumable download (native, stdlib urllib, Range + hash
  verify — the pypdl PATTERN, not the package): one attempt per call,
  no hidden retry loop. A partial file resumes on the caller's next
  invocation via the Range header; the helper itself never re-attempts.
- RL-5.1 huggingface_hub telemetry hard-off: WRITTEN RULE ONLY. The
  library is not a current dependency, so applying hard-off code now
  would be dead code. The rule below is the env/config shape to apply
  IF huggingface_hub is ever added. Per-model weights licences remain
  owed at selection time (§7.0 rule).
- RL-5.4 Kiwix: bundle REJECTED (GPL family end-to-end). The sidecar
  shape below is SPEC ONLY: the user installs Kiwix and downloads ZIMs
  themselves; VYUK would talk to separately-installed ``kiwix-serve``
  over localhost HTTP — no linking, no distribution by VYUK. Legal
  sign-off still owed; no sidecar code ships here. ZIM content is
  CC BY-SA: VYUK must not redistribute content, and ZIMs are full
  snapshots (no incremental updates — budget full-file replacement and
  stale-content labelling).
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import time
import urllib.request

from .. import store_base
from datetime import datetime, timezone

FTS5_FILENAME = "rl_knowledge.sqlite3"

# RL-5.1 written rule only (see module docstring): apply this env
# shape IF huggingface_hub is ever added. Nothing applies it today.
HF_TELEMETRY_OFF_ENV = {"HF_HUB_DISABLE_TELEMETRY": "1"}

# RL-5.4 sidecar SPEC only (see module docstring): no code talks to
# kiwix-serve in this build, and VYUK distributes neither Kiwix nor ZIMs.
KIWIX_SIDECAR_SPEC = {
    "shape": "user-installed sidecar",
    "user_installs": ["Kiwix application", "ZIM files (user downloads)"],
    "vyuk_talks_to": "separately-installed kiwix-serve over localhost HTTP",
    "linking": "none",
    "distribution_by_vyuk": "none (no Kiwix, no ZIMs)",
    "content_licence": "CC BY-SA (no redistribution by VYUK)",
    "updates": "full-file replacement only (ZIMs are snapshots)",
    "stale_content": "must be labelled with its snapshot date",
    "legal_signoff": "still owed",
}


def _apply_pragmas(con: sqlite3.Connection) -> None:
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA synchronous=FULL")


class KnowledgePack:
    """RL-5.3 FTS5 knowledge pack in its OWN file (INV-8).

    ``docs`` holds the canonical rows (doc_id, title, cached_at);
    ``docs_fts`` is the FTS5 index over title + body. Every served
    answer carries its cached-at label in the returned dict, so a
    cached answer can never be mistaken for a live fact downstream.
    """

    def __init__(self, db_path: str):
        store_base.refuse_assistant_db(db_path, what="knowledge pack")
        self.db_path = str(db_path)
        directory = os.path.dirname(os.path.abspath(self.db_path))
        if directory:
            os.makedirs(directory, exist_ok=True)
        con = store_base.connect(
            self.db_path,
            pragmas=("PRAGMA journal_mode=WAL",
                     "PRAGMA synchronous=FULL"))
        try:
            con.execute(
                "CREATE TABLE IF NOT EXISTS docs ("
                "doc_id TEXT PRIMARY KEY, title TEXT NOT NULL, "
                "cached_at TEXT NOT NULL)")
            # Plain FTS5 table (doc_id carried UNINDEXED so the index
            # joins back to docs for the cached-at label). Re-adds
            # DELETE then INSERT: FTS5 has no UPSERT-friendly unique
            # constraint, so replacement is explicit, never assumed.
            con.execute(
                "CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING "
                "fts5(doc_id UNINDEXED, title, body)")
            con.commit()
        finally:
            con.close()

    def _connect(self) -> sqlite3.Connection:
        return store_base.connect(
            self.db_path,
            pragmas=("PRAGMA journal_mode=WAL",
                     "PRAGMA synchronous=FULL"))

    def add_doc(self, doc_id: str, title: str, body: str,
                cached_at: str | None = None) -> None:
        """Store a document with its cached-at label (UTC ISO by
        default). Re-adding a doc_id replaces it, keeping one row."""
        label = cached_at or datetime.now(timezone.utc).isoformat()
        con = self._connect()
        try:
            con.execute(
                "INSERT INTO docs (doc_id, title, cached_at) VALUES "
                "(?, ?, ?) ON CONFLICT(doc_id) DO UPDATE SET "
                "title = excluded.title, cached_at = excluded.cached_at",
                (doc_id, title, label))
            con.execute("DELETE FROM docs_fts WHERE doc_id = ?",
                        (doc_id,))
            con.execute(
                "INSERT INTO docs_fts (doc_id, title, body) VALUES "
                "(?, ?, ?)", (doc_id, title, body))
            con.commit()
        finally:
            con.close()

    def search(self, query: str, limit: int = 10) -> list:
        """FTS5 search. Every hit carries its cached-at label.
        Strict all-terms matches first (title weighted over
        body), partial matches fill the rest."""
        from ..memory.knowledge import _fts_queries

        strict, partial = _fts_queries(query)
        if strict is None:
            return []
        try:
            cap = max(1, min(int(limit), 50))
        except (TypeError, ValueError):
            cap = 10
        found = []
        seen = set()
        con = self._connect()
        try:
            for match in (strict, partial):
                if match is None or len(found) >= cap:
                    continue
                rows = con.execute(
                    "SELECT d.doc_id, d.title, d.cached_at "
                    "FROM docs d "
                    "JOIN docs_fts f ON f.doc_id = d.doc_id "
                    "WHERE docs_fts MATCH ? "
                    "ORDER BY bm25(docs_fts, 0.0, 5.0, 1.0) "
                    "LIMIT ?",
                    (match, cap)).fetchall()
                for row in rows:
                    if row[0] in seen:
                        continue
                    seen.add(row[0])
                    found.append({"doc_id": row[0],
                                  "title": row[1],
                                  "cached_at": row[2]})
                    if len(found) >= cap:
                        break
        finally:
            con.close()
        return found

    def serve(self, doc_id: str) -> dict | None:
        """Serve a document WITH its cached-at label (never bare)."""
        con = self._connect()
        try:
            row = con.execute(
                "SELECT d.title, d.cached_at, f.body FROM docs d "
                "JOIN docs_fts f ON f.doc_id = d.doc_id "
                "WHERE d.doc_id = ?", (doc_id,)).fetchone()
        finally:
            con.close()
        if row is None:
            return None
        return {"doc_id": doc_id, "title": row[0], "cached_at": row[1],
                "body": row[2],
                "cached_label": "Cached answer — cached at %s; not a "
                "live fact." % row[1]}


def _normalise_sha256(value):
    if value is None:
        return None
    if not isinstance(value, str):
        return ""
    text = value.strip().lower()
    if text.startswith("sha256:"):
        text = text[len("sha256:"):].strip()
    if len(text) == 64 and all(ch in "0123456789abcdef" for ch in text):
        return text
    return ""


def _content_range_start(header):
    if not isinstance(header, str):
        return None
    text = header.strip().lower()
    if not text.startswith("bytes "):
        return None
    start = text[6:].split("-", 1)[0].strip()
    return int(start) if start.isdigit() else None


def _sha256_of_file(path):
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 256)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def download_resumable(url: str, dest_path: str,
                       expected_sha256: str | None = None,
                       timeout_s: float = 60.0,
                       max_bytes: int | None = None) -> dict:
    """RL-5.2 resumable download: ONE attempt, no hidden retry loop.

    If ``dest_path`` already holds a partial file, the request carries
    ``Range: bytes=<existing>-`` and appends only when the 206
    Content-Range starts exactly at the existing size; a missing or
    mismatched range restarts fresh once inside the call. A declared
    Content-Length must match the bytes received or the verdict is
    an error with the partial kept, never complete. On success the
    SHA-256 is verified when ``expected_sha256`` is given (a
    ``sha256:`` prefix and upper case are accepted; a malformed hash
    is refused before any byte moves and nothing is deleted). A 416
    against a file whose hash already matches is complete. On any
    transport error the helper returns an "error" verdict with the
    bytes on disk so far; the CALLER may invoke again to resume.
    """
    expected = _normalise_sha256(expected_sha256)
    if expected == "":
        return {"status": "error",
                "error": "the expected SHA-256 is not a 64-character "
                         "hex digest; nothing was downloaded",
                "bytes_written": 0, "dest": dest_path}
    if not isinstance(url, str) or not url.strip():
        return {"status": "error", "error": "no URL given",
                "bytes_written": 0, "dest": dest_path}
    if not isinstance(dest_path, str) or not dest_path.strip():
        return {"status": "error", "error": "no destination given",
                "bytes_written": 0, "dest": dest_path}
    if os.path.isdir(dest_path):
        return {"status": "error",
                "error": "the destination is a folder, not a file",
                "bytes_written": 0, "dest": dest_path}
    if max_bytes is not None and (
            isinstance(max_bytes, bool)
            or not isinstance(max_bytes, int) or max_bytes <= 0):
        return {"status": "error",
                "error": "the size cap must be a positive whole number",
                "bytes_written": 0, "dest": dest_path}
    if url.lower().startswith(("http://", "https://")):
        try:
            from .. import power_policy as _power_policy

            _policy = _power_policy.current_policy()
            if not _power_policy.downloads_allowed(_policy):
                return {"status": "error",
                        "error": "downloads are paused on this "
                                 "connection (metered)",
                        "bytes_written": 0, "dest": dest_path}
        except Exception:
            pass
    directory = os.path.dirname(os.path.abspath(dest_path))
    if directory:
        os.makedirs(directory, exist_ok=True)

    def on_disk():
        try:
            return os.path.getsize(dest_path)
        except OSError:
            return 0

    written = on_disk()
    restarted = False
    while True:
        existing = 0 if restarted else on_disk()
        request = urllib.request.Request(url)
        if existing > 0:
            request.add_header("Range", "bytes=%d-" % existing)
        try:
            with urllib.request.urlopen(request, timeout=timeout_s) as resp:
                status = getattr(resp, "status", 200) or 200
                headers = getattr(resp, "headers", None)
                if existing > 0 and status == 206:
                    range_start = _content_range_start(
                        headers.get("Content-Range") if headers else None)
                    if range_start != existing:
                        if not restarted:
                            restarted = True
                            continue
                        return {"status": "error",
                                "error": "the server resumed from the "
                                         "wrong place; the partial "
                                         "file was kept unchanged",
                                "bytes_written": on_disk(),
                                "dest": dest_path}
                encoding = ""
                if headers:
                    encoding = str(
                        headers.get("Content-Encoding") or "").strip().lower()
                if encoding and encoding != "identity":
                    return {"status": "error",
                            "error": f"the server sent {encoding}-encoded "
                                     "data, which this download cannot "
                                     "decode; nothing was written",
                            "bytes_written": on_disk(),
                            "dest": dest_path}
                length = headers.get("Content-Length") if headers else None
                try:
                    length_value = int(length) if length else None
                except (TypeError, ValueError):
                    length_value = None
                if length_value is not None and length_value < 0:
                    length_value = None
                append = status == 206 and existing > 0
                expected_total = None
                if length_value is not None:
                    expected_total = (existing + length_value
                                      if append else length_value)
                if max_bytes is not None and expected_total is not None \
                        and expected_total > max_bytes:
                    return {"status": "error",
                            "error": f"the file is {expected_total} bytes, "
                                     f"over the {max_bytes}-byte cap; "
                                     "nothing was written",
                            "bytes_written": on_disk(),
                            "dest": dest_path}
                first = resp.read(1024 * 256)
                if not append and first:
                    from ..senses_wifi import (
                        captive_portal_line, looks_like_captive_portal)

                    content_type = headers.get(
                        "Content-Type", "") if headers else ""
                    if looks_like_captive_portal(first, content_type):
                        return {"status": "error",
                                "error": captive_portal_line("The download"),
                                "bytes_written": on_disk(),
                                "dest": dest_path}
                written = existing if append else 0
                policy_checked_at = time.monotonic()
                with open(dest_path, "ab" if append else "wb") as out:
                    chunk = first
                    while chunk:
                        if time.monotonic() - policy_checked_at >= 2.0:
                            policy_checked_at = time.monotonic()
                            try:
                                from .. import power_policy as _pp_mid

                                if not _pp_mid.downloads_still_allowed():
                                    return {
                                        "status": "error",
                                        "error": "download paused: this "
                                                 "connection became "
                                                 "metered while "
                                                 "downloading; the "
                                                 "partial file was kept "
                                                 "so a later call can "
                                                 "resume on an unmetered "
                                                 "connection",
                                        "bytes_written": written,
                                        "dest": dest_path}
                            except Exception:
                                pass
                        if max_bytes is not None \
                                and written + len(chunk) > max_bytes:
                            out.close()
                            try:
                                os.remove(dest_path)
                            except OSError:
                                pass
                            return {"status": "error",
                                    "error": "the download exceeded the "
                                             f"{max_bytes}-byte cap and "
                                             "was deleted",
                                    "bytes_written": 0,
                                    "dest": dest_path}
                        out.write(chunk)
                        written += len(chunk)
                        chunk = resp.read(1024 * 256)
                if expected_total is not None and written != expected_total:
                    return {"status": "error",
                            "error": "the connection closed early - got "
                                     f"{written} of {expected_total} "
                                     "bytes; the partial file was kept "
                                     "so a later call can resume",
                            "bytes_written": on_disk(),
                            "dest": dest_path}
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and existing > 0 and expected is not None:
                try:
                    digest = _sha256_of_file(dest_path)
                except OSError:
                    digest = None
                if digest == expected:
                    return {"status": "complete", "bytes": on_disk(),
                            "sha256": digest, "sha256_ok": True,
                            "dest": dest_path}
                try:
                    os.remove(dest_path)
                except OSError:
                    pass
                return {"status": "hash-mismatch", "bytes": existing,
                        "sha256": digest, "sha256_ok": False,
                        "dest": dest_path}
            from ..plain_errors import plain_error_text

            return {"status": "error", "error": plain_error_text(exc),
                    "bytes_written": on_disk(), "dest": dest_path}
        except Exception as exc:
            from ..plain_errors import plain_error_text

            return {"status": "error", "error": plain_error_text(exc),
                    "bytes_written": on_disk(), "dest": dest_path}
        break
    from .. import record_family as _rf

    _rf.record_egress_quiet(
        "download-site", "download-request",
        purpose="to download a file", bytes_band=">100KB")
    digest = None
    if expected is not None:
        digest = _sha256_of_file(dest_path)
        if digest != expected:
            try:
                os.remove(dest_path)
            except OSError:
                pass
            return {"status": "hash-mismatch", "bytes": written,
                    "sha256": digest, "sha256_ok": False,
                    "dest": dest_path}
    return {"status": "complete", "bytes": written,
            "sha256": digest, "sha256_ok": digest is not None,
            "dest": dest_path}


def verify_model_file(path: str, expected_sha256: str,
                      max_lock_waits: int = 3) -> dict:
    """RL-7.4 AV hash verdict for one model file at startup.

    Returns {"verdict", "hash_ok", "sha256", "path"}. Verdicts: "clean"
    (hash matches), "corrupt-or-quarantined" (hash mismatches — the
    file may be corrupt or AV-quarantined; either way it is NOT
    trusted), "missing" (no such file), "locked" (still unreadable
    after the bounded wait below). A locked file gets a single bounded
    wait loop (backoff sleeps, not a call-retry layer — the file is
    never re-requested, only re-opened while an AV scan holds it).
    """
    import time

    if not os.path.isfile(path):
        return {"verdict": "missing", "hash_ok": False, "sha256": None,
                "path": path}
    # Tier 4 L12: stream-hash in chunks — a ~1.1 GB GGUF model must
    # never be loaded whole into RAM just to hash it.
    last_error = None
    hasher = None
    for wait in range(max_lock_waits + 1):
        try:
            hasher = hashlib.sha256()
            with open(path, "rb") as handle:
                while True:
                    chunk = handle.read(1024 * 256)
                    if not chunk:
                        break
                    hasher.update(chunk)
            break
        except OSError as exc:  # noqa: BLE001 — locked file is a verdict
            last_error = exc
            hasher = None
            if wait < max_lock_waits:
                time.sleep(0.05 * (2 ** wait))
    if hasher is None:
        return {"verdict": "locked", "hash_ok": False, "sha256": None,
                "path": path, "error": str(last_error)}
    digest = hasher.hexdigest()
    if digest == expected_sha256.lower():
        return {"verdict": "clean", "hash_ok": True, "sha256": digest,
                "path": path}
    return {"verdict": "corrupt-or-quarantined", "hash_ok": False,
            "sha256": digest, "path": path}
