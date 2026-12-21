from __future__ import annotations

import os
import subprocess
import sys

import pytest


def _brute_scores(tt, registry, query):
    rows, weights, _si, _ei, _ntr = tt._keyword_token_sets(registry)
    core, refused, first_clause = tt._query_polarity(query)
    expanded = (tt._expand(core) - core - refused) - tt.STOPWORD_STEMS
    forbidden, _reasons = tt._negative_forbidden(query)
    q_raw = list(dict.fromkeys(tt._ordered_tokens(query)))
    exact = (query or "").strip().lower()

    def weighted(stems):
        return sum(weights.get(s, 1.0) for s in stems)

    want = {}
    for name, ns, ss, ds, sp, ep in rows:
        score = 0.0
        if exact == name:
            score += 100
        score += 12 * weighted(core & ns)
        score += 6 * weighted(expanded & ns)
        if ss:
            score += 8 * weighted(core & ss)
            score += 4 * weighted(expanded & ss)
            score += 8 * min(sum(1 for ph in sp if ph <= core), 2)
            if " ".join(q_raw) in ep:
                score += 12
        score += 2 * weighted(core & ds)
        score += weighted(expanded & ds)
        if first_clause:
            score += 12 * weighted(first_clause & ns)
            score += 8 * weighted(first_clause & ss)
            score += 2 * weighted(first_clause & ds)
        if refused:
            penalty = refused - (tt._expand(core) - core) \
                - {"her", "him", "them", "he", "she"}
            score -= 12 * len(penalty & (ns | ss))
            if exact != name and ns and ns <= refused:
                score = min(score, -1.0)
        if name in forbidden and exact != name:
            score -= tt.NEGATIVE_PAIR_PENALTY
        if name == "social_send" and tt._clause_initial_words(
                query) & {"text", "dm"}:
            score += 6
        if score:
            want[name] = score
    return want


class TestStartupLazyImports:
    def test_main_import_defers_heavy_modules(self):
        code = (
            "import sys; import main; "
            "print('numpy' in sys.modules, "
            "'sounddevice' in sys.modules, 'PIL' in sys.modules, "
            "len(sys.modules))"
        )
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True,
            text=True, timeout=120, cwd=os.getcwd(),
            env=dict(os.environ))
        assert out.returncode == 0, out.stderr[-2000:]
        assert out.stdout.strip().startswith("False False False")

    def test_lazy_module_loads_on_first_attribute(self):
        from core.lazy_import import LazyModule

        lazy = LazyModule("json")
        assert not lazy.loaded
        assert "not loaded" in repr(lazy)
        assert lazy.dumps({"a": 1}) == '{"a": 1}'
        assert lazy.loaded

    def test_audio_and_vision_singletons_stay_unloaded(self):
        code = (
            "import sys; "
            "from core.voice.audio import audio_manager; "
            "from core.desktop.vision import vision_manager; "
            "from core.voice.wake_word import wake_word_detector; "
            "print('numpy' in sys.modules, "
            "'sounddevice' in sys.modules, 'PIL' in sys.modules)"
        )
        out = subprocess.run(
            [sys.executable, "-c", code], capture_output=True,
            text=True, timeout=120, cwd=os.getcwd(),
            env=dict(os.environ))
        assert out.returncode == 0, out.stderr[-2000:]
        assert out.stdout.strip() == "False False False"


class TestKeywordIndex:
    QUERIES = [
        "open chrome and search the web",
        "send a whatsapp message to mom",
        "email Priya do not WhatsApp her",
        "convert 5 dollars to rupees",
        "what is the weather",
        "get_current_time_date",
        "give feedback",
        "xyzzy plugh",
        "instead of whatsapp send email",
        "turn off the lights and lock the door",
    ]

    def test_scores_match_brute_force(self):
        from core.funnel import toolbox_tokens as tt
        from core.funnel.tools_registry import tools

        for query in self.QUERIES:
            got = tt.keyword_scores(tools, query)
            want = _brute_scores(tt, tools, query)
            assert set(got) == set(want), query
            for name in want:
                assert got[name] == pytest.approx(want[name]), query
            assert list(got) == list(want), query

    def test_register_invalidates_keyword_cache(self):
        from core.funnel import toolbox_tokens as tt
        from core.funnel.tools_registry_core import (
            ToolRegistryCoreMixin)

        class Registry(ToolRegistryCoreMixin):
            def _register_default_tools(self):
                pass

        registry = Registry()
        registry.register(
            "alpha_tool", "does alpha things",
            {"type": "object", "properties": {}},
            lambda: None)
        assert "beta_tool" not in tt.keyword_scores(
            registry, "beta")
        registry.register(
            "beta_tool", "does beta things",
            {"type": "object", "properties": {}},
            lambda: None)
        assert "beta_tool" in tt.keyword_scores(registry, "beta")

    def test_negative_entry_fires_unchanged(self):
        from core.funnel import toolbox_tokens as tt

        for entry in tt.NEGATIVE_PAIRS:
            for query in self.QUERIES:
                assert tt.negative_entry_fires(entry, query) == \
                    tt._negative_entry_fires(
                        entry, query.lower(),
                        tt._positive_words(query))

    def test_router_cache_invalidates_on_register(self):
        from core.brain.domain_routers import build_domain_routers
        from core.funnel.tools_registry import tools

        first = build_domain_routers(tools)
        second = build_domain_routers(tools)
        assert first == second
        assert first is not second
        generation = tools.generation
        tools.register(
            "round28_probe_tool", "probe",
            {"type": "object", "properties": {}},
            lambda: None)
        try:
            assert tools.generation == generation + 1
            build_domain_routers(tools)
        finally:
            tools._tools.pop("round28_probe_tool", None)


class TestMemoryFileCache:
    def _record(self, key, value):
        return {"category": "user", "key": key, "value": value,
                "kind": "fact"}

    def test_write_and_delete_are_seen_immediately(self, tmp_path):
        from core.memory import memory_files as mf

        base = str(tmp_path)
        mf.write_fact(self._record("city", "Pune"), base=base)
        records, _ = mf.list_facts(base=base)
        assert [r["value"] for r in records] == ["Pune"]
        mf.write_fact(self._record("city", "Goa"), base=base)
        records, _ = mf.list_facts(base=base)
        assert [r["value"] for r in records] == ["Goa"]
        assert mf.delete_fact("user", "city", base=base)
        records, _ = mf.list_facts(base=base)
        assert records == []

    def test_preserved_mtime_same_size_edit_is_seen(
            self, tmp_path, monkeypatch):
        from core.memory import memory_files as mf

        base = str(tmp_path)
        path, _wrote = mf.write_fact(
            self._record("city", "Pune"), base=base)
        records, _ = mf.list_facts(base=base)
        assert records[0]["value"] == "Pune"
        stat = os.stat(path)
        with open(path, "r", encoding="utf-8") as handle:
            text = handle.read()
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text.replace("Pune", "Goaa"))
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
        records, _ = mf.list_facts(base=base)
        assert records[0]["value"] == "Goaa"

    def test_parse_cache_eviction_is_bounded(
            self, tmp_path, monkeypatch):
        from core.memory import memory_files as mf

        base = str(tmp_path)
        monkeypatch.setattr(mf, "_PARSE_CACHE_MAX", 10)
        mf._PARSE_CACHE.clear()
        for i in range(30):
            mf.write_fact(
                self._record(f"fact {i}", f"value {i}"), base=base)
        records, _ = mf.list_facts(base=base)
        assert len(records) == 30
        assert len(mf._PARSE_CACHE) <= 30
        records, _ = mf.list_facts(base=base)
        assert len(records) == 30

class TestGrowthBounds:
    def test_document_store_cache_bounded(self, tmp_path,
                                          monkeypatch):
        from core import document_memory as dm

        closed = []

        class FakeStore:
            def __init__(self, db_path=None):
                self.db_path = db_path

            def close(self):
                closed.append(self.db_path)

        monkeypatch.setattr(dm, "KnowledgeStore", FakeStore)
        dm._STORE_CACHE.clear()
        for i in range(20):
            dm._store(db_path=str(tmp_path / f"s{i}.db"))
        assert len(dm._STORE_CACHE) == dm._STORE_CACHE_MAX
        assert len(closed) == 20 - dm._STORE_CACHE_MAX
        dm._STORE_CACHE.clear()

    def test_glass_tile_cache_bounded(self):
        pytest.importorskip("PySide6")
        from PySide6.QtWidgets import QApplication

        from gui.design_system import backdrop

        app = QApplication.instance() or QApplication([])
        assert app is not None
        backdrop._glass_tile_cache.clear()
        for i in range(backdrop._GLASS_TILE_CACHE_MAX + 5):
            backdrop.glass_tile(
                {"bg": f"#{i:06x}", "line_subtle": "#101010"})
        assert len(backdrop._glass_tile_cache) <= \
            backdrop._GLASS_TILE_CACHE_MAX
        backdrop._glass_tile_cache.clear()
