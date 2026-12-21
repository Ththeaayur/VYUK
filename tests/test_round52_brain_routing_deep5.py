import unittest

try:
    from core.funnel.tools_registry import tools as _registry
    from core.funnel.toolbox_declarations import (
        _mcp_scores, _unsupported_task_message)
    from core.funnel.toolbox_embeddings import (
        ranking_scores, set_embedder)
    from core.funnel.toolbox_findcall import _call, _describe, _find
    from core.funnel.toolbox_tokens import (
        keyword_scores, rank_tools_keyword)
except Exception as exc:
    raise unittest.SkipTest(f"core modules unavailable: {exc}")


class RefusalFormTests(unittest.TestCase):
    def test_without_and_no_refuse_the_named_channel(self):
        for query in ("email mom without whatsapp",
                      "email mom, no whatsapp",
                      "email mom, skip whatsapp",
                      "email mom, avoid whatsapp",
                      "send email without whatsapp"):
            ranked = rank_tools_keyword(_registry, query, limit=5)
            self.assertEqual(ranked[0], "send_email", query)
            self.assertNotIn("social_send", ranked, query)
        for query in ("whatsapp mom without email",
                      "whatsapp mom, no email",
                      "without email, whatsapp mom",
                      "whatsapp mom without sending email"):
            ranked = rank_tools_keyword(_registry, query, limit=5)
            self.assertEqual(ranked[0], "social_send", query)
            self.assertNotIn("send_email", ranked, query)

    def test_refusal_phrases(self):
        for query in ("skip the screenshot, lock the screen",
                      "avoid screenshots, lock the screen",
                      "anything but a screenshot, lock the screen",
                      "rather than a screenshot, lock the screen",
                      "forget the screenshot, lock the screen",
                      "lock the screen, no screenshot"):
            ranked = rank_tools_keyword(_registry, query, limit=5)
            self.assertEqual(ranked[0], "lock_screen", query)
            self.assertNotIn("take_screenshot", ranked, query)

    def test_refusal_verbs_keep_their_own_tools(self):
        self.assertEqual(
            rank_tools_keyword(_registry, "skip track")[0],
            "media_control")
        self.assertIn(
            "forget_wifi",
            rank_tools_keyword(
                _registry, "forget my wifi password", limit=3))


class FillerNegationTests(unittest.TestCase):
    def test_intensifiers_do_not_consume_the_span(self):
        for query in ("never ever send email, lock the screen",
                      "don't ever ever email mom, lock the screen",
                      "never in your life email mom, lock the screen",
                      "do not at any point email mom, lock the screen"):
            ranked = rank_tools_keyword(_registry, query, limit=5)
            self.assertEqual(ranked[0], "lock_screen", query)
            self.assertNotIn("send_email", ranked, query)
        ranked = rank_tools_keyword(
            _registry,
            "do not under any circumstances lock the screen, "
            "take a screenshot", limit=5)
        self.assertEqual(ranked[0], "take_screenshot")
        self.assertNotIn("lock_screen", ranked)

    def test_idioms_and_sentence_boundaries(self):
        for query in ("never, email mom", "no, email mom",
                      "no doubt email mom",
                      "without a doubt email mom",
                      "don't email. whatsapp mom"):
            ranked = rank_tools_keyword(_registry, query, limit=5)
            want = "social_send" if "whatsapp" in query \
                else "send_email"
            self.assertEqual(ranked[0], want, query)


class TrailingRefusalTests(unittest.TestCase):
    def test_trailing_no_refuses_previous_clause(self):
        for query, want, banned in (
                ("email? no. whatsapp mom",
                 "social_send", "send_email"),
                ("whatsapp mom? no, email her",
                 "send_email", "social_send"),
                ("hibernate? no, lock screen",
                 "lock_screen", "hibernate_setting")):
            ranked = rank_tools_keyword(_registry, query, limit=5)
            self.assertEqual(ranked[0], want, query)
            self.assertNotIn(banned, ranked, query)
        self.assertEqual(
            rank_tools_keyword(_registry, "send_email? no"), [])
        self.assertEqual(
            rank_tools_keyword(_registry, "no send_email"), [])

    def test_find_never_inlines_a_refused_tool(self):
        result = _find(_registry, "send_email? no")
        self.assertIn("No tool matches", result)
        self.assertNotIn("confident match", result)
        self.assertIsNone(_unsupported_task_message(
            "hibernate? no, lock screen"))
        self.assertIsNone(_unsupported_task_message(
            "without hibernating, lock screen"))
        self.assertIsNotNone(_unsupported_task_message(
            "hibernate the computer"))


class SplitWordAndChannelTests(unittest.TestCase):
    def test_split_channel_names(self):
        for query in ("whats app mom", "whats-app mom",
                      "message mom on whats app"):
            self.assertEqual(
                rank_tools_keyword(_registry, query)[0],
                "social_send", query)
        for query in ("e-mail mom", "send e-mail to mom"):
            self.assertEqual(
                rank_tools_keyword(_registry, query)[0],
                "send_email", query)

    def test_text_dm_mail_are_channel_verbs(self):
        for query in ("text mom", "dm mom", "send a text to mom",
                      "send mom a text", "text message mom"):
            self.assertEqual(
                rank_tools_keyword(_registry, query)[0],
                "social_send", query)
        self.assertEqual(
            rank_tools_keyword(_registry, "mail mom")[0],
            "send_email")

    def test_plain_phrases(self):
        cases = [
            ("stop the music", "media_control"),
            ("exit chrome", "close_application"),
            ("new folder", "file_control"),
            ("write a note", "notes"),
            ("show downloads", "recent_files"),
            ("darker screen", "set_brightness"),
            ("usd to inr", "unit_convert"),
        ]
        misses = []
        for query, want in cases:
            ranked = rank_tools_keyword(_registry, query, limit=5)
            if not ranked or ranked[0] != want:
                misses.append((query, want, ranked[:3]))
        self.assertEqual(misses, [])


class CompoundChannelTests(unittest.TestCase):
    def test_both_channels_wanted_both_rank(self):
        for query in ("email mom and whatsapp dad",
                      "whatsapp dad and email mom",
                      "send email to mom and whatsapp dad",
                      "not only email mom but whatsapp dad"):
            ranked = rank_tools_keyword(_registry, query, limit=8)
            self.assertIn("send_email", ranked, query)
            self.assertIn("social_send", ranked, query)

    def test_topic_mention_still_forbids(self):
        ranked = rank_tools_keyword(
            _registry, "whatsapp mom about the email", limit=8)
        self.assertEqual(ranked[0], "social_send")
        self.assertNotIn("send_email", ranked)
        ranked = rank_tools_keyword(
            _registry,
            "email is too slow send a whatsapp message to mom",
            limit=8)
        self.assertEqual(ranked[0], "social_send")
        self.assertNotIn("send_email", ranked)


class CanonicalNameTests(unittest.TestCase):
    def test_describe_and_call_canonicalise_native_names(self):
        for name in ("Send_Email", "SEND_EMAIL", "send-email",
                     "send email", " send_email "):
            result = _describe(_registry, name)
            self.assertIn(
                "Full declaration for send_email:", result, name)
        result = _call(_registry, "SEND EMAIL", {})
        self.assertNotEqual(result.get("kind"), "unknown_tool")
        result = _call(_registry, "Use_Toolbox", {})
        self.assertEqual(result.get("kind"), "refused")

    def test_unknown_name_echo_bounded(self):
        result = _call(_registry, "evil\u202e" + "x" * 5000, {})
        self.assertEqual(result.get("kind"), "unknown_tool")
        self.assertNotIn("\u202e", result["message"])
        self.assertLess(len(result["message"]), 300)


class JunkRegistryTests(unittest.TestCase):
    def test_junk_declarations_never_crash_ranking(self):
        class Junk:
            def get_declarations(self):
                return [None, "junk", {"name": 1},
                        {"description": "email"},
                        {"name": "alpha_tool",
                         "description": "email things"},
                        {"name": "beta_tool", "description": 123}]

        self.assertEqual(
            rank_tools_keyword(Junk(), "email"), ["alpha_tool"])
        self.assertEqual(keyword_scores(None, "email"), {})
        self.assertEqual(rank_tools_keyword(None, "email"), [])

        class Raising:
            def get_declarations(self):
                raise RuntimeError("down")

        self.assertEqual(keyword_scores(Raising(), "email"), {})
        self.assertEqual(rank_tools_keyword(Raising(), "email"), [])


class McpAndSemanticTests(unittest.TestCase):
    def tearDown(self):
        set_embedder(None)

    def test_mcp_scores_respect_refused_channel(self):
        class Bus:
            def list_tools(self):
                return [
                    {"composed": "mcp__s__whatsapp_mom",
                     "tool": "whatsapp_mom",
                     "description": "whatsapp mom"},
                    {"composed": "mcp__s__email_mom",
                     "tool": "email_mom",
                     "description": "email mom"},
                    {"composed": "mcp__s__send_message",
                     "tool": "send_message",
                     "description": "send email to a person"}]

        scores = _mcp_scores("without whatsapp, email mom", Bus())
        self.assertLess(scores.get("mcp__s__whatsapp_mom", 0), 0)
        self.assertGreater(scores.get("mcp__s__email_mom", 0), 0)
        scores = _mcp_scores("not email, whatsapp mom", Bus())
        self.assertLess(scores.get("mcp__s__email_mom", 0), 0)
        self.assertGreater(scores.get("mcp__s__whatsapp_mom", 0), 0)

    def test_cosine_never_resurrects_refused_description(self):
        class Registry:
            def get_declarations(self):
                return [
                    {"name": "alpha_tool",
                     "description": "email things"},
                    {"name": "beta_tool",
                     "description": "whatsapp things"}]

        class All:
            def embed(self, texts):
                return [[1.0, 0.0] for _ in texts]

        set_embedder(All())
        scores = ranking_scores(
            Registry(), "never email, whatsapp mom")
        self.assertNotIn("alpha_tool", scores)
        self.assertGreater(scores.get("beta_tool", 0), 0)


if __name__ == "__main__":
    unittest.main()
