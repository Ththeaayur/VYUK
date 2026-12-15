import json
import statistics
import tempfile
import time
import unittest

try:
    from _census import DESKTOP_OFFERED_COUNT, DESKTOP_PAYLOAD_BYTES
except ImportError:
    from tests._census import DESKTOP_OFFERED_COUNT, DESKTOP_PAYLOAD_BYTES


def _cpu_ms(fn, repeats=5):
    times = []
    for _ in range(repeats):
        start = time.process_time()
        fn()
        times.append((time.process_time() - start) * 1000)
    return min(times)


class Round6PerfBudgetTests(unittest.TestCase):
    def test_keyword_scores_warm_budget_and_equivalence(self):
        from core.funnel import toolbox_tokens
        from core.funnel.tools_registry import tools

        query = "send a whatsapp message to mom"
        warm = toolbox_tokens.keyword_scores(tools, query)
        toolbox_tokens._KEYWORD_TOKEN_CACHE.clear()
        cold = toolbox_tokens.keyword_scores(tools, query)
        self.assertEqual(warm, cold)
        self.assertLess(
            _cpu_ms(lambda: toolbox_tokens.keyword_scores(tools, query)),
            25.0)

    def test_skill_search_warm_budget_and_equivalence(self):
        from core import skill_search

        index = skill_search.build_index()
        query = "send a whatsapp message to mom"
        ranked = skill_search.search(index, query, limit=None)
        plain = skill_search.search(
            {"entries": index["entries"]}, query, limit=None)
        self.assertEqual(ranked, plain)
        self.assertLess(
            _cpu_ms(lambda: skill_search.search(index, query)), 10.0)
        self.assertLess(_cpu_ms(lambda: skill_search.build_index()), 25.0)

    def test_desktop_declarations_warm_budget_and_isolation(self):
        from core.funnel import tool_profiles
        from core.funnel.tools_registry import tools

        first = tool_profiles.desktop_declarations(tools)
        self.assertEqual(len(first), DESKTOP_OFFERED_COUNT)
        self.assertEqual(len(json.dumps(first)), DESKTOP_PAYLOAD_BYTES)
        first[0]["description"] = "mutated by caller"
        second = tool_profiles.desktop_declarations(tools)
        self.assertNotEqual(second[0]["description"], "mutated by caller")
        self.assertEqual(len(json.dumps(second)), DESKTOP_PAYLOAD_BYTES)
        self.assertLess(
            _cpu_ms(lambda: tool_profiles.desktop_declarations(tools)),
            50.0)

    def test_dispatch_overhead_budget(self):
        from core.funnel.tools_registry import ToolRegistry

        registry = ToolRegistry()
        registry.register(
            "round6_perf_dummy", "dummy",
            {"type": "object", "properties": {}},
            lambda: {"ok": True})
        registry.execute("round6_perf_dummy", {})
        times = []
        for _ in range(50):
            start = time.process_time()
            registry.execute("round6_perf_dummy", {})
            times.append((time.process_time() - start) * 1000)
        self.assertLess(statistics.median(times), 10.0)

    def test_audit_chain_warm_and_incremental_reads(self):
        from core import audit_chain

        with tempfile.TemporaryDirectory() as tmp:
            audit_chain.configure(data_dir=tmp, max_bytes=10 ** 9)
            try:
                for i in range(1500):
                    audit_chain.append(
                        "tool", {"name": "x", "i": i, "note": "y" * 80})
                cold_start = time.process_time()
                cold = audit_chain.read_trusted(limit=50)
                cold_ms = (time.process_time() - cold_start) * 1000
                self.assertTrue(cold["ok"])
                warm_ms = _cpu_ms(
                    lambda: audit_chain.read_trusted(limit=50))
                self.assertLess(warm_ms, 25.0)
                audit_chain.append("tool", {"name": "z"})
                start = time.process_time()
                after = audit_chain.read_trusted(limit=50)
                incremental_ms = (time.process_time() - start) * 1000
                self.assertTrue(after["ok"])
                self.assertEqual(after["entries"][0]["data"]["name"], "z")
                self.assertLess(incremental_ms, max(50.0, cold_ms))
                full = audit_chain._verified_prefix_uncached()
                cached = audit_chain._verified_cached()
                self.assertEqual(full[0], cached[0])
                self.assertEqual(full[1], cached[1])
                self.assertEqual(full[3], cached[3])
            finally:
                audit_chain.reset_configuration()

    def test_stem_and_stop_flag_path_are_cached(self):
        from core import failsafe
        from core.funnel.toolbox_tokens import stem

        stem("running")
        hits_before = stem.cache_info().hits
        self.assertEqual(stem("running"), "run")
        self.assertGreater(stem.cache_info().hits, hits_before)
        self.assertIs(failsafe._default_stop_flag_path(),
                      failsafe._default_stop_flag_path())


if __name__ == "__main__":
    unittest.main()
