import datetime
import sqlite3
import struct
from unittest import mock

import pytest

from core import disk_index as di
from core.command_palette import filter_entries, rank_entries
from core.desktop.app_management import AppManagement
from core.memory.knowledge import (
    EMBEDDING_DIMS,
    EMBEDDING_MODEL_NAME,
    KnowledgeStore,
    _query_terms,
)
from core.memory.memory import MemoryStore
from core.skills_plus_apps_files import find_files
from core.skills_system2_processes import search_file_contents


def test_protected_source_never_surfaces_any_doc_id(tmp_path):
    secret = tmp_path / "credentials.json"
    secret.write_text("{}")
    live = tmp_path / "a.txt"
    live.write_text("zebra")
    for index, doc_id in enumerate((
            " disk:secret", "disk :secret", "disk\uff1asecret",
            "web:secret", "", "note:secret")):
        store = KnowledgeStore(db_path=str(tmp_path / f"k{index}.db"))
        store.add_document(
            doc_id, "credentials.json", "zebra secretpassage",
            source=str(secret))
        assert store.search("zebra")["results"] == []
        assert store.search_documents("zebra")["results"] == []
        assert store.get_document(1) is None
        assert store.get_document_passages(str(secret)) == []
        assert store.count_document_passages(str(secret)) == 0
    store = KnowledgeStore(db_path=str(tmp_path / "kweb.db"))
    store.add_document(
        "web:page", "page", "zebra webpassage",
        source="https://example.com/credentials.json")
    assert len(store.search("zebra")["results"]) == 1
    missing = tmp_path / "gone.txt"
    store.add_document(
        " disk:gone", "gone.txt", "zebra gonepassage",
        source=str(missing))
    titles = [r["title"] for r in store.search("zebra")["results"]]
    assert "gone.txt" not in titles


def test_changed_file_passage_flagged_stale(tmp_path):
    live = tmp_path / "a.txt"
    live.write_text("zebra newcontent here")
    store = KnowledgeStore(db_path=str(tmp_path / "k.db"))
    store.add_document(
        "disk:a", "a.txt", "zebra oldpassage", source=str(live))
    stat = live.stat()
    store.set_file_state(str(live), stat.st_mtime, stat.st_size, 1)
    fresh = store.search_documents("zebra")
    assert fresh["stale_changed"] == 0
    assert "stale_changed" not in fresh["results"][0]
    store.set_file_state(str(live), 1000.0, 5, 1)
    changed = store.search_documents("zebra")
    assert changed["stale_changed"] == 1
    assert changed["results"][0]["stale_changed"] is True
    assert store.search("zebra")["stale_changed"] == 1
    passages = store.get_document_passages(str(live))
    assert passages[0]["stale_changed"] is True
    from core.w6_wiring import knowledge_prompt_lines
    lines = knowledge_prompt_lines(
        "zebra", db_path=str(tmp_path / "k.db"))
    assert any("changed since indexing" in line for line in lines)


def test_query_terms_bounded(tmp_path):
    query = " ".join(f"term{i}" for i in range(5000))
    assert len(_query_terms(query)) == 32
    assert len(_query_terms("x" * 5000)[0]) == 128
    live = tmp_path / "a.txt"
    live.write_text("zebra")
    store = KnowledgeStore(db_path=str(tmp_path / "k.db"))
    store.add_document(
        "disk:a", "a.txt", "zebra passage", source=str(live))
    assert store.search(query)["results"] == []
    memory = MemoryStore(db_path=str(tmp_path / "m.db"))
    memory.save_fact("personal", "zebra_key", "zebra value")
    assert memory.search_facts(query) == []


def test_search_limits_zero_and_huge(tmp_path):
    live = tmp_path / "a.txt"
    live.write_text("zebra")
    store = KnowledgeStore(db_path=str(tmp_path / "k.db"))
    store.add_document(
        "disk:a", "a.txt", "zebra passage", source=str(live))
    for limit in (0, -1):
        assert store.search("zebra", limit=limit)["results"] == []
        assert store.search_documents(
            "zebra", limit=limit)["results"] == []
        assert store.semantic_search(
            "zebra", limit=limit)["results"] == []
    from core.document_memory import search_documents
    assert search_documents(
        "zebra", limit=0,
        db_path=str(tmp_path / "k.db"))["results"] == []
    memory = MemoryStore(db_path=str(tmp_path / "m.db"))
    memory.save_fact("personal", "zebra_key", "zebra value")
    assert len(memory.search_facts("zebra", limit=10 ** 30)) == 1
    assert memory.search_facts("zebra", limit=0) == []


def test_fact_partial_and_typo_marked(tmp_path):
    memory = MemoryStore(db_path=str(tmp_path / "m.db"))
    memory.save_fact("personal", "zebra_key", "zebra value")
    strict = memory.search_facts("zebra")
    assert "partial_match" not in strict[0]
    partial = memory.search_facts("zebra nonexistentword")
    assert partial[0]["partial_match"] is True
    typo = memory.search_facts("zebrq")
    assert typo and typo[0]["typo_corrected"] is True


def test_semantic_hit_ranks_before_partial_fts(tmp_path):
    live = tmp_path / "a.txt"
    live.write_text("zebra")
    other = tmp_path / "b.txt"
    other.write_text("unrelated")
    store = KnowledgeStore(db_path=str(tmp_path / "k.db"))
    store.add_document(
        "disk:a", "a.txt", "zebra only passage", source=str(live))
    row_b = store.add_document(
        "disk:b", "b.txt", "completely different words",
        source=str(other))
    vector = [1.0] + [0.0] * (EMBEDDING_DIMS - 1)
    conn = sqlite3.connect(tmp_path / "k.db")
    conn.execute(
        "INSERT INTO embeddings (doc_rowid, model, dims, vector) "
        "VALUES (?, ?, ?, ?)",
        (row_b, EMBEDDING_MODEL_NAME, EMBEDDING_DIMS,
         struct.pack(f"<{EMBEDDING_DIMS}f", *vector)))
    conn.commit()
    conn.close()

    class Embedder:
        def embed(self, texts):
            return [vector]

    result = store.search(
        "zebra apple", limit=2, embedder=Embedder())
    titles = [r["title"] for r in result["results"]]
    assert titles == ["b.txt", "a.txt"]
    assert result["partial_matches"] == 1


def test_echo_bidi_control_stripped_everywhere(tmp_path):
    (tmp_path / "b.txt").write_text("zebra \u202eevil\u200b\n")
    live = search_file_contents("zebra", folder=str(tmp_path))
    assert "\u202e" not in live and "\u200b" not in live
    assert "zebra evil" in live
    found = find_files("b\u202etxt", root=str(tmp_path))
    assert "\u202e" not in found
    store = KnowledgeStore(db_path=str(tmp_path / "k.db"))
    source = tmp_path / "b.txt"
    store.add_document(
        "disk:b", "b\u202etxt", "\u202ezebra passage",
        source=str(source))
    listed = store.list_document_files()
    assert "\u202e" not in listed[0]["title"]
    assert "\u202e" not in listed[0]["snippet"]


@pytest.fixture()
def indexed(tmp_path):
    if not di.fts5_available():
        pytest.skip("SQLite FTS5 is unavailable")
    data = tmp_path / "data"
    data.mkdir()
    root = tmp_path / "docs"
    root.mkdir()
    di.set_data_dir(str(data))
    yield root, tmp_path / "knowledge.db"
    di.set_data_dir(None)


def _index(root, kdb):
    from core.funnel import toolbox_embeddings
    with mock.patch.object(
            toolbox_embeddings,
            "request_embedding_model_download",
            return_value={"started": False}):
        return di.index_files(
            str(root), knowledge_db_path=str(kdb))


def test_disk_snippet_clean_capped_and_limit_zero(indexed):
    root, kdb = indexed
    (root / "a.txt").write_text(
        "zebra \u202eevil " + "x" * 5000 + "\n")
    _index(root, kdb)
    found = di.search_indexed_files("zebra")
    assert "\u202e" not in found
    assert len(found) < 1200
    assert "nothing was searched" in di.search_indexed_files(
        "zebra", limit=0)
    assert di.search_files_by_mtime(
        datetime.date.today(), datetime.date.today(),
        limit=0) == []


def test_mtime_tz_aware_uses_local_date(indexed, monkeypatch):
    root, kdb = indexed
    (root / "a.txt").write_text("zebra alpha")
    _index(root, kdb)
    import os
    import time
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    try:
        local_today = datetime.datetime.now(
            datetime.timezone(datetime.timedelta(hours=5, minutes=30))
        ).date()
        start = datetime.datetime(
            local_today.year, local_today.month, local_today.day,
            0, 30,
            tzinfo=datetime.timezone(
                datetime.timedelta(hours=5, minutes=30)))
        rows = di.search_files_by_mtime(start, start)
        assert [r["name"] for r in rows] == ["a.txt"]
        assert rows[0]["mtime_date"] == local_today.isoformat()
        assert os.environ["TZ"] == "Asia/Kolkata"
    finally:
        monkeypatch.delenv("TZ", raising=False)
        time.tzset()


def test_palette_shapes_never_crash():
    entries = [
        {"label": "Chrome", "description": "browser",
         "tool_name": "open_chrome"},
        "junk",
        {"label": 123, "description": None},
        {"label": "Chat", "tool_name": "open_chat"},
    ]
    ranked = rank_entries(
        entries, "ch",
        goal_ranks={"open_chat": float("nan"),
                    "open_chrome": "high"})
    assert [e["label"] for e in ranked] == ["Chrome", "Chat"]
    assert rank_entries("junk", "ch") == []
    assert rank_entries(entries, 123) == []
    assert rank_entries(entries, "ch", goal_ranks="junk")
    shown, hidden = filter_entries(entries, "ch", cap="junk")
    assert shown and hidden == 0
    shown, hidden = filter_entries(entries, "ch", cap=0)
    assert shown == [] and hidden == 2


def test_app_search_bounds_and_echo_clean():
    class Backend:
        def run(self, argv, timeout):
            header = "Name    Id    Version    Source\n"
            header += "----    --    -------    ------\n"
            rows = "".join(
                f"App{i}\u202e    Id{i}    1.0    winget\n"
                for i in range(80))
            return 0, header + rows, ""

    manager = AppManagement(backend=Backend())
    result = manager.search("app")
    assert result["ok"] is True
    assert len(result["candidates"]) == 50
    assert "\u202e" not in result["candidates"][0]["name"]
    too_long = manager.search("x" * 500)
    assert too_long["ok"] is False
    assert "too long" in too_long["reason"]
