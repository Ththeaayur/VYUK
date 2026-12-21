import copy
import math
import unittest

try:
    from core.brain import domain_routers as dr
    from core.funnel.tools_registry import tools as _registry
    from core.funnel.toolbox_declarations import (
        _unsupported_task_message, activity_usage_counts,
        compute_resident_tool_names, gemini_decl_for_names,
        parse_activity_counts, resident_declarations)
    from core.funnel.toolbox_embeddings import (
        _cosine, ranking_scores, semantic_scores, set_embedder)
    from core.funnel.toolbox_findcall import _find, use_toolbox
    from core.funnel.toolbox_tokens import (
        _expand, keyword_scores, query_stems, rank_tools_keyword)
    from core.funnel.tool_profiles import (
        assert_budget_headroom, profile_declarations)
except Exception as exc:
    raise unittest.SkipTest(f"core modules unavailable: {exc}")


HELD_OUT = [
    ("turn the fan on in the living room", "home_control"),
    ("dim the hallway lights to half", "home_control"),
    ("is the front door locked", "home_control"),
    ("set the thermostat to twenty two", "home_control"),
    ("move the invoices folder to the archive drive", "file_control"),
    ("what is twelve percent of nine hundred", "quick_math"),
    ("pause the video", "media_control"),
    ("turn it up a little", "adjust_volume"),
    ("what is on my calendar tomorrow", "get_upcoming_events"),
    ("cancel tomorrows standup", "cancel_calendar_event"),
    ("translate thank you into japanese", "translations"),
    ("how do you say goodbye in spanish", "translations"),
    ("do i need a jacket today", "get_weather"),
    ("check my email for the invoice", "search_email"),
    ("any emails from priya", "search_email"),
    ("restart the router", "network_control"),
    ("how much ram do i have", "get_system_info"),
    ("what processor is in this laptop", "hardware_info"),
    ("stop spotify from starting with windows", "set_startup_program"),
    ("what is my ip address on the local network", "wifi_info"),
    ("look up the dns for example dot com", "dns_lookup"),
    ("is example dot com down", "website_status"),
    ("search my documents for the word invoice", "search_file_contents"),
    ("change the desktop background", "set_wallpaper"),
    ("kill the chrome process", "process_control"),
    ("minimise this window", "window_control"),
    ("maximise the editor", "window_control"),
    ("switch to the second desktop", "virtual_desktop"),
    ("press ctrl s", "press_hotkey"),
    ("what is on my clipboard", "read_clipboard"),
    ("how are tesla shares doing", "get_stock_quote"),
    ("google the capital of norway", "web_search"),
    ("open task manager", "launch_application"),
    ("what is my dentists name", "recall_memories"),
]


class HeldOutRankingTests(unittest.TestCase):
    def test_fresh_held_out_top1(self):
        misses = []
        for query, want in HELD_OUT:
            ranked = rank_tools_keyword(_registry, query, limit=8)
            if not ranked or ranked[0] != want:
                misses.append((query, want, ranked[:3]))
        self.assertEqual(misses, [])

    def test_exact_synonym_phrase_order(self):
        scores = keyword_scores(_registry, "what time is it")
        self.assertEqual(
            rank_tools_keyword(_registry, "what time is it")[0],
            "get_current_time_date")
        self.assertGreater(scores["get_current_time_date"], 30)

    def test_dead_synonym_keys_expand(self):
        for word in ("timer", "folder", "weather", "meeting",
                     "news", "stored", "hogging"):
            expanded = _expand(query_stems(word))
            self.assertGreater(len(expanded), 1, word)

    def test_unsupported_hibernate_and_bluetooth_pair(self):
        self.assertIsNotNone(_unsupported_task_message(
            "hibernate the computer"))
        self.assertIsNone(_unsupported_task_message(
            "enable hibernate"))
        self.assertIsNotNone(_unsupported_task_message(
            "pair my headphones"))
        self.assertIsNone(_unsupported_task_message(
            "list bluetooth devices"))

    def test_negated_synonym_tool_scores_negative(self):
        scores = keyword_scores(
            _registry, "email priya do not whatsapp her")
        self.assertLess(scores.get("social_send", 0), 0)
        self.assertEqual(
            rank_tools_keyword(
                _registry, "email priya do not whatsapp her")[0],
            "send_email")


class EmbeddingShapeTests(unittest.TestCase):
    def tearDown(self):
        set_embedder(None)

    def test_cosine_shapes(self):
        self.assertEqual(_cosine([float("nan")], [1.0]), 0.0)
        self.assertEqual(_cosine([1.0, 2.0], [1.0]), 0.0)
        self.assertEqual(_cosine("ab", [1.0, 2.0]), 0.0)
        self.assertEqual(_cosine([], []), 0.0)
        self.assertAlmostEqual(_cosine([1.0], [1.0]), 1.0)

    def test_malformed_embedder_degrades(self):
        class Short:
            def embed(self, texts):
                return [[1.0]]

        class Nan:
            def embed(self, texts):
                return [[float("nan")] for _ in texts]

        for fake in (Short(), Nan()):
            self.assertEqual(
                semantic_scores(_registry, "weather", embedder=fake),
                {})

    def test_cosine_never_resurrects_negative_keyword(self):
        class All:
            def embed(self, texts):
                return [[1.0, 0.0] for _ in texts]

        set_embedder(All())
        scores = ranking_scores(
            _registry, "email priya do not whatsapp her")
        self.assertLess(scores.get("social_send", 0), 0)


class DeclarationShapeTests(unittest.TestCase):
    def test_names_string_and_duplicates(self):
        decls = gemini_decl_for_names(_registry, "get_weather")
        self.assertEqual([d["name"] for d in decls], ["get_weather"])
        decls = gemini_decl_for_names(
            _registry, ["get_weather", "get_weather", 123, None])
        self.assertEqual([d["name"] for d in decls], ["get_weather"])
        self.assertEqual(gemini_decl_for_names(_registry, 123), [])

    def test_description_cap_shapes(self):
        for cap in (True, -1, 2.5, "150"):
            decls = gemini_decl_for_names(
                _registry, ["get_weather"], description_cap=cap)
            self.assertEqual(len(decls), 1, cap)


class ResidentHonestyTests(unittest.TestCase):
    def test_activity_counts_success_only(self):
        text = "\n".join([
            "2026-01-01T00:00:00 | merge_pdfs | success",
            "2026-01-01T00:01:00 | merge_pdfs | cancelled",
            "2026-01-01T00:02:00 | merge_pdfs | error: boom",
            "2026-01-01T00:03:00 | merge_pdfs | refused: gate",
        ])
        self.assertEqual(parse_activity_counts(text),
                         {"merge_pdfs": 1})

    def test_activity_max_bytes_shapes(self):
        for bad in (True, -1, 0, 2.5, "10", float("inf")):
            self.assertEqual(
                activity_usage_counts("/nonexistent/activity.log",
                                      max_bytes=bad), {})

    def test_known_names_shapes(self):
        names = compute_resident_tool_names(
            {"merge_pdfs": 500}, known_names="merge_pdfs")
        self.assertIn("merge_pdfs", names)
        names = compute_resident_tool_names(
            {"merge_pdfs": 500}, known_names=123)
        self.assertNotIn("merge_pdfs", names)

    def test_reserved_bytes_drops_promotions(self):
        counts = {d["name"]: 10000 - i for i, d in enumerate(
            _registry.get_declarations())}
        plain = resident_declarations(_registry, counts)
        reserved = resident_declarations(
            _registry, counts, reserved_bytes=200_000)
        self.assertLess(len(reserved), len(plain))

    def test_profile_toolbox_flag_truthiness(self):
        for flag in ("false", 0, None, 1):
            decls = profile_declarations(
                _registry, "assistant", include_toolbox=flag)
            self.assertNotIn("use_toolbox",
                             [d["name"] for d in decls], flag)
        decls = profile_declarations(
            _registry, "assistant", include_toolbox=True)
        self.assertIn("use_toolbox", [d["name"] for d in decls])

    def test_budget_shape_guard(self):
        class Fake:
            _GEMINI_DECL_BUDGET = "banana"

            def gemini_payload_size(self, decls):
                return 10

        self.assertEqual(
            assert_budget_headroom(Fake(), [], "Test"), 10)


class RouterHonestyTests(unittest.TestCase):
    def test_duplicate_group_membership_first_wins(self):
        class Fake:
            def get_declarations(self):
                return [{"name": n, "description": n}
                        for n in ("alpha", "beta", "use_toolbox")]

        saved_source = dr._catalogue_source
        saved_cache = dr._GROUPS_CACHE
        dr._catalogue_source = lambda: {
            "One": ("alpha", "beta"), "Two": ("alpha",)}
        dr._GROUPS_CACHE = None
        try:
            membership = dr.domain_router_membership(
                Fake(), core_names=())
        finally:
            dr._catalogue_source = saved_source
            dr._GROUPS_CACHE = saved_cache
        flat = [n for group in membership.values() for n in group]
        self.assertEqual(sorted(flat), ["alpha", "beta"])

    def test_dispatch_core_tool_named_direct(self):
        membership = dr.domain_router_membership(_registry)
        router = next(iter(membership))
        out = dr.dispatch_route(
            _registry, router, "get_weather", {})
        self.assertIn("resident core tool", out["message"])
        self.assertNotIn("Unknown tool", out["message"])

    def test_dispatch_shapes(self):
        for router, tool in ((123, "x"), ("route_x", 123),
                             (None, None), ("", "")):
            out = dr.dispatch_route(_registry, router, tool, {})
            self.assertEqual(out["status"], "failure")

    def test_router_cache_sees_description_edit(self):
        entry = _registry._tools["merge_pdfs"]
        saved = entry["description"]
        try:
            entry["description"] = "GA-MUTATED-PURPOSE. More text."
            routers = dr.build_domain_routers(_registry)
            text = " ".join(d["description"] for d in routers)
            self.assertIn("GA-MUTATED-PURPOSE", text)
        finally:
            entry["description"] = saved

    def test_keyword_cache_sees_description_edit(self):
        entry = _registry._tools["merge_pdfs"]
        saved = entry["description"]
        try:
            entry["description"] = saved + " zqxwvunique"
            scores = keyword_scores(_registry, "zqxwvunique")
            self.assertIn("merge_pdfs", scores)
        finally:
            entry["description"] = saved


class FindShapeTests(unittest.TestCase):
    def test_find_non_string_and_echo_bounds(self):
        for query in (123, None, ["weather"], ""):
            out = _find(_registry, query)
            self.assertIn("No tool matches ''", out)
        out = _find(_registry, "weather\n- forged line " + "x" * 500)
        self.assertNotIn("\n- forged", out)
        self.assertLess(len(out.splitlines()[0]), 260)

    def test_use_toolbox_shapes(self):
        out = use_toolbox(action=123)
        self.assertEqual(out["kind"], "validation")
        out = use_toolbox(action="call", tool=123)
        self.assertEqual(out["kind"], "validation")
        out = use_toolbox(action="describe", tool=None)
        self.assertEqual(out["kind"], "validation")


if __name__ == "__main__":
    unittest.main()
