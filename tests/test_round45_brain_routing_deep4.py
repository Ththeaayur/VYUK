import math
import unittest

try:
    from core.funnel.tools_registry import tools as _registry
    from core.funnel.tool_profiles import (
        _payload_size, assert_budget_headroom, profile_declarations)
    from core.funnel.toolbox_declarations import (
        _mcp_declaration, _mcp_scores, find_is_confident,
        find_may_inline, gemini_decl_for_names)
    from core.funnel.toolbox_findcall import _describe, _echo_query, _find
    from core.funnel.toolbox_tokens import (
        _negative_forbidden, keyword_scores, rank_tools_keyword)
except Exception as exc:
    raise unittest.SkipTest(f"core modules unavailable: {exc}")


class NegationClauseTests(unittest.TestCase):
    def test_comma_clause_not_negated(self):
        for query in ("never email, whatsapp mom",
                      "don't email, whatsapp mom",
                      "not email, whatsapp mom",
                      "instead of email, whatsapp mom",
                      "never email; whatsapp mom"):
            ranked = rank_tools_keyword(_registry, query, limit=5)
            self.assertTrue(ranked, query)
            self.assertEqual(ranked[0], "social_send", query)
            self.assertNotIn("send_email", ranked, query)

    def test_negated_phrase_still_refused(self):
        ranked = rank_tools_keyword(
            _registry, "do not send email, whatsapp mom", limit=5)
        self.assertEqual(ranked[0], "social_send")
        self.assertNotIn("send_email", ranked)

    def test_booking_act_not_booking_read(self):
        for query in ("book a hotel in delhi", "book a flight",
                      "order food online", "reserve a table"):
            ranked = rank_tools_keyword(_registry, query, limit=8)
            for banned in ("booking_trail", "my_itinerary",
                           "pet_feeding_log", "mastery_table"):
                self.assertNotIn(banned, ranked, query)
        self.assertIn("booking_trail", _negative_forbidden(
            "book a hotel")[0])

    def test_fresh_held_out(self):
        cases = [
            ("what is the battery percentage", "battery_info"),
            ("turn the volume down", "adjust_volume"),
            ("remind me at six to call dad", "set_reminder"),
            ("take a picture of the screen", "take_screenshot"),
            ("how fast is my internet", "speed_test"),
            ("lock the computer", "lock_screen"),
            ("what day is it today", "get_current_time_date"),
            ("find my resume file", "find_files"),
        ]
        misses = []
        for query, want in cases:
            ranked = rank_tools_keyword(_registry, query, limit=5)
            if not ranked or ranked[0] != want:
                misses.append((query, want, ranked[:3]))
        self.assertEqual(misses, [])


class ConfidenceShapeTests(unittest.TestCase):
    def test_non_finite_and_junk_scores(self):
        for scores in ({"a": float("nan")}, {"a": float("inf")},
                       {"a": "50"}, {"a": True},
                       None, [], "junk"):
            self.assertFalse(find_is_confident("x", scores), scores)
            self.assertFalse(find_may_inline("x", scores, "a"), scores)

    def test_real_scores_still_confident(self):
        self.assertTrue(find_is_confident("x", {"a": 50.0, "b": 1.0}))
        self.assertFalse(find_is_confident("x", {"a": 50.0, "b": 49.0}))


class McpShapeTests(unittest.TestCase):
    def test_declaration_shapes(self):
        for entry in (None, "junk", {}, {"composed": "mcp__s__t"},
                      {"server": "s"}, {"server": 1, "composed": "x"}):
            self.assertEqual(_mcp_declaration(entry), {}, entry)
        decl = _mcp_declaration({
            "server": "s", "composed": "mcp__s__t",
            "description": 123, "parameters": "junk"})
        self.assertEqual(decl["name"], "mcp__s__t")
        self.assertEqual(decl["parameters"], {})

    def test_scores_skip_junk_entries(self):
        class Bus:
            def list_tools(self):
                return [None, "junk", {"name": 1},
                        {"composed": "mcp__s__send_email",
                         "tool": "send_email",
                         "description": "send email"},
                        {"composed": "mcp__s__send_message",
                         "tool": "send_message",
                         "description": "send a whatsapp message"}]
        scores = _mcp_scores("send a whatsapp message to mom", Bus())
        self.assertLess(scores.get("mcp__s__send_email", 0), 0)
        self.assertGreater(scores.get("mcp__s__send_message", 0), 0)

    def test_scores_bus_failure_and_shapes(self):
        class BadBus:
            def list_tools(self):
                raise RuntimeError("down")
        self.assertEqual(_mcp_scores("hello", BadBus()), {})

        class JunkBus:
            def list_tools(self):
                return "junk"
        self.assertEqual(_mcp_scores("hello", JunkBus()), {})

    def test_mcp_refused_words_penalised(self):
        class Bus:
            def list_tools(self):
                return [{"composed": "mcp__s__email_mom",
                         "tool": "email_mom",
                         "description": "email mom"}]
        scores = _mcp_scores("whatsapp mom, not email", Bus())
        self.assertLess(scores.get("mcp__s__email_mom", 0), 0)


class EchoHonestyTests(unittest.TestCase):
    def test_echo_strips_bidi_and_controls(self):
        shown = _echo_query("send\u202e email\x00 to\nmom")
        self.assertNotIn("\u202e", shown)
        self.assertNotIn("\x00", shown)
        self.assertNotIn("\n", shown)

    def test_describe_unknown_bounded(self):
        result = _describe(_registry, "x" * 5000)
        self.assertLess(len(result["message"]), 300)
        result = _describe(_registry, "evil\u202egnp")
        self.assertNotIn("\u202e", result["message"])

    def test_find_echo_clean(self):
        result = _find(_registry, "send\u202e email to mom")
        self.assertNotIn("\u202e", result)


class PayloadHonestyTests(unittest.TestCase):
    def test_payload_size_junk_measures_real(self):
        class Junk:
            def gemini_payload_size(self, decls):
                return "junk"

        class Negative:
            def gemini_payload_size(self, decls):
                return -5

        class Raising:
            def gemini_payload_size(self, decls):
                raise RuntimeError("boom")
        decls = [{"name": "x", "description": "y" * 100}]
        for fake in (Junk(), Negative(), Raising()):
            self.assertGreater(_payload_size(fake, decls), 100)

    def test_budget_label_flattened(self):
        class Fake:
            _GEMINI_DECL_BUDGET = 240000

            def gemini_payload_size(self, decls):
                return 239999
        with self.assertRaises(ValueError) as caught:
            assert_budget_headroom(Fake(), [], "A\nB" + "x" * 500)
        self.assertNotIn("\n", str(caught.exception))
        self.assertLess(len(str(caught.exception)), 400)

    def test_set_names_deterministic_order(self):
        decls = gemini_decl_for_names(
            _registry,
            {"get_weather", "battery_info", "lock_screen"})
        self.assertEqual([d["name"] for d in decls],
                         ["battery_info", "get_weather", "lock_screen"])

    def test_profile_payloads_exact(self):
        for profile, want in (("desktop", 209453),
                              ("assistant", 139091),
                              ("full", 159045)):
            decls = profile_declarations(_registry, profile)
            self.assertEqual(_payload_size(_registry, decls), want)

    def test_scores_finite(self):
        for query in ("open", "send a message", "never email, whatsapp"):
            for value in keyword_scores(_registry, query).values():
                self.assertTrue(math.isfinite(value))


if __name__ == "__main__":
    unittest.main()
