import io
import json
import unittest
import urllib.request
from unittest import mock

from core import article_extract as ae
from core import home_feeds
from core import skills_web_research as wr
from core.brain import proof_chains as pc
from core.summary import polish_post_check


PAYWALL_PAGE = """<html><head><title>Big Story - Daily</title>
<meta property="article:published_time" content="2019-03-04T10:00:00Z">
<meta name="author" content="Jane Reporter"></head><body>
<main><article>
<p>The city council voted on Tuesday to approve the new transit plan after a long and heated debate that lasted well past midnight in the chamber.</p>
<p>Residents who spoke at the meeting said the plan would cut commute times across the eastern districts and bring new bus routes to three neighbourhoods.</p>
<p>Subscribe to continue reading. This article is for subscribers only. Sign in to read the rest of this story and support local journalism today.</p>
</article></main></body></html>"""

PLAIN_PAGE = """<html><head><title>Plain Story</title></head><body>
<main><article>
<p>The city council voted on Tuesday to approve the new transit plan after a long and heated debate that lasted well past midnight in the chamber.</p>
<p>Residents who spoke at the meeting said the plan would cut commute times across the eastern districts and bring new bus routes to three neighbourhoods.</p>
</article></main></body></html>"""


class ArticleHonestyTests(unittest.TestCase):
    def test_paywall_date_author_disclosed(self):
        answer = ae.extract_article(html=PAYWALL_PAGE)
        self.assertIn("paywalled or login-walled", answer)
        self.assertIn("free teaser", answer)
        self.assertIn("2019-03-04", answer)
        self.assertIn("dated, not current", answer)
        self.assertIn("Jane Reporter", answer)

    def test_no_date_named_unknown(self):
        answer = ae.extract_article(html=PLAIN_PAGE)
        self.assertIn("no publication date", answer)
        self.assertNotIn("paywalled", answer)

    def test_metadata_fields_on_result(self):
        result = ae.extract_article_html(PAYWALL_PAGE)
        self.assertTrue(result["ok"])
        self.assertTrue(result["paywall"])
        self.assertEqual(result["author"], "Jane Reporter")
        self.assertTrue(result["published"].startswith("2019-03-04"))
        self.assertFalse(result["truncated"])

    def test_truncation_disclosed(self):
        big = ("<html><head><title>T</title></head><body><main>"
               "<article>" + "".join(
                   f"<p>Paragraph {i} " + "word " * 60
                   + f"unique{i}.</p>" for i in range(900))
               + "</article></main></body></html>")
        result = ae.extract_article_html(big)
        self.assertTrue(result["ok"])
        self.assertTrue(result["truncated"])
        answer = ae.extract_article(html=big)
        self.assertIn("cut at the", answer)
        self.assertIn("end is missing", answer)

    def test_paywall_refusal_names_wall(self):
        page = ("<html><head><title>Locked</title></head><body>"
                "<main><p>Subscribe to continue reading this "
                "story.</p></main></body></html>")
        answer = ae.extract_article(html=page)
        self.assertIn("paywalled or login-walled", answer)


class FeedHonestyTests(unittest.TestCase):
    def _digest(self, feed, count=5):
        with mock.patch.object(
                wr, "_fetch", return_value=(feed, None, "")):
            return wr.rss_digest("https://x.example/feed",
                                 count=count)

    def test_oldest_first_feed_sorted_and_stale_named(self):
        feed = b"""<?xml version="1.0"?><rss version="2.0">
<channel><title>Old Blog</title>
<item><title>Oldest post</title><link>https://x/1</link>
<pubDate>Mon, 01 Jan 2018 10:00:00 GMT</pubDate></item>
<item><title>Newer post</title><link>https://x/2</link>
<pubDate>Wed, 01 Jan 2020 10:00:00 GMT</pubDate></item>
</channel></rss>"""
        out = self._digest(feed, count=2)
        self.assertLess(out.index("Newer post"),
                        out.index("Oldest post"))
        self.assertIn("did not list its items newest first", out)
        self.assertIn("Stale feed", out)
        self.assertIn("not current headlines", out)

    def test_future_feed_dates_named_untrusted(self):
        feed = b"""<?xml version="1.0"?><rss version="2.0">
<channel><title>Future Blog</title>
<item><title>Tomorrow post</title><link>https://x/9</link>
<pubDate>Fri, 01 Jan 2099 10:00:00 GMT</pubDate></item>
</channel></rss>"""
        out = self._digest(feed)
        self.assertIn("in the future", out)

    def test_undated_feed_freshness_unknown(self):
        feed = b"""<?xml version="1.0"?><rss version="2.0">
<channel><title>Undated</title>
<item><title>Some post</title><link>https://x/1</link></item>
</channel></rss>"""
        out = self._digest(feed)
        self.assertIn("no readable dates", out)

    def test_duplicate_items_shown_once(self):
        item = (b"<item><title>Same</title>"
                b"<link>https://x/1</link>"
                b"<pubDate>Wed, 01 Jan 2020 10:00:00 GMT</pubDate>"
                b"</item>")
        feed = (b'<?xml version="1.0"?><rss version="2.0">'
                b"<channel><title>Dup</title>" + item + item
                + b"</channel></rss>")
        out = self._digest(feed)
        self.assertEqual(out.count("https://x/1"), 1)
        self.assertIn("duplicate item(s)", out)


class WaybackHonestyTests(unittest.TestCase):
    def _lookup(self, closest):
        body = json.dumps(
            {"archived_snapshots": {"closest": closest}}).encode()
        with mock.patch.object(
                wr, "_fetch", return_value=(body, None, "")):
            return wr.wayback_lookup("https://x.example/")

    def test_string_false_is_not_available(self):
        out = self._lookup({
            "available": "false",
            "url": "https://web.archive.org/web/2020/https://x/",
            "timestamp": "20200101000000", "status": "200"})
        self.assertIn("no snapshots", out)

    def test_error_capture_status_disclosed(self):
        out = self._lookup({
            "available": True,
            "url": "https://web.archive.org/web/2020/https://x/",
            "timestamp": "20200101000000", "status": "404"})
        self.assertIn("HTTP 404", out)
        self.assertIn("error page", out)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _search(payload, args):
    from core import confirm_gate
    from core.funnel.tools_registry import tools
    confirm_gate.register_handler(lambda *a: True)
    try:
        with mock.patch.object(
                urllib.request, "urlopen",
                return_value=_Resp(json.dumps(payload).encode())):
            out = tools.execute("web_search", args)
    finally:
        confirm_gate.clear_handler()
    return out.get("result") or out.get("message", "")


class WebSearchHonestyTests(unittest.TestCase):
    def test_answer_attributed_deduped_capped_conflict_noted(self):
        payload = {
            "Answer": "The bridge is 900 metres long.",
            "AnswerType": "calc",
            "AbstractText": "The bridge is 400 metres long.",
            "AbstractSource": "Wikipedia",
            "AbstractURL": "https://en.wikipedia.org/wiki/Bridge",
            "Heading": "Bridge",
            "RelatedTopics": [
                {"Text": "Bridge - The bridge is 400 metres long.",
                 "FirstURL": "https://en.wikipedia.org/wiki/Bridge"},
                {"Text": "Bridge facts - It spans 1,200 metres.",
                 "FirstURL": "https://facts.example/bridge"},
                {"Text": "Other - unrelated topic text here.",
                 "FirstURL": "https://other.example/x"},
            ],
        }
        out = _search(payload, {"query": "bridge length",
                                "max_results": 2})
        self.assertIn("Instant answer (calc) from DuckDuckGo", out)
        self.assertIn("no source page or date given", out)
        self.assertEqual(
            out.count("https://en.wikipedia.org/wiki/Bridge"), 1)
        self.assertIn("duplicate result(s)", out)
        self.assertIn("Showing 2 of 3 sourced results", out)
        self.assertIn("where sources disagree", out)
        self.assertIn("no publication dates", out)

    def test_abstract_source_named(self):
        payload = {
            "AbstractText": "The bridge is 400 metres long.",
            "AbstractSource": "Wikipedia",
            "AbstractURL": "https://en.wikipedia.org/wiki/Bridge",
            "Heading": "Bridge",
            "RelatedTopics": [],
        }
        out = _search(payload, {"query": "bridge length"})
        self.assertIn("From Wikipedia:", out)

    def test_news_stale_and_duplicate_named(self):
        item = ("<item><title>Old headline - Wire</title>"
                "<link>https://news.example/1</link>"
                "<pubDate>Mon, 01 Jan 2018 10:00:00 GMT</pubDate>"
                "<source>Wire</source></item>")
        feed = ("<rss><channel>" + item + item
                + "</channel></rss>").encode()
        out = _search_raw(feed)
        self.assertIn("not today's news", out)
        self.assertIn("duplicate headline(s)", out)
        self.assertEqual(out.count("https://news.example/1"), 1)


def _search_raw(feed):
    from core import confirm_gate
    from core.funnel.tools_registry import tools
    confirm_gate.register_handler(lambda *a: True)
    try:
        with mock.patch.object(
                urllib.request, "urlopen",
                return_value=_Resp(feed)):
            out = tools.execute(
                "web_search",
                {"query": "bridge", "mode": "news"})
    finally:
        confirm_gate.clear_handler()
    return out.get("result") or out.get("message", "")


class SummaryFaithfulnessTests(unittest.TestCase):
    SEGMENTS = [
        {"start": 0, "end": 5,
         "text": "Revenue rose 5 percent to 40 million in "
                 "March, said Priya Sharma."},
        {"start": 5, "end": 9,
         "text": "The board approved the revenue plan for March."},
    ]

    def test_number_flip_dropped(self):
        checked = polish_post_check(
            "Revenue fell 50 percent to 900 million in March, "
            "said Priya Sharma.", self.SEGMENTS)
        self.assertEqual(checked["kept"], [])
        self.assertIn("not in the transcript",
                      checked["dropped"][0]["reason"])

    def test_name_swap_dropped(self):
        checked = polish_post_check(
            "Revenue rose 5 percent, said Rahul Verma.",
            self.SEGMENTS)
        self.assertEqual(checked["kept"], [])
        self.assertIn("Rahul", checked["dropped"][0]["reason"])

    def test_faithful_rewrite_kept(self):
        checked = polish_post_check(
            "Revenue rose 5 percent to 40 million in March.",
            self.SEGMENTS)
        self.assertEqual(len(checked["kept"]), 1)
        self.assertEqual(checked["dropped"], [])

    def test_comma_number_matches_plain(self):
        segments = [{"start": 0, "end": 5,
                     "text": "The hall seats 1,200 people for "
                             "the concert tonight."}]
        checked = polish_post_check(
            "The hall seats 1200 people.", segments)
        self.assertEqual(len(checked["kept"]), 1)


class LedgerHonestyTests(unittest.TestCase):
    def test_empty_locator_refused(self):
        ledger = pc.new_research_ledger("t", "job")
        with self.assertRaises(ValueError):
            pc.add_source(ledger, "web", "", "some text here")

    def test_duplicate_locator_one_source(self):
        ledger = pc.new_research_ledger("t", "job")
        first = pc.add_source(ledger, "web",
                              "https://a.example/story",
                              "The bridge cost 40 million.")
        second = pc.add_source(ledger, "web",
                               "https://a.example/story/",
                               "The bridge cost 40 million.")
        self.assertEqual(first, second)
        self.assertEqual(len(ledger["sources"]), 1)

    def test_claim_number_must_be_in_cited_source(self):
        ledger = pc.new_research_ledger("t", "job")
        sid = pc.add_source(
            ledger, "web", "https://a.example/story",
            "The bridge cost 40 million and opened in 2020.")
        pc.add_claim(
            ledger,
            "The bridge cost 900 million and opened in 1999.",
            [sid])
        problems = pc.validate_ledger(ledger)
        self.assertTrue(any("900" in p for p in problems),
                        problems)

    def test_conflicting_claims_named(self):
        ledger = pc.new_research_ledger("t", "job")
        s1 = pc.add_source(ledger, "web", "https://a.example/1",
                           "The bridge length is 400 metres long.")
        s2 = pc.add_source(ledger, "web", "https://b.example/2",
                           "The bridge length is 900 metres long.")
        pc.add_claim(ledger, "The bridge length is 400 metres.",
                     [s1])
        pc.add_claim(ledger, "The bridge length is 900 metres.",
                     [s2])
        problems = pc.validate_ledger(ledger)
        self.assertTrue(
            any("conflicting claims" in p for p in problems),
            problems)

    def test_faithful_ledger_validates(self):
        ledger = pc.new_research_ledger("t", "job")
        sid = pc.add_source(
            ledger, "web", "https://a.example/story",
            "The bridge cost 40 million and opened in 2020.")
        pc.add_claim(
            ledger,
            "The bridge cost 40 million and opened in 2020.",
            [sid])
        self.assertEqual(pc.validate_ledger(ledger), [])


class NewsHeadlineHonestyTests(unittest.TestCase):
    def test_parse_sorts_dedupes_no_invented_source(self):
        rss = ("<rss><channel>"
               "<item><title>Old headline</title>"
               "<pubDate>Mon, 01 Jan 2018 10:00:00 GMT</pubDate>"
               "</item>"
               "<item><title>New headline</title>"
               "<source>Wire</source>"
               "<pubDate>Wed, 01 Jan 2020 10:00:00 GMT</pubDate>"
               "</item>"
               "<item><title>New headline</title>"
               "<source>Wire</source>"
               "<pubDate>Wed, 01 Jan 2020 10:00:00 GMT</pubDate>"
               "</item>"
               "</channel></rss>")
        heads = home_feeds.parse_news_rss(rss, limit=5)
        self.assertEqual([h["title"] for h in heads],
                         ["New headline", "Old headline"])
        self.assertEqual(heads[1]["source"], "")
        self.assertIn("2018", heads[1]["date"])


if __name__ == "__main__":
    unittest.main()
