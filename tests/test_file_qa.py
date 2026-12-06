"""Ask about my files — Phase 2 (Build plan §3).

Headless tests for ``core/file_qa.py``. Every test injects fake
providers, so nothing here touches the disk index, the knowledge
store, pypdf, or the network. The default (real) providers are
covered only by the Windows verification checklist in the build
plan — never by this suite.
"""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import file_qa  # noqa: E402

FAKE_ROOTS = ["/home/user/docs", "/home/user/notes"]
FAKE_RESULTS = [
    {"passage": "The invoice total is $42.00, due on Friday.",
     "source": "/home/user/docs/invoice.txt",
     "title": "invoice.txt", "doc_id": "disk:aaaa0001:0",
     "semantic_score": None},
    {"passage": "Meeting notes: Priya will send the budget by Monday.",
     "source": "/home/user/notes/meeting.md",
     "title": "meeting.md", "doc_id": "disk:bbbb0002:1",
     "semantic_score": None},
    {"passage": "The quarterly budget is $9,000 for travel.",
     "source": "/home/user/docs/budget.pdf",
     "title": "budget.pdf", "doc_id": "disk:cccc0003:0",
     "semantic_score": None},
]

FAKE_FILE_TEXT = (
    "Project Apollo\n"
    "The launch budget is $9,000.\n"
    "Priya owns the launch checklist.\n"
)

HELD_REASON = (
    "images are not indexed yet — OCR (Tesseract) is not "
    "available in this build, so scanned documents and photos "
    "are held, not faked as indexed")


def _fake_search(results=None, lanes=None, semantic_available=True,
                 reason=""):
    results = FAKE_RESULTS if results is None else results
    lanes = ["fts5"] if lanes is None else lanes

    def search(_query, limit=10):
        return {"results": [dict(r) for r in results], "lanes": lanes,
                "available": True,
                "semantic_available": semantic_available,
                "reason": reason}
    return search


def _fake_roots(roots=None):
    roots = FAKE_ROOTS if roots is None else roots

    def get_roots():
        return list(roots)
    return get_roots


def _fake_read(text=FAKE_FILE_TEXT, reason=""):
    def read_file(_path):
        if text is None:
            return None, reason
        return text, ""
    return read_file


def _fake_summarise(summary="The launch budget is $9,000."):
    def summarise(_text):
        return {"summary": summary, "sentences": [summary],
                "sentence_count": 1, "total_sentences": 3,
                "method": "extractive-textrank"}
    return summarise


def _answer(question, **providers):
    providers.setdefault("search", _fake_search())
    providers.setdefault("roots", _fake_roots())
    providers.setdefault("read_file", _fake_read())
    providers.setdefault("summarise", _fake_summarise())
    return file_qa.answer_file_question(question, **providers)


class TestMatchesFileQuestion(unittest.TestCase):
    def test_ask_variants_extract_question(self):
        self.assertEqual(
            file_qa.matches_file_question(
                "search my documents for invoice total"),
            "invoice total")
        self.assertEqual(
            file_qa.matches_file_question(
                "what do my files say about the budget"),
            "the budget")
        self.assertEqual(
            file_qa.matches_file_question(
                "ask my files: when is the meeting"),
            "when is the meeting")
        self.assertEqual(
            file_qa.matches_file_question(
                "in my files, what is the travel budget"),
            "what is the travel budget")
        self.assertEqual(
            file_qa.matches_file_question(
                "find in my documents invoice total"),
            "invoice total")

    def test_summarise_keeps_intent(self):
        self.assertEqual(
            file_qa.matches_file_question(
                "summarise my file /home/user/docs/budget.pdf"),
            "summarise: /home/user/docs/budget.pdf")
        self.assertEqual(
            file_qa.matches_file_question("summarise the budget"),
            "summarise: the budget")

    def test_named_file_variants(self):
        self.assertEqual(
            file_qa.matches_file_question(
                "what does /home/user/docs/invoice.txt say?"),
            "/home/user/docs/invoice.txt")
        self.assertEqual(
            file_qa.matches_file_question(
                "read /home/user/docs/invoice.txt"),
            "/home/user/docs/invoice.txt")

    def test_non_matches_fall_through(self):
        for text in (
            "",
            "open notepad",
            "what time is it?",
            "what's on my screen?",
            "search the web for invoice total",
            "what do you think about the budget",
            "email priya the budget",
        ):
            self.assertIsNone(file_qa.matches_file_question(text),
                              text)


class TestAnswerGroundedMode(unittest.TestCase):
    def test_matching_passage_quoted_with_file_and_location(self):
        answer = _answer("what is the invoice total")
        self.assertIn("The invoice total is $42.00", answer)
        self.assertIn("/home/user/docs/invoice.txt", answer)
        self.assertIn("passage 1", answer)
        # Non-matching passages are not quoted in grounded mode.
        self.assertNotIn("Priya will send the budget", answer)

    def test_chunk_location_from_doc_id(self):
        answer = _answer("when will priya send the budget")
        self.assertIn("Priya will send the budget by Monday", answer)
        self.assertIn("passage 2", answer)
        self.assertIn("/home/user/notes/meeting.md", answer)

    def test_pdf_passage_quoted(self):
        answer = _answer("what is the quarterly budget")
        self.assertIn("quarterly budget is $9,000", answer)
        self.assertIn("/home/user/docs/budget.pdf", answer)

    def test_semantic_only_match_still_shown(self):
        semantic = [dict(FAKE_RESULTS[0], semantic_score=0.91)]
        # No shared words with the question: a pure meaning hit.
        answer = _answer(
            "how much do I owe", search=_fake_search(
                results=semantic, lanes=["semantic"]))
        self.assertIn("The invoice total is $42.00", answer)

    def test_semantic_absent_is_named(self):
        answer = _answer(
            "what is the invoice total",
            search=_fake_search(semantic_available=False,
                                reason="embedding model absent"))
        self.assertIn("The invoice total is $42.00", answer)
        self.assertIn("Semantic search isn't available", answer)
        self.assertIn("keyword search", answer)


class TestAnswerNotFound(unittest.TestCase):
    def test_no_match_names_indexed_folders(self):
        answer = _answer("what is the wifi password")
        self.assertIn("I couldn't find that in your indexed files.",
                      answer)
        self.assertIn("/home/user/docs", answer)
        self.assertNotIn("invoice total is", answer)

    def test_stopwords_do_not_match_everything(self):
        answer = _answer("what is the")
        self.assertIn("I couldn't find that in your indexed files.",
                      answer)

    def test_empty_question_asks_what_to_look_for(self):
        answer = _answer("")
        self.assertIn("Tell me what to look for", answer)

    def test_search_backend_absent_is_honest(self):
        def broken_search(_query, limit=10):
            raise RuntimeError("knowledge store unreadable")
        answer = _answer("invoice total", search=broken_search)
        self.assertIn("couldn't search your files", answer)
        self.assertIn("knowledge store unreadable", answer)

    def test_search_unavailable_record_is_honest(self):
        def no_search(_query, limit=10):
            return {"results": [], "lanes": [], "available": False,
                    "reason": "FTS5 missing"}
        answer = _answer("invoice total", search=no_search)
        self.assertIn("File search isn't available", answer)
        self.assertIn("FTS5 missing", answer)


class TestAnswerUnindexed(unittest.TestCase):
    def test_nothing_indexed_names_how_to_index(self):
        answer = _answer("invoice total", roots=_fake_roots(roots=[]))
        self.assertIn("Nothing is indexed yet", answer)
        self.assertIn("remember this folder", answer)
        self.assertIn("Add folder", answer)

    def test_named_unindexed_folder_is_named(self):
        answer = _answer(
            'search my documents for "invoice" in /home/user/other')
        self.assertIn("isn't indexed", answer)
        self.assertIn("/home/user/other", answer)
        self.assertIn("remember this folder", answer)
        self.assertNotIn("invoice total is", answer)

    def test_quoted_unindexed_folder_still_named(self):
        # Wave 4e (W-27): the quoted-file fix must not turn a
        # quoted FOLDER into a file — no extension, still a
        # folder, still named.
        answer = _answer(
            'search my documents for "invoice" in "/home/user/other"',
            roots=_fake_roots(roots=[]))
        self.assertIn("isn't indexed", answer)
        self.assertIn("/home/user/other", answer)

    def test_indexed_folder_searches_normally(self):
        answer = _answer(
            'search my documents for invoice in "/home/user/docs"')
        self.assertIn("The invoice total is $42.00", answer)


class TestAnswerDirectFile(unittest.TestCase):
    def test_named_file_lines_grounded_with_line_numbers(self):
        answer = _answer(
            "what does /home/user/docs/notes.txt say about budget")
        self.assertIn("launch budget is $9,000", answer)
        self.assertIn("line 2", answer)
        self.assertIn("/home/user/docs/notes.txt", answer)

    def test_named_file_with_no_match_lists_contents(self):
        answer = _answer(
            "what does /home/user/docs/notes.txt say about wifi")
        self.assertIn("Project Apollo", answer)
        self.assertIn("/home/user/docs/notes.txt", answer)

    def test_named_file_summarised(self):
        answer = _answer(
            "summarise my file /home/user/docs/notes.txt")
        self.assertIn("Summary of", answer)
        self.assertIn("launch budget is $9,000", answer)
        self.assertIn("/home/user/docs/notes.txt", answer)

    def test_quoted_file_with_nothing_indexed_answers_from_the_file(self):
        # Wave 4e (W-27): a quoted FILE path is a file ref, not
        # an unindexed folder — and a named file needs no index.
        # This is the handed-file voice path ("summarise this").
        answer = _answer(
            'summarise this "/home/user/docs/notes.txt"',
            roots=_fake_roots(roots=[]))
        self.assertIn("Summary of", answer)
        self.assertIn("launch budget is $9,000", answer)
        self.assertIn("/home/user/docs/notes.txt", answer)
        self.assertNotIn("isn't indexed", answer)
        self.assertNotIn("Nothing is indexed yet", answer)

    def test_topic_summarised_from_passages(self):
        answer = _answer("summarise the budget")
        self.assertIn("From your files:", answer)
        self.assertIn("launch budget is $9,000", answer)
        self.assertIn("/home/user/docs/budget.pdf", answer)

    def test_unreadable_file_reason_surfaced(self):
        answer = _answer(
            "what does /home/user/docs/missing.txt say",
            read_file=_fake_read(text=None,
                                 reason="no such file: "
                                 "/home/user/docs/missing.txt"))
        self.assertIn("no such file", answer)

    def test_corrupt_file_reason_surfaced(self):
        answer = _answer(
            "what does /home/user/docs/broken.pdf say",
            read_file=_fake_read(text=None,
                                 reason="PDF unreadable: bad xref"))
        self.assertIn("PDF unreadable", answer)


class TestAnswerHeldOcr(unittest.TestCase):
    def test_scanned_image_returns_held_reason(self):
        answer = _answer(
            "what does /home/user/docs/scan.png say")
        self.assertIn("not indexed yet", answer)
        self.assertIn("OCR", answer)
        self.assertNotIn("launch budget", answer)

    def test_scanned_pdf_page_held_via_reader(self):
        # A PDF whose only content is scanned images: the read
        # leg reports it, and the answer repeats the reason
        # instead of inventing text.
        answer = _answer(
            "what does /home/user/docs/scan.pdf say",
            read_file=_fake_read(text=None, reason=(
                "no extractable text")))
        self.assertIn("no extractable text", answer)
        self.assertNotIn("launch budget", answer)


class TestAnswerOfflineAndRobustness(unittest.TestCase):
    def test_offline_signed_out_identical(self):
        # No provider here touches the network or sign-in: the
        # same fakes answer the same way twice, which is the
        # behaviour the Windows checklist re-proves live.
        first = _answer("what is the invoice total")
        second = _answer("what is the invoice total")
        self.assertEqual(first, second)
        self.assertIn("The invoice total is $42.00", first)

    def test_roots_failure_does_not_sink_answer(self):
        def bad_roots():
            raise RuntimeError("roots file unreadable")
        # Roots unreadable reads as "nothing indexed" — the
        # honest line, not a crash.
        answer = _answer("invoice total", roots=bad_roots)
        self.assertIn("Nothing is indexed yet", answer)

    def test_answer_never_raises(self):
        def bad_everything(*_args, **_kwargs):
            raise RuntimeError("everything is broken")
        answer = file_qa.answer_file_question(
            "anything", search=bad_everything, roots=bad_everything,
            read_file=bad_everything, summarise=bad_everything)
        self.assertIsInstance(answer, str)
        self.assertTrue(answer)


if __name__ == "__main__":
    unittest.main()
