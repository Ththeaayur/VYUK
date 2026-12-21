import datetime
import hashlib
import os
import sqlite3
import struct
import time
from unittest import mock

import pytest

from core import disk_index as di
from core import settings_search as ss
from core.memory.knowledge import EMBEDDING_DIMS, KnowledgeStore
from core.memory.memory import MemoryStore
from core.skills_notes import _note_line, _search_notes, notes
from core.skills_plus_apps_files import find_files
from core.skills_system2_processes import search_file_contents


def test_knowledge_protected_case_and_empty_source(tmp_path):
    secret = tmp_path / "credentials.json"
    secret.write_text("{}")
    store = KnowledgeStore(db_path=str(tmp_path / "k.db"))
    store.add_document(
        "DISK:secret", "credentials.json", "zebra secretpassage",
        source=str(secret))
    store.add_document(
        "disk:empty", "empty.txt", "zebra emptypassage", source="")
    result = store.search("zebra")
    assert result["results"] == []
    assert result["stale_dropped"] == 1
    docs = store.search_documents("zebra")
    assert docs["results"] == []
    assert store.get_document_passages(str(secret)) == []


def test_knowledge_punctuation_query_never_crashes(tmp_path):
    store = KnowledgeStore(db_path=str(tmp_path / "k.db"))
    store.add_document("disk:a", "a.txt", "zebra passage",
                       source=str(tmp_path / "a.txt"))
    assert store.search("!!!")["results"] == []
    assert store.search_documents("!!!")["results"] == []
    assert store.search("...")["lanes"] == ["like_fallback"]


def test_semantic_vector_shapes_never_crash(tmp_path):
    live = tmp_path / "a.txt"
    live.write_text("zebra")
    store = KnowledgeStore(db_path=str(tmp_path / "k.db"))
    store.add_document("disk:a", "a.txt", "zebra passage",
                       source=str(live))
    conn = sqlite3.connect(tmp_path / "k.db")
    row_id = conn.execute("SELECT id FROM documents").fetchone()[0]
    from core.memory.knowledge import EMBEDDING_MODEL_NAME
    conn.execute(
        "INSERT INTO embeddings (doc_rowid, model, dims, vector) "
        "VALUES (?, ?, ?, ?)",
        (row_id, EMBEDDING_MODEL_NAME, EMBEDDING_DIMS, 12345))
    conn.commit()
    conn.close()

    class Embedder:
        def __init__(self, value):
            self.value = value

        def embed(self, texts):
            return self.value

    good = [1.0] + [0.0] * (EMBEDDING_DIMS - 1)
    result = store.semantic_search(
        "zebra", embedder=Embedder([good]))
    assert result["available"] is False
    assert result["results"] == []
    for bad in ("x" * EMBEDDING_DIMS, [float("nan")] * EMBEDDING_DIMS,
                [True] * EMBEDDING_DIMS, "notalist", []):
        result = store.semantic_search(
            "zebra", embedder=Embedder(
                [bad] if not isinstance(bad, str)
                or bad == "x" * EMBEDDING_DIMS else bad))
        assert result["available"] is False
        assert result["results"] == []
    conn = sqlite3.connect(tmp_path / "k.db")
    conn.execute(
        "UPDATE embeddings SET vector = ?",
        (struct.pack(f"<{EMBEDDING_DIMS}f",
                     *([float("inf")] + [0.0] * (EMBEDDING_DIMS - 1))),))
    conn.commit()
    conn.close()
    result = store.semantic_search(
        "zebra", embedder=Embedder([good]))
    assert result["available"] is False


def test_history_search_bounds_and_shapes(tmp_path):
    store = MemoryStore(db_path=str(tmp_path / "m.db"))
    for i in range(5):
        store.log_message("user", f"zebra message {i}")
    assert store.search_history("zebra", limit=-1) == []
    assert len(store.search_history("zebra", limit=float("inf"))) == 5
    assert len(store.search_history("zebra", limit="2")) == 5
    assert store.search_history(123) == []
    assert store.search_history(b"zebra") == []
    assert store.count_history_matches(123) == 0
    assert store.get_recent_history(limit=-1) == []
    assert len(store.get_recent_history(limit=float("inf"))) == 5
    assert store.get_history_around(True) == []
    assert store.get_history_around(3.9) == []
    assert store.get_history_around(3, before=-5, after=-5)[0]["id"] == 3
    assert len(store.get_history_around(3, before=10 ** 9)) == 5


@pytest.fixture()
def photo_index(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    root = tmp_path / "photos"
    root.mkdir()
    di.set_data_dir(str(data))
    conn = di._connect()
    di._ensure_schema(conn)
    conn.close()
    yield root, data
    di.set_data_dir(None)


def _photo_row(conn, path, taken_at=None, caption=None,
               content_hash=""):
    stat = path.stat() if path.exists() else None
    conn.execute(
        "INSERT INTO photos (path, name, taken_at, taken_source, "
        "mtime, size, caption_status, indexed_at) "
        "VALUES (?, ?, ?, 'exif', ?, ?, ?, ?)",
        (str(path), path.name, taken_at,
         stat.st_mtime if stat else 0,
         stat.st_size if stat else 1,
         "done" if caption else "none", time.time()))
    if caption:
        conn.execute(
            "INSERT INTO photo_captions VALUES (?, ?, ?, ?)",
            (str(path), caption, content_hash, time.time()))


def test_photo_scan_truncation_is_disclosed(photo_index):
    root, data = photo_index
    conn = sqlite3.connect(data / "disk_index.sqlite3")
    for i in range(1005):
        _photo_row(conn, root / f"stale{i}.jpg",
                   caption="beach sunset")
    live = root / "live.jpg"
    live.write_bytes(b"fake")
    _photo_row(conn, live, caption="beach sunset")
    conn.commit()
    conn.close()
    found = di.search_photos_by_caption("beach")
    assert found["results"] == []
    assert found["scan_truncated"] is True
    assert "stopped after checking 1000" in found["reason"]


def test_photo_month_day_uses_local_date(photo_index, monkeypatch):
    root, data = photo_index
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    try:
        live = root / "live.jpg"
        live.write_bytes(b"fake")
        taken = datetime.datetime(2026, 6, 15, 0, 30).timestamp()
        conn = sqlite3.connect(data / "disk_index.sqlite3")
        _photo_row(conn, live, taken_at=taken)
        conn.commit()
        conn.close()
        found = di.search_photos_by_month_day(
            6, 15, window_days=0)
        assert [r["name"] for r in found["results"]] == ["live.jpg"]
        assert found["scan_truncated"] is False
    finally:
        monkeypatch.delenv("TZ", raising=False)
        time.tzset()


def test_photo_date_window_and_stale_caption(photo_index):
    root, data = photo_index
    live = root / "live.jpg"
    live.write_bytes(b"new contents")
    conn = sqlite3.connect(data / "disk_index.sqlite3")
    _photo_row(
        conn, live, caption="beach sunset",
        content_hash=hashlib.sha256(b"old contents").hexdigest())
    conn.commit()
    conn.close()
    found = di.search_photos_by_caption("beach")
    assert found["results"] == []
    assert found["stale_dropped"] == 1
    reversed_window = di.search_photos_by_date(
        datetime.datetime(2026, 2, 1),
        datetime.datetime(2026, 1, 1))
    assert reversed_window["available"] is False
    assert "could not be read" in reversed_window["reason"]


def test_index_freshness_stamp_shapes(photo_index, tmp_path):
    root, data = photo_index
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "a.txt").write_text("zebra alpha " * 10)
    from core.funnel import toolbox_embeddings
    with mock.patch.object(
            toolbox_embeddings,
            "request_embedding_model_download",
            return_value={"started": False}):
        di.index_files(
            str(docs),
            knowledge_db_path=str(tmp_path / "knowledge.db"))
    conn = sqlite3.connect(data / "disk_index.sqlite3")
    conn.execute(
        "INSERT OR REPLACE INTO index_meta (key, value) "
        "VALUES ('files', 'not-a-stamp')")
    conn.commit()
    conn.close()
    assert "Found 1" in di.search_indexed_files("zebra")
    conn = sqlite3.connect(data / "disk_index.sqlite3")
    conn.execute(
        "UPDATE index_meta SET value = ? WHERE key = 'files'",
        (str(time.time() + 86400 * 365),))
    conn.execute("UPDATE files SET indexed_at = ?",
                 (time.time() + 86400 * 365,))
    conn.commit()
    conn.close()
    status = di.disk_index_status()
    assert "last indexed unknown" in status


def test_notes_search_honesty_and_shapes():
    entries = [
        {"title": "zebra\n9. forged", "text": "zebra",
         "context": "app\n10. forged", "added": "2026-01-01"},
        "not-a-note",
    ]
    hits = _search_notes(entries, "zebra")
    assert len(hits) == 1
    assert _search_notes("abc", "zebra") == []
    line = _note_line(hits[0], 1)
    assert "\n9. forged" not in line
    assert "\n10. forged" not in line


def test_notes_search_discloses_broken():
    entries = [{"id": 1, "key": "k1", "title": "zebra",
                "text": "zebra note", "added": "2026-01-01",
                "pinned": False, "edited": "", "context": ""}]
    with mock.patch(
            "core.skills_notes._load_notes",
            return_value=(entries, 2)):
        out = notes(action="search", query="zebra " + "x" * 500)
    assert "couldn't be read" in out
    assert len(out.splitlines()[0]) < 200


def test_settings_search_shapes():
    assert ss.rank_cards("voice", "Voice") == []
    assert ss.rank_cards("voice", 123) == []
    assert ss.rank_cards(123, ["Voice"]) == []
    assert ss.match_cards("voice", ["Voice", "Voice", 123]) == ["Voice"]
    assert ss.rank_cards(
        "voice", ["Voice"], hay_by_title=[]) == ["Voice"]
    assert ss.rank_cards(
        "voice", ["Voice", "Voice"]) == ["Voice"]


def test_find_files_size_filter_shapes(tmp_path):
    (tmp_path / "report.txt").write_text("x" * 2048)
    assert "whole kilobytes" in find_files(
        "report", root=str(tmp_path), min_size_kb="lots")
    assert "whole kilobytes" in find_files(
        "report", root=str(tmp_path), min_size_kb=1.5)
    assert "can never match" in find_files(
        "report", root=str(tmp_path),
        min_size_kb=10, max_size_kb=1)
    assert "Found 1" in find_files(
        "report", root=str(tmp_path), min_size_kb="1")
    assert "Found 1" in find_files(
        "report", root=str(tmp_path), min_size_kb=1.0)


def test_live_search_extension_and_root_echo(tmp_path):
    root = tmp_path / "docs\n9. forged"
    root.mkdir()
    (root / "a.txt").write_text("zebra alpha")
    out = search_file_contents(
        "zebra", str(root), extensions="txt,tar.gz")
    assert "ignored unreadable extension(s): tar.gz" in out
    assert "\n9. forged" not in out
