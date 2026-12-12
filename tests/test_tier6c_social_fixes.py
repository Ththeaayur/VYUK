"""Tier 6 Group C fixes: social stores (C-2, C-4, C-6, C-8).

Temp dirs only; no production callers exist for these modules.
"""
import json
import os

import pytest

from core.social_people_graph import (
    GraphError,
    PeopleGraph,
    load_graph,
    save_graph,
)
from core.social_relational_memory import (
    add_turning_point,
    default_store_path,
    list_turning_points,
    sweep_old_turning_points,
)


def _store(tmp_path):
    return str(tmp_path / "social_relational_v573.json")


def test_c1_default_store_is_data_dir(tmp_path, monkeypatch):
    # Default store lives under core.config.DATA_DIR, not a
    # repo-relative ../data path.
    from core.config import DATA_DIR

    assert os.path.normpath(default_store_path()) == os.path.normpath(
        str(DATA_DIR / "social_relational_v573.json"))


def test_c2_id_never_reused_after_sweep(tmp_path):
    path = _store(tmp_path)
    a = add_turning_point(path, "Him", "2020-01-01", "e1", "s1")
    b = add_turning_point(path, "Him", "2020-06-01", "e2", "s2")
    c = add_turning_point(path, "Him", "2020-06-15", "e3", "s3")
    assert (a["id"], b["id"], c["id"]) == ("tp-1", "tp-2", "tp-3")
    # Sweep archives only the oldest (age > 180d on 2020-07-01).
    archived = sweep_old_turning_points(path, "2020-07-01")
    assert archived == ["tp-1"]
    d = add_turning_point(path, "Him", "2020-07-02", "e4", "s4")
    # Must be tp-4, not a reused tp-1/tp-3; archived tp-1 keeps its id.
    assert d["id"] == "tp-4"
    ids = [e["id"] for e in list_turning_points(path, "Him")]
    assert len(ids) == len(set(ids))
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    all_ids = [e["id"] for e in data["turning_points"]
               + data["archived_turning_points"]]
    assert len(all_ids) == len(set(all_ids))


def test_c4_corrupt_file_quarantined_fresh_store(tmp_path):
    path = _store(tmp_path)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("{not json")
    result = list_turning_points(path, "Him")
    assert result == []
    # Original bytes preserved under a timestamped .corrupt-* name.
    quarantined = [p for p in os.listdir(tmp_path)
                   if ".corrupt-" in p]
    assert len(quarantined) == 1
    with open(os.path.join(tmp_path, quarantined[0]),
              encoding="utf-8") as handle:
        assert handle.read() == "{not json"
    # Non-dict top-level JSON is quarantined the same way.
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("[1, 2, 3]")
    assert list_turning_points(path, "Him") == []
    assert len([p for p in os.listdir(tmp_path)
                if ".corrupt-" in p]) == 2


def test_c5_sweep_skips_bad_entry(tmp_path):
    path = _store(tmp_path)
    add_turning_point(path, "Him", "2020-01-01", "old", "sig")
    add_turning_point(path, "Him", "2021-01-01", "new", "sig")
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    # Legacy entry: no pinned/milestone keys, garbage date.
    data["turning_points"].append(
        {"id": "tp-99", "person": "Him", "date": "garbage",
         "event": "legacy", "significance": "sig"})
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    archived = sweep_old_turning_points(path, "2021-06-01")
    assert archived == ["tp-1"]  # sweep completed despite bad entry
    assert any(e["id"] == "tp-99"
               for e in list_turning_points(path, "Him"))


def test_c6_atomic_save_creates_parent_dir(tmp_path):
    graph = PeopleGraph()
    graph.add_edge("Alice", "Bob", "friend", "user_stated 2026-01-01")
    nested = str(tmp_path / "deep" / "nested" / "graph.json")
    assert save_graph(graph, nested) == nested
    assert os.path.isfile(nested)
    assert load_graph(nested).neighbours("Alice") == [
        ("Bob", "friend", "out")]
    # No stray temp files left behind.
    assert [p for p in os.listdir(os.path.dirname(nested))
            if p.endswith(".tmp")] == []


def test_c7_wrong_shape_load_quarantines_and_refuses(tmp_path):
    valid_path = str(tmp_path / "valid.json")
    with open(valid_path, "w", encoding="utf-8") as handle:
        json.dump({"nodes": ["Alice", "Bob", "Carol"],
                   "edges": [
                       {"a": "Alice", "b": "Bob", "type": "friend",
                        "provenance": "user_stated 2026-01-01"},
                   ]}, handle)
    graph = load_graph(valid_path)
    assert graph.neighbours("Alice") == [("Bob", "friend", "out")]
    assert "Carol" in graph.nodes
    assert os.path.isfile(valid_path)
    assert [p for p in os.listdir(tmp_path)
            if ".corrupt-" in p] == []
    path = str(tmp_path / "graph.json")
    payload = {"nodes": ["Alice", "Bob", "Carol"],
               "edges": [
                   {"a": "Alice", "b": "Bob", "type": "friend",
                    "provenance": "user_stated 2026-01-01"},
                   {"a": "Alice", "b": "Carol", "type": "friend",
                    "provenance": ""},
                   {"a": "Alice"},
               ]}
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    with pytest.raises(GraphError, match="set aside"):
        load_graph(path)
    assert not os.path.exists(path)
    quarantined = [p for p in os.listdir(tmp_path)
                   if ".corrupt-" in p]
    assert len(quarantined) == 1
    with open(os.path.join(tmp_path, quarantined[0]),
              encoding="utf-8") as handle:
        assert json.load(handle) == payload
    with pytest.raises(GraphError):
        PeopleGraph.from_json(["not", "a", "dict"])
    with pytest.raises(GraphError):
        PeopleGraph.from_json({"unexpected": []})
    with pytest.raises(GraphError):
        PeopleGraph.from_json({"nodes": "Alice", "edges": []})
    with pytest.raises(GraphError):
        PeopleGraph.from_json({"nodes": [], "edges": {}})


def test_c8_no_duplicate_edges():
    graph = PeopleGraph()
    first = graph.add_edge("Alice", "Bob", "friend",
                           "user_stated 2026-01-01")
    second = graph.add_edge("Alice", "Bob", "friend",
                            "user_stated 2026-01-01")
    assert second == first
    assert len(graph.edges) == 1
    assert graph.neighbours("Alice") == [("Bob", "friend", "out")]
    # Same endpoints, different type/provenance: a distinct edge.
    graph.add_edge("Alice", "Bob", "colleague",
                   "user_stated 2026-02-01")
    assert len(graph.edges) == 2
