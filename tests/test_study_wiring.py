"""Study buddy wiring — Build Phase 5 (build plan §3).

Headless tests for ``core/study_wiring.py``. Every test uses
small fixture notes in a tmp dir, a tmp ``MemoryStore`` for the
BKT model and the flashcard deck, and fake providers where a
store is involved — nothing here touches the real disk index,
the network, or the user's real notes. The default (real)
providers and the real-files grounding on Windows are covered
only by the field-check list in the build plan — never by this
suite.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core import study_wiring as sw  # noqa: E402
from core.brain import course_grounding as cg  # noqa: E402
from core.brain import student_model as sm  # noqa: E402
from core.memory import MemoryStore  # noqa: E402

NOTES_A = (
    "Photosynthesis converts sunlight into chemical energy "
    "inside chloroplasts.\n"
    "Chlorophyll absorbs blue and red wavelengths while "
    "reflecting green light strongly.\n"
    "Osmosis moves water molecules across a semipermeable "
    "membrane toward higher concentration.\n"
)

NOTES_B = (
    "Mitochondria generate adenosine triphosphate through "
    "cellular respiration.\n"
    "Glycolysis breaks glucose molecules into pyruvate inside "
    "the cytoplasm quickly.\n"
)


def _tmp_store(testcase):
    tmp = Path(tempfile.mkdtemp(prefix="study_wiring_"))
    testcase.addCleanup(
        lambda: [os.unlink(p) for p in tmp.iterdir()] or tmp.rmdir())
    return MemoryStore(tmp / "assistant.db")


def _notes_dir(testcase, with_notes=True):
    tmp = Path(tempfile.mkdtemp(prefix="study_notes_"))
    testcase.addCleanup(
        lambda: __import__("shutil").rmtree(tmp, ignore_errors=True))
    if with_notes:
        (tmp / "biology.txt").write_text(NOTES_A, encoding="utf-8")
        (tmp / "cells.md").write_text(NOTES_B, encoding="utf-8")
    return tmp


def _buddy(testcase, with_notes=True):
    folder = _notes_dir(testcase, with_notes=with_notes)
    buddy = sw.StudyBuddy(model=sm.StudentModel(_tmp_store(testcase)))
    result = buddy.ingest(folder)
    return buddy, folder, result


class TestIngest(unittest.TestCase):
    def test_ingest_chosen_folder_yields_materials_with_sources(self):
        buddy, _folder, result = _buddy(self)
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["files"]), 2)
        self.assertEqual(result["skipped"], [])
        materials = sw.study_materials(buddy.registry)
        self.assertEqual(len(materials), 5)
        for material in materials:
            self.assertTrue(material["file"].endswith(
                (".txt", ".md")))
            self.assertTrue(material["lecture"])
            self.assertGreaterEqual(material["page"], 1)
        passages = [m["passage"] for m in materials]
        self.assertTrue(any("Photosynthesis" in p
                            for p in passages))

    def test_ingest_no_folder_is_honest(self):
        result = sw.ingest_notes_folder(None)
        self.assertFalse(result["ok"])
        self.assertIn("No notes folder chosen", result["reason"])
        self.assertIn("study my notes from", result["reason"])

    def test_ingest_missing_folder_names_it(self):
        result = sw.ingest_notes_folder("/no/such/folder/xyz")
        self.assertFalse(result["ok"])
        self.assertIn("No such folder", result["reason"])

    def test_ingest_empty_folder_names_it(self):
        folder = _notes_dir(self, with_notes=False)
        result = sw.ingest_notes_folder(folder)
        self.assertFalse(result["ok"])
        self.assertIn("No study files", result["reason"])

    def test_ingest_file_not_folder_names_it(self):
        folder = _notes_dir(self)
        result = sw.ingest_notes_folder(folder / "biology.txt")
        self.assertFalse(result["ok"])
        self.assertIn("not a folder", result["reason"])

    def test_ingest_never_scans_unasked(self):
        # Only the chosen folder is read: a sibling file with the
        # same content is never registered.
        folder = _notes_dir(self)
        sibling = folder.parent / "not_chosen.txt"
        sibling.write_text(NOTES_A, encoding="utf-8")
        self.addCleanup(lambda: sibling.unlink(missing_ok=True))
        registry = cg.CourseRegistry()
        result = sw.ingest_notes_folder(folder, registry=registry)
        self.assertTrue(result["ok"])
        names = [e["file"] for e in registry.list_files()]
        self.assertNotIn(str(sibling), names)

    def test_ingest_from_index_roots_no_roots_is_honest(self):
        result = sw.ingest_from_index_roots(roots=[])
        self.assertFalse(result["ok"])
        self.assertIn("No study material ingested yet",
                      result["reason"])

    def test_ingest_from_index_roots_uses_given_roots(self):
        folder = _notes_dir(self)
        result = sw.ingest_from_index_roots(roots=[str(folder)])
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["files"]), 2)


class TestGroundedGeneration(unittest.TestCase):
    def test_flashcards_from_notes_only_with_sources(self):
        buddy, _folder, _r = _buddy(self)
        result = buddy.flashcards()
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["cards"]), 5)
        for card in result["cards"]:
            source = card["source"]
            # The back is the key term; the front blanks it.
            self.assertNotIn(card["back"].lower(),
                             card["front"].lower())
            self.assertIn("____", card["front"])
            # The source passage is verbatim from the notes.
            self.assertIn(card["back"], source["passage"])
            self.assertTrue(source["file"].endswith(
                (".txt", ".md")))
            self.assertGreaterEqual(source["page"], 1)
        fronts = [c["front"] for c in result["cards"]]
        self.assertEqual(len(set(fronts)), len(fronts))

    def test_quiz_from_notes_only_with_sources(self):
        buddy, _folder, _r = _buddy(self)
        result = buddy.quiz(count=4)
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["items"]), 4)
        for item in result["items"]:
            self.assertEqual(len(item["options"]), 4)
            self.assertIn(item["answer_letter"], "ABCD")
            self.assertEqual(
                item["options"][item["answer_letter"]],
                item["correct"])
            self.assertEqual(len(set(item["options"].values())), 4)
            self.assertIn(item["correct"],
                          item["source"]["passage"])
            self.assertIn("____", item["question"])

    def test_quiz_deterministic_same_notes_same_quiz(self):
        buddy, _folder, _r = _buddy(self)
        first = buddy.quiz(count=4)
        second = buddy.quiz(count=4)
        self.assertEqual(first["items"], second["items"])

    def test_generation_with_no_material_is_honest(self):
        buddy = sw.StudyBuddy(
            model=sm.StudentModel(_tmp_store(self)))
        self.assertFalse(buddy.flashcards()["ok"])
        self.assertIn("No study material ingested yet",
                      buddy.flashcards()["reason"])
        self.assertFalse(buddy.quiz()["ok"])
        self.assertIn("No study material ingested yet",
                      buddy.quiz()["reason"])
        lesson = buddy.start_lesson()
        self.assertFalse(lesson["ok"])
        self.assertIn("No study material ingested yet",
                      lesson["reply"])

    def test_grounded_bite_source_verifies(self):
        buddy, _folder, _r = _buddy(self)
        materials = sw.study_materials(buddy.registry)
        bite, error = sw.build_grounded_bite_for(
            materials[0], buddy.registry)
        self.assertEqual(error, "")
        self.assertIsNotNone(bite)
        check = cg.check_bite(bite, buddy.registry)
        self.assertTrue(check["grounded"])
        # The check question never shows the gold.
        self.assertNotIn(bite.gold.lower(), bite.check.lower())

    def test_save_flashcards_uses_existing_deck(self):
        buddy, _folder, _r = _buddy(self)
        store = _tmp_store(self)
        with mock.patch(
                "core.skills_study_helpers._store",
                return_value=store), mock.patch(
                "core.skills_study_flashcards._store",
                return_value=store):
            saved = buddy.save_flashcards()
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["added"], 5)
        from core.skills_study_helpers import _cards
        with mock.patch("core.skills_study_helpers._store",
                        return_value=store):
            cards = _cards()
        self.assertEqual(len(cards), 5)
        self.assertTrue(all(c["front"].startswith("Fill in")
                            for c in cards))


class TestAnswering(unittest.TestCase):
    def test_question_in_notes_quotes_with_source(self):
        buddy, _folder, _r = _buddy(self)
        answer = buddy.ask("what is photosynthesis?")
        self.assertIn("Photosynthesis converts sunlight", answer)
        self.assertIn("biology.txt", answer)
        self.assertIn("p. 1", answer)

    def test_question_outside_notes_is_not_in_notes(self):
        buddy, _folder, _r = _buddy(self)
        answer = buddy.ask("what is the capital of France?")
        self.assertIn("not in your notes", answer.lower())
        self.assertNotIn("Paris", answer)

    def test_question_with_no_material_is_honest(self):
        buddy = sw.StudyBuddy(
            model=sm.StudentModel(_tmp_store(self)))
        self.assertIn("No study material ingested yet",
                      buddy.ask("what is photosynthesis?"))

    def test_answer_names_searched_files(self):
        buddy, _folder, _r = _buddy(self)
        answer = buddy.ask("quantum entanglement")
        self.assertIn("biology.txt", answer)
        self.assertIn("cells.md", answer)


class TestSocraticWiring(unittest.TestCase):
    def test_socratic_session_instantiated_from_notes(self):
        buddy, _folder, _r = _buddy(self)
        lesson = buddy.start_lesson(topic="photosynthesis")
        self.assertTrue(lesson["ok"])
        self.assertIn("____", lesson["reply"])
        self.assertIn("Source:", lesson["reply"])
        self.assertIn("biology.txt", lesson["reply"])
        # The gold is never in the question or the citation.
        self.assertNotIn("photosynthesis",
                         lesson["reply"].lower())
        self.assertIsNotNone(buddy._session)
        self.assertEqual(buddy._session.status, "checking")

    def test_socratic_correct_answer_grades_and_cites(self):
        buddy, _folder, _r = _buddy(self)
        lesson = buddy.start_lesson(topic="photosynthesis")
        self.assertTrue(lesson["ok"])
        result = buddy.respond("photosynthesis")
        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "done")
        self.assertIn("Source:", result["reply"])
        self.assertIn("biology.txt", result["reply"])
        # One clean transfer on record for the skill — BKT, not
        # a claim: the model computed it from this graded answer.
        record = buddy.model.get_skill(
            buddy._session_bite.skill)
        self.assertEqual(record["transfers"], 1)
        self.assertFalse(buddy.model.is_mastered(
            buddy._session_bite.skill))

    def test_socratic_wrong_answer_climbs_ladder_no_leak(self):
        buddy, _folder, _r = _buddy(self)
        buddy.start_lesson(topic="photosynthesis")
        result = buddy.respond("chlorophyll")
        self.assertEqual(result["status"], "checking")
        self.assertEqual(result["reply"].count("Hint:"), 1)
        self.assertNotIn("photosynthesis",
                         result["reply"].lower())

    def test_socratic_hint_word_costs_no_grade(self):
        buddy, _folder, _r = _buddy(self)
        buddy.start_lesson(topic="photosynthesis")
        result = buddy.respond("hint")
        self.assertEqual(result["status"], "checking")
        self.assertEqual(buddy._session.ladder_level, 1)
        record = buddy.model.get_skill(
            buddy._session_bite.skill)
        self.assertEqual(record["evidence"], 0)

    def test_free_question_without_lesson_asks_notes(self):
        buddy, _folder, _r = _buddy(self)
        result = buddy.respond("what is osmosis?")
        self.assertEqual(result["status"], "no_lesson")
        self.assertIn("Osmosis moves water", result["reply"])


class TestBktHonesty(unittest.TestCase):
    def test_mastery_line_no_evidence_is_honest(self):
        buddy = sw.StudyBuddy(
            model=sm.StudentModel(_tmp_store(self)))
        line = buddy.progress()
        self.assertIn("No study progress recorded yet", line)
        self.assertNotIn("mastered —", line)

    def test_mastery_line_reports_model_only(self):
        buddy, _folder, _r = _buddy(self)
        buddy.start_lesson(topic="photosynthesis")
        buddy.respond("photosynthesis")
        line = buddy.progress()
        skill = buddy._session_bite.skill
        self.assertIn(skill, line)
        self.assertIn("still learning", line)
        self.assertIn("1 clean transfer", line)
        self.assertNotIn("mastered —", line)

    def test_mastery_line_mastered_only_when_model_says_so(self):
        model = sm.StudentModel(_tmp_store(self))
        skill = "notes_biology"
        model.record_graded(skill, True, novel=True, hinted=False)
        model.record_graded(skill, True, novel=True, hinted=False)
        self.assertTrue(model.is_mastered(skill))
        line = sw.mastery_line(model, skill)
        self.assertIn("mastered", line)
        self.assertIn("2 clean transfers", line)


class TestTypedChatTurns(unittest.TestCase):
    def test_matcher_narrow(self):
        self.assertIsNone(sw.matches_study_question(
            "what's the weather?"))
        self.assertIsNone(sw.matches_study_question(
            "study hard for the exam"))
        self.assertEqual(sw.matches_study_question(
            "quiz me from my notes"), ("quiz", ""))
        self.assertEqual(sw.matches_study_question(
            "quiz me from my notes on cells"), ("quiz", "cells"))
        self.assertEqual(sw.matches_study_question(
            "study my notes: what is osmosis?"),
            ("ask", "what is osmosis?"))
        self.assertEqual(sw.matches_study_question(
            "start a lesson from my notes"),
            ("lesson", ""))
        self.assertEqual(sw.matches_study_question(
            "how am i doing at studying?"), ("progress", ""))

    def test_turn_ingest_then_quiz(self):
        buddy, folder, _r = _buddy(self)
        buddy2 = sw.StudyBuddy(
            model=sm.StudentModel(_tmp_store(self)))
        answer = sw.answer_study_turn(
            f"study my notes from {folder}", buddy=buddy2)
        self.assertIn("Ingested 2 file(s)", answer)
        quiz = sw.answer_study_turn("quiz me from my notes",
                                    buddy=buddy2)
        self.assertIn("Quiz — from your notes only:", quiz)
        self.assertIn("Source:", quiz)

    def test_turn_no_material_is_honest(self):
        buddy = sw.StudyBuddy(
            model=sm.StudentModel(_tmp_store(self)))
        self.assertIn("No study material ingested yet",
                      sw.answer_study_turn(
                          "quiz me from my notes", buddy=buddy))
        self.assertIn("No study material ingested yet",
                      sw.answer_study_turn(
                          "study my notes: what is osmosis?",
                          buddy=buddy))

    def test_turn_outside_notes_discipline(self):
        buddy, _folder, _r = _buddy(self)
        answer = sw.answer_study_turn(
            "study my notes: what is the capital of France?",
            buddy=buddy)
        self.assertIn("not in your notes", answer.lower())

    def test_turn_progress(self):
        buddy = sw.StudyBuddy(
            model=sm.StudentModel(_tmp_store(self)))
        answer = sw.answer_study_turn("study progress", buddy=buddy)
        self.assertIn("No study progress recorded yet", answer)

    def test_turn_lesson_then_answer(self):
        buddy, _folder, _r = _buddy(self)
        lesson = sw.answer_study_turn(
            "start a lesson from my notes on photosynthesis",
            buddy=buddy)
        self.assertIn("____", lesson)
        self.assertIn("Source:", lesson)
        answered = sw.answer_study_turn(
            "study my notes: photosynthesis", buddy=buddy)
        self.assertIn("Source:", answered)


if __name__ == "__main__":
    unittest.main()
