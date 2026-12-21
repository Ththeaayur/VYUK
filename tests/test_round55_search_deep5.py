import os
import sqlite3
import time
from unittest import mock

import pytest

from core import disk_index as di
from core.command_palette import rank_entries
from core.funnel.tools_gate_paths import _is_protected_path
from core.memory.knowledge import KnowledgeStore
from core.memory.memory import MemoryStore, looks_like_credential
from core.skills_notes import _note_line
from core.skills_plus_apps_files import find_files
from core.skills_system2_processes import search_file_contents


def test_secret_named_files_never_searchable(tmp_path):
    names = [
        "secrets.json", "secret.json", "token.json", "tokens.json",
        "auth.json", "passwords.txt", "password.txt", ".envrc",
        "wallet.dat", "id_ecdsa", "id_dsa", ".pypirc", ".htpasswd",
        "client_secret.json", "client_secret_123.json",
        "private.key.txt", "key.pem.txt", "cert.p12", "cert.pfx",
        "keystore.jks",
    ]
    for name in names:
        assert _is_protected_path(str(tmp_path / name)), name
        (tmp_path / name).write_text("zebra secretvalue")
    (tmp_path / "normal.txt").write_text("zebra normalvalue")
    assert not _is_protected_path(str(tmp_path / "normal.txt"))
    assert not _is_protected_path(str(tmp_path / "tokenizer.txt"))
    assert not _is_protected_path(str(tmp_path / "author.json"))
    contents = search_file_contents("zebra", folder=str(tmp_path))
    assert "normalvalue" in contents
    assert "secretvalue" not in contents
    found = find_files("secrets", root=str(tmp_path))
    assert "secrets.json" not in found


def test_secret_named_files_never_indexed(tmp_path):
    if not di.fts5_available():
        pytest.skip("SQLite FTS5 is unavailable")
    data = tmp_path / "data"
    data.mkdir()
    root = tmp_path / "docs"
    root.mkdir()
    (root / "secrets.json").write_text("zebra secretvalue")
    (root / "a.txt").write_text("zebra normalvalue")
    di.set_data_dir(str(data))
    try:
        from core.funnel import toolbox_embeddings
        with mock.patch.object(
                toolbox_embeddings,
                "request_embedding_model_download",
                return_value={"started": False}):
            di.index_files(
                str(root), knowledge_db_path=str(tmp_path / "k.db"))
        result = di.search_indexed_files("zebra")
        assert "normalvalue" in result
        assert "secretvalue" not in result
        assert "secrets.json" not in result
    finally:
        di.set_data_dir(None)


def test_credential_fact_variants_never_surface(tmp_path):
    cases = [
        ("wifi_pass", "hunter2"), ("pass_phrase", "hunter2"),
        ("otp_code", "123456"), ("totp", "abc"),
        ("seed_phrase", "word word"), ("mnemonic", "word"),
        ("privatekey", "abc"), ("bearer", "abc"), ("cvv", "123"),
        ("mpin", "1234"), ("pwd", "x"),
        ("note", "pin: 1234"), ("note", "otp is 123456"),
        ("note", "passcode is 1234"),
    ]
    for key, value in cases:
        assert looks_like_credential(key, value), (key, value)
    assert not looks_like_credential("bus_pass", "monthly")
    assert not looks_like_credential("favourite_colour", "blue")
    store = MemoryStore(db_path=str(tmp_path / "m.db"))
    store.save_fact("personal", "zebra_key", "zebra value")
    conn = sqlite3.connect(str(tmp_path / "m.db"))
    for index, (key, value) in enumerate(cases):
        conn.execute(
            "INSERT INTO facts (category, key, value) VALUES (?, ?, ?)",
            ("personal", f"{key}_{index}", value + " zebra"))
    conn.commit()
    conn.close()
    rows = store.search_facts("zebra")
    assert [row["key"] for row in rows] == ["zebra_key"]


def test_file_scheme_protected_source_never_surfaces(tmp_path):
    secret = tmp_path / "credentials.json"
    secret.write_text("{}")
    live = tmp_path / "a.txt"
    live.write_text("zebra")
    sources = [
        f"file://{secret}", f"file:///{secret}", f"FILE://{secret}",
        f"ftp://example.com/credentials.json",
    ]
    for index, source in enumerate(sources):
        store = KnowledgeStore(db_path=str(tmp_path / f"k{index}.db"))
        store.add_document(
            "note:x", "x", "zebra secretpassage", source=source)
        assert store.search("zebra")["results"] == [], source
        assert store.get_document(1) is None, source
    store = KnowledgeStore(db_path=str(tmp_path / "kweb.db"))
    store.add_document(
        "web:page", "page", "zebra webpassage",
        source="https://example.com/credentials.json")
    assert len(store.search("zebra")["results"]) == 1


def test_missing_local_source_and_unstated_disk_doc_are_stale(tmp_path):
    store = KnowledgeStore(db_path=str(tmp_path / "k.db"))
    store.add_document(
        "note:gone", "gone.txt", "zebra gonepassage",
        source=str(tmp_path / "gone.txt"))
    result = store.search("zebra")
    assert result["results"] == []
    assert result["stale_dropped"] == 1
    live = tmp_path / "a.txt"
    live.write_text("zebra newcontent")
    store.add_document(
        "disk:a", "a.txt", "zebra oldpassage", source=str(live))
    changed = store.search_documents("zebra")
    assert changed["stale_changed"] == 1
    assert changed["results"][0]["stale_changed"] is True


def test_document_list_pagination_skips_protected_once(tmp_path):
    store = KnowledgeStore(db_path=str(tmp_path / "k.db"))
    for i in range(3):
        live = tmp_path / f"live{i}.txt"
        live.write_text("zebra")
        store.add_document(
            f"disk:live{i}", live.name, "zebra", source=str(live))
    store.add_document(
        "disk:sec", "credentials.json", "zebra",
        source=str(tmp_path / "credentials.json"))
    page1 = [f["title"] for f in store.list_document_files(
        limit=2, offset=0)]
    page2 = [f["title"] for f in store.list_document_files(
        limit=2, offset=2)]
    assert page1 == ["live2.txt", "live1.txt"]
    assert page2 == ["live0.txt"]


def test_palette_huge_query_bounded():
    entries = [
        {"label": f"Open app {i}", "description": "browser tool",
         "action_id": "tool_x"} for i in range(50)]
    started = time.time()
    assert rank_entries(entries, "x" * 100000) == []
    assert time.time() - started < 5
    assert rank_entries(entries, "open app 1")


def test_history_huge_query_never_raises(tmp_path):
    store = MemoryStore(db_path=str(tmp_path / "m.db"))
    store.log_message("user", "zebra message")
    assert store.search_history("x" * 1000000) == []
    assert store.count_history_matches("x" * 1000000) == 0
    assert len(store.search_history("zebra")) == 1


def test_photo_search_fingerprint_and_echo(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    root = tmp_path / "photos"
    root.mkdir()
    di.set_data_dir(str(data))
    try:
        conn = di._connect()
        di._ensure_schema(conn)
        conn.close()
        photo = root / "\u202ebeach.jpg"
        photo.write_bytes(b"fake1234")
        stat = photo.stat()
        conn = sqlite3.connect(str(data / "disk_index.sqlite3"))
        conn.execute(
            "INSERT INTO photos (path, name, taken_at, taken_source, "
            "location, mtime, size, caption_status, indexed_at, "
            "ctime, ino) VALUES (?, ?, ?, 'exif', ?, ?, ?, 'done', "
            "?, ?, ?)",
            (str(photo), photo.name, 1700000000,
             "\u202eParis\nforged", stat.st_mtime, stat.st_size,
             time.time(), stat.st_ctime, stat.st_ino))
        conn.execute(
            "INSERT INTO photo_captions VALUES (?, ?, ?, ?)",
            (str(photo), "\u202esunset " + "x" * 5000, "",
             time.time()))
        conn.commit()
        conn.close()
        found = di.search_photos_by_name("beach")
        assert len(found["results"]) == 1
        row = found["results"][0]
        assert "\u202e" not in row["name"]
        assert "\u202e" not in row["location"]
        assert "\n" not in row["location"]
        caption = di.search_photos_by_caption("sunset")
        assert "\u202e" not in caption["results"][0]["caption"]
        assert len(caption["results"][0]["caption"]) <= 503
        conn = sqlite3.connect(str(data / "disk_index.sqlite3"))
        conn.execute(
            "UPDATE photos SET ctime = ? WHERE path = ?",
            (stat.st_ctime - 3600, str(photo)))
        conn.commit()
        conn.close()
        photo.write_bytes(b"FAKE1234")
        os.utime(photo, (stat.st_atime, stat.st_mtime))
        swapped = di.search_photos_by_name("beach")
        assert swapped["results"] == []
        assert swapped["stale_dropped"] == 1
    finally:
        di.set_data_dir(None)


def test_note_line_echo_clean():
    line = _note_line(
        {"title": "\u202eZebra\nforged", "text": "hello",
         "added": "2026-01-01", "context": "\u202eevil\nforged"}, 1)
    assert "\u202e" not in line
    assert "\n" not in line


def test_settings_search_huge_query_bounded():
    from core import settings_search as ss
    started = time.time()
    assert ss.match_cards("word " * 20000, ["Appearance"] * 100) == []
    assert time.time() - started < 5
    assert ss.match_cards("appearance", ["Appearance"])
