import datetime
import os
import sqlite3
import time
from pathlib import Path
from unittest import mock

import pytest

from core import disk_index as di
from core.memory.knowledge import KnowledgeStore
from core.skills_plus_apps_files import find_files
from core.skills_system2_processes import search_file_contents


@pytest.fixture()
def indexed(tmp_path):
    if not di.fts5_available():
        pytest.skip("SQLite FTS5 is unavailable")
    data = tmp_path / "data"
    data.mkdir()
    root = tmp_path / "docs"
    root.mkdir()
    di.set_data_dir(str(data))
    kdb = str(tmp_path / "knowledge.db")
    from core.funnel import toolbox_embeddings
    with mock.patch.object(
            toolbox_embeddings,
            "request_embedding_model_download",
            return_value={"started": False}):
        yield root, data, kdb
    di.set_data_dir(None)


def _index(root, kdb, folders=None):
    from core.funnel import toolbox_embeddings
    with mock.patch.object(
            toolbox_embeddings,
            "request_embedding_model_download",
            return_value={"started": False}):
        return di.index_files(
            str(root) if folders is None else folders,
            knowledge_db_path=kdb)


def test_search_shapes_never_raise_or_coerce(indexed):
    root, _data, kdb = indexed
    (root / "a.txt").write_text("zebra alpha " * 10)
    (root / "b.txt").write_text("zebra beta " * 10)
    _index(root, kdb)
    assert "Found 2" in di.search_indexed_files(
        "zebra", limit=float("inf"))
    assert "Found 2" in di.search_indexed_files("zebra", limit=True)
    assert "Found 2" in di.search_indexed_files("zebra", limit=1.9)
    assert "Tell me what text" in di.search_indexed_files(123)
    assert "must be given as text" in di.index_files(
        123, knowledge_db_path=kdb)
    today = datetime.date.today()
    rows = di.search_files_by_mtime(
        today, today, limit=float("inf"))
    assert len(rows) == 2
    assert di.search_photos_by_name(
        "x", limit=float("inf"))["available"] is True
    assert di.search_photos_by_month_day(
        13, 1)["available"] is False
    assert di.search_photos_by_month_day(
        True, 1)["available"] is False
    assert "Tell me what text" in search_file_contents(123, str(root))
    assert "must be given as text" in search_file_contents(
        "zebra", 123)
    assert "could not be read" in search_file_contents(
        "zebra", str(root), extensions=".")
    assert "Found 2 match" in search_file_contents(
        "zebra", str(root), max_matches=float("inf"))
    assert "needs a name" in find_files(123, root=str(root))
    assert "must be given as text" in find_files(
        "a", root=123)
    assert "Found 2 file" in find_files(
        "txt", root=str(root), limit=float("inf"),
        min_size_kb=float("inf"), newest_first="false")


def test_refresh_updates_freshness_even_when_unchanged(indexed):
    root, data, kdb = indexed
    (root / "a.txt").write_text("zebra alpha " * 10)
    _index(root, kdb)
    conn = sqlite3.connect(data / "disk_index.sqlite3")
    conn.execute("UPDATE files SET indexed_at = ?",
                 (time.time() - 90000,))
    conn.execute("DELETE FROM index_meta")
    conn.commit()
    conn.close()
    assert "last refreshed" in di.search_indexed_files("zebra")
    _index(root, kdb, folders="")
    assert "last refreshed" not in di.search_indexed_files("zebra")
    assert "last indexed" in di.disk_index_status()


def test_dead_and_replaced_entries_are_not_live_hits(indexed):
    root, _data, kdb = indexed
    (root / "a.txt").write_text("zebra alpha " * 10)
    (root / "b.txt").write_text("zebra beta " * 10)
    _index(root, kdb)
    (root / "a.txt").unlink()
    (root / "a.txt").mkdir()
    outside = root.parent / "outside.txt"
    outside.write_text("zebra outside " * 10)
    (root / "b.txt").unlink()
    (root / "b.txt").symlink_to(outside)
    out = di.search_indexed_files("zebra")
    assert "every hit checked is a file that no longer exists" in out
    assert "2 indexed file(s) no longer exist" in \
        di.disk_index_status()
    assert "2 of those entries are files that no longer exist" in \
        di.search_indexed_files("nonexistentword")


def test_count_truth_in_index_summary(indexed):
    root, _data, kdb = indexed
    (root / "a.txt").write_text("zebra alpha " * 10)
    (root / "link.txt").symlink_to(root / "a.txt")
    out = _index(root, kdb,
                 folders=f"{root},{root.parent / 'nope'}")
    assert "across 1 folder(s)" in out
    assert "1 linked file(s) skipped" in out
    assert "binary, too large, or unreadable" not in out


def test_live_search_never_follows_symlink_outside(indexed):
    root, _data, _kdb = indexed
    outside = root.parent / "outside"
    outside.mkdir()
    (outside / "diary.txt").write_text("outsideword diary " * 5)
    (root / "link.txt").symlink_to(outside / "diary.txt")
    (root / "real.txt").write_text("realword " * 5)
    (root / "bin.txt").write_bytes(b"\x00\x01realword")
    out = search_file_contents("outsideword", str(root))
    assert "No matches" in out
    assert "1 linked file(s)" in out
    out = search_file_contents("realword", str(root))
    assert "scanned 1 file(s)" in out
    assert "skipped 1 binary-looking" in out


def test_query_and_path_echo_cannot_forge_lines(indexed):
    root, _data, kdb = indexed
    (root / "a.txt").write_text("zebra alpha " * 10)
    _index(root, kdb)
    out = di.search_indexed_files("zebra\n9. forged result")
    assert "\n9. forged" not in out
    out = search_file_contents("zebra\n9. forged", str(root))
    assert "\n9. forged" not in out
    out = find_files("a\n9. forged", root=str(root))
    assert "\n9. forged" not in out


def test_mtime_search_uses_actual_file_date(indexed):
    root, _data, kdb = indexed
    path = root / "a.txt"
    path.write_text("zebra alpha " * 10)
    old = time.time() - 86400 * 30
    os.utime(path, (old, old))
    _index(root, kdb)
    today = datetime.date.today()
    assert di.search_files_by_mtime(today, today) == []
    now = time.time()
    os.utime(path, (now, now))
    rows = di.search_files_by_mtime(today, today)
    assert [row["name"] for row in rows] == ["a.txt"]
    path.unlink()
    path.mkdir()
    assert di.search_files_by_mtime(today, today) == []


def test_caption_scope_and_photo_status(indexed):
    root, data, _kdb = indexed
    other = root.parent / "other"
    other.mkdir()
    conn = di._connect()
    di._ensure_schema(conn)
    conn.close()
    conn = sqlite3.connect(data / "disk_index.sqlite3")
    for folder, name in ((root, "a.jpg"), (other, "b.jpg")):
        path = folder / name
        path.write_bytes(b"fake")
        stat = path.stat()
        conn.execute(
            "INSERT INTO photos (path, name, taken_at, "
            "taken_source, mtime, size, caption_status, "
            "indexed_at) VALUES (?, ?, NULL, 'none', ?, ?, "
            "'none', ?)",
            (str(path), name, stat.st_mtime, stat.st_size,
             time.time()))
    conn.commit()
    conn.close()
    assert "none captioned yet" in di.photo_index_status()
    assert "don't exist as folders" in di.caption_photos(
        folders=str(root.parent / "nope"))
    with mock.patch.object(
            di, "_caption_describe",
            return_value={"ok": True, "text": "a beach"}):
        out = di.caption_photos(folders=str(root))
    assert "1 captioned" in out
    conn = sqlite3.connect(data / "disk_index.sqlite3")
    rows = dict(conn.execute(
        "SELECT name, caption_status FROM photos").fetchall())
    conn.close()
    assert rows == {"a.jpg": "done", "b.jpg": "none"}


def test_knowledge_search_shapes_and_stale_source(tmp_path):
    root = tmp_path / "docs"
    root.mkdir()
    path = root / "a.txt"
    path.write_text("zebra " * 10)
    store = KnowledgeStore(db_path=str(tmp_path / "k.db"))
    store.add_document(
        "disk:a", "a.txt", "zebra passage " * 5,
        source=str(path))
    assert store.search_documents(
        "zebra", limit=float("inf"))["results"]
    assert store.search_documents(123)["lanes"] == []
    assert store.search(123)["lanes"] == []
    assert store.search("zebra")["scan_truncated"] is False
    path.unlink()
    path.mkdir()
    result = store.search("zebra")
    assert result["results"] == []
    assert result["stale_dropped"] == 1


def test_find_files_broken_symlink_and_limit_wording(tmp_path):
    (tmp_path / "report-a.txt").write_text("x")
    (tmp_path / "report-b.txt").write_text("x")
    (tmp_path / "report-broken.txt").symlink_to(
        tmp_path / "gone.txt")
    out = find_files("report", root=str(tmp_path), limit=1)
    assert "first found, not the best across the whole root" in out
    assert "report-broken" not in out
