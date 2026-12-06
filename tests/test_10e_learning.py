"""Phase 10, Item 10e — LEARNING.

Headless tests for the smallest learning loop: fuzzy playbook
recall (exact -> case-insensitive -> keyword -> semantic),
lesson listing / forget, the mid-task correction hook, the
embedder latch repair + background download, and routine
graduation after exactly 2 verified replays.

Lab leg only. The voice-alone field leg (teach -> replay twice
reworded -> paraphrase recall -> correction persists -> inspect
-> forget -> strike) is OWED on the user's real Windows PC.
"""

import asyncio
import os
import pathlib
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
_PKGROOT = ROOT / ".pkgroot"
if _PKGROOT.is_dir() and str(_PKGROOT) not in sys.path:
    sys.path.insert(0, str(_PKGROOT))

from core.brain import planner_routines as routines  # noqa: E402
from core.brain import planner_rungoal as rg  # noqa: E402
from core.brain import task_correction as corr  # noqa: E402
from core.brain.task_learning import (  # noqa: E402
    forget_lesson as task_forget_lesson,
)
from core.brain.task_learning import list_lessons as task_list_lessons
from core.funnel import toolbox_embeddings as te  # noqa: E402
from core.memory.playbook_store import PlaybookStore  # noqa: E402


def _steps():
    return [{"tool": "open_app", "args": {"app": "word"},
             "description": "open word"}]


def _store(tmp):
    return PlaybookStore(pathlib.Path(tmp) / "playbooks.json")


# ---------------------------------------------------------------------------
# 1. Recall tiers
# ---------------------------------------------------------------------------

class RecallTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.book = _store(self._tmp.name)
        self.book.add("morning notes", _steps(), proof_job_id="task:1")
        self.book.add("evening notes", _steps(), proof_job_id="task:2")
        self.book.add("weekly report", _steps(),
                      failure="tried, failed")  # unproven

    def tearDown(self):
        self._tmp.cleanup()

    def test_exact_recall(self):
        r = self.book.recall("morning notes")
        self.assertTrue(r["ok"])
        self.assertEqual(r["tier"], "exact")
        self.assertEqual(r["matched_name"], "morning notes")
        self.assertEqual(r["steps"], _steps())

    def test_case_insensitive_recall(self):
        r = self.book.recall("Morning Notes")
        self.assertTrue(r["ok"])
        self.assertEqual(r["tier"], "case_insensitive")
        self.assertEqual(r["matched_name"], "morning notes")

    def test_keyword_recall_reworded_ask(self):
        # "do my morning notes" — filler words drop out, the
        # stemmed content tokens match exactly.
        r = self.book.recall("do my morning notes")
        self.assertTrue(r["ok"])
        self.assertEqual(r["tier"], "keyword")
        self.assertEqual(r["matched_name"], "morning notes")

    def test_keyword_recall_extra_word(self):
        r = self.book.recall("morning notes please")
        self.assertTrue(r["ok"])
        self.assertEqual(r["tier"], "keyword")
        self.assertEqual(r["matched_name"], "morning notes")

    def test_keyword_near_miss_does_not_match(self):
        # "evening notes" against "morning notes" shares one token
        # of three (Jaccard 1/3 < 0.5) — a near-miss is a miss,
        # never a guessed lesson. (It DOES match its own entry.)
        r = self.book.recall("evening notes")
        self.assertTrue(r["ok"])
        self.assertEqual(r["matched_name"], "evening notes")
        other = PlaybookStore(pathlib.Path(self._tmp.name) / "b.json")
        other.add("morning notes", _steps(), proof_job_id="task:1")
        r = other.recall("evening notes")
        self.assertFalse(r["ok"])

    def test_single_token_ask_matches(self):
        r = self.book.recall("notes")
        self.assertTrue(r["ok"])
        # Both entries share "notes"; the tie breaks
        # deterministically (alphabetical) — the point is a match
        # exists, not which of two identical-score names wins.
        self.assertIn(r["matched_name"], ("morning notes", "evening notes"))

    def test_unproven_entry_never_recalled(self):
        self.assertFalse(self.book.recall("weekly report")["ok"])
        self.assertFalse(self.book.recall("do my weekly report")["ok"])

    def test_empty_query_and_unknown_are_honest_misses(self):
        self.assertFalse(self.book.recall("")["ok"])
        self.assertFalse(self.book.recall("   ")["ok"])
        self.assertFalse(self.book.recall("book a flight")["ok"])

    def test_recall_never_writes(self):
        before = (pathlib.Path(self._tmp.name) / "playbooks.json").read_bytes()
        self.book.recall("do my morning notes")
        self.book.recall("no such lesson")
        after = (pathlib.Path(self._tmp.name) / "playbooks.json").read_bytes()
        self.assertEqual(before, after)


class FakeEmbedder:
    """Deterministic vectors keyed by exact text; unknown texts
    embed orthogonal to everything (cosine 0)."""

    def __init__(self, vectors):
        self.vectors = vectors
        self.calls = []

    def embed(self, texts):
        self.calls.append(list(texts))
        return [list(self.vectors.get(t, (0.0, 1.0))) for t in texts]


class SemanticRecallTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.book = _store(self._tmp.name)
        self.book.add("morning notes", _steps(), proof_job_id="task:1")
        self.book.add("evening notes", _steps(), proof_job_id="task:2")

    def tearDown(self):
        self._tmp.cleanup()

    def test_semantic_tier_finds_paraphrase_keyword_missed(self):
        # "dawn journal" shares no stemmed token with either name,
        # so the keyword tier misses; the semantic tier must find
        # "morning notes" (cos 0.9) over "evening notes" (cos 0).
        emb = FakeEmbedder({
            "dawn journal": (1.0, 0.0),
            "morning notes": (0.9, 0.4359),
            "evening notes": (0.0, 1.0),
        })
        r = self.book.recall("dawn journal", embedder=emb)
        self.assertTrue(r["ok"])
        self.assertEqual(r["tier"], "semantic")
        self.assertEqual(r["matched_name"], "morning notes")
        self.assertAlmostEqual(r["score"], 0.9, places=2)

    def test_semantic_below_threshold_is_a_miss(self):
        emb = FakeEmbedder({
            "quantum flux": (1.0, 0.0),
            "morning notes": (0.0, 1.0),
            "evening notes": (0.0, 1.0),
        })
        r = self.book.recall("quantum flux", embedder=emb)
        self.assertFalse(r["ok"])

    def test_no_embedder_skips_semantic_tier(self):
        # No embedder supplied (and no factory): the semantic tier
        # costs nothing and is skipped — a keyword miss stays a miss.
        r = self.book.recall("dawn journal")
        self.assertFalse(r["ok"])

    def test_embedder_factory_called_only_on_miss(self):
        calls = []

        def factory():
            calls.append(True)
            # Orthogonal to both lesson names: a genuine miss.
            return FakeEmbedder({"dawn journal": (1.0, 0.0),
                                 "morning notes": (0.0, 1.0),
                                 "evening notes": (0.0, 1.0)})

        # Keyword hit: the factory is never called (no model probe
        # is paid for when the cheap tiers already matched).
        r = self.book.recall("do my morning notes",
                             embedder_factory=factory)
        self.assertTrue(r["ok"])
        self.assertEqual(calls, [])
        # Keyword miss: the factory runs once.
        r = self.book.recall("dawn journal", embedder_factory=factory)
        self.assertFalse(r["ok"])
        self.assertEqual(len(calls), 1)

    def test_semantic_recall_at_500_entries_stays_fast(self):
        book = PlaybookStore(pathlib.Path(self._tmp.name) / "big.json")
        for i in range(500):
            book.add(f"task number {i} chores", _steps(),
                     proof_job_id=f"task:{i}")
        book.add("morning notes", _steps(), proof_job_id="task:1")
        emb = FakeEmbedder({"dawn journal": (1.0, 0.0)})
        t0 = time.perf_counter()
        r = book.recall("dawn journal", embedder=emb)
        dt_ms = (time.perf_counter() - t0) * 1000
        self.assertFalse(r["ok"])  # unknown text: orthogonal to all
        self.assertLess(dt_ms, 1000.0, f"semantic recall took {dt_ms:.1f} ms")
        t0 = time.perf_counter()
        r = book.recall("do my morning notes")
        dt_ms = (time.perf_counter() - t0) * 1000
        self.assertTrue(r["ok"])
        self.assertLess(dt_ms, 50.0, f"keyword recall took {dt_ms:.1f} ms")


# ---------------------------------------------------------------------------
# 2. List / forget lessons
# ---------------------------------------------------------------------------

class ListForgetTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.book = _store(self._tmp.name)
        self.book.add("morning notes", _steps(), proof_job_id="task:1")
        self.book.add("weekly report", _steps(),
                      failure="tried, failed")
        self.book.add_bullet("buy low", source="trace")

    def tearDown(self):
        self._tmp.cleanup()

    def test_list_lessons(self):
        lessons = self.book.list_lessons()
        self.assertEqual([l["name"] for l in lessons],
                         ["morning notes", "weekly report"])
        proven = {l["name"]: l for l in lessons}
        self.assertTrue(proven["morning notes"]["proven"])
        self.assertEqual(proven["morning notes"]["proof_job_id"], "task:1")
        self.assertEqual(proven["morning notes"]["steps"], 1)
        self.assertFalse(proven["weekly report"]["proven"])
        self.assertEqual(proven["weekly report"]["failure"],
                         "tried, failed")
        # Finance bullets are a separate namespace: never listed.
        self.assertNotIn("buy low", [l["name"] for l in lessons])
        self.assertEqual(task_list_lessons(self.book), lessons)
        self.assertEqual(task_list_lessons(None), [])

    def test_forget_lesson(self):
        self.assertTrue(self.book.forget_lesson("morning notes"))
        self.assertFalse(self.book.recall("morning notes")["ok"])
        self.assertEqual([l["name"] for l in self.book.list_lessons()],
                         ["weekly report"])
        # Finance bullets survive a lesson forget.
        self.assertEqual(len(self.book.list_bullets()), 1)

    def test_forget_lesson_case_insensitive_and_unknown(self):
        self.assertTrue(self.book.forget_lesson("MORNING NOTES"))
        self.assertFalse(self.book.forget_lesson("morning notes"))
        self.assertFalse(self.book.forget_lesson(""))
        self.assertEqual(
            task_forget_lesson(self.book, name="weekly report")
            ["forgotten"], True)
        self.assertEqual(
            task_forget_lesson(None, name="x")["forgotten"], False)

    def test_forget_drops_struck_pairs_for_the_name(self):
        self.book.strike("morning notes", "step failed on reuse")
        self.assertTrue(self.book.struck)
        self.assertTrue(self.book.forget_lesson("morning notes"))
        self.assertEqual(self.book.struck, [])
        # Re-teaching the same task on NEW evidence is not blocked
        # by the forgotten strike.
        self.book.add("morning notes", _steps(), proof_job_id="task:9")
        self.assertTrue(self.book.reuse("morning notes")["ok"])

    def test_forget_persists_across_reload(self):
        self.assertTrue(self.book.forget_lesson("morning notes"))
        from core.memory.playbook_store import load_playbook

        _notes, reloaded = load_playbook(
            pathlib.Path(self._tmp.name) / "playbooks.json")
        self.assertNotIn("morning notes", reloaded.names())


# ---------------------------------------------------------------------------
# 3. Correction hook
# ---------------------------------------------------------------------------

class CorrectionClassifyTests(unittest.TestCase):
    def test_correction_markers(self):
        for text in (
                "No — open it in Word, not Notepad",
                "no, use Word instead",
                "actually, open it in Word",
                "use Word instead of Notepad",
                "in Word, not Notepad",
                "open it in Word, not Notepad",
                "change it to Word",
                "do it in Word",
                "not Notepad, Word"):
            self.assertEqual(corr.classify_utterance(text), "correction",
                             text)

    def test_stop_and_retract(self):
        self.assertEqual(corr.classify_utterance("stop"), "stop")
        self.assertEqual(corr.classify_utterance("cancel that"), "stop")
        self.assertEqual(corr.classify_utterance("never mind"), "retract")
        self.assertEqual(
            corr.classify_utterance("never mind, do it the old way"),
            "retract")
        self.assertEqual(corr.classify_utterance("forget that"), "retract")

    def test_other_utterances_are_not_corrections(self):
        for text in (
                "book a flight to Goa",
                "what is on my screen?",
                "I do not want a reminder",
                "remind me in the morning",
                "",
                "yes"):
            self.assertEqual(corr.classify_utterance(text), "other", text)


class CorrectionParseTests(unittest.TestCase):
    def test_instead_of(self):
        self.assertEqual(
            corr.parse_replacement("use Word instead of Notepad"),
            ("Word", "Notepad"))
        self.assertEqual(
            corr.parse_replacement("open it in Word instead of Notepad"),
            ("Word", "Notepad"))

    def test_comma_not(self):
        self.assertEqual(
            corr.parse_replacement("in Word, not Notepad"),
            ("Word", "Notepad"))
        self.assertEqual(
            corr.parse_replacement("open it in Word, not Notepad"),
            ("Word", "Notepad"))

    def test_not_first(self):
        self.assertEqual(
            corr.parse_replacement("not Notepad, Word"),
            ("Word", "Notepad"))

    def test_no_replacement_is_none(self):
        self.assertIsNone(corr.parse_replacement("do it differently"))
        self.assertIsNone(corr.parse_replacement(""))
        # A side longer than a short phrase is not a clean pair.
        self.assertIsNone(corr.parse_replacement(
            "use the thing on the left hand side of the screen "
            "instead of Notepad"))


class CorrectionRecordTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.book = _store(self._tmp.name)
        self.book.add("morning notes", _steps(), proof_job_id="task:1")
        self.facts = []

        def _fake_learn(text, source="learned"):
            self.facts.append((text, source))
            return [{"key": "likes_word", "value": text}]

        self._patch = mock.patch(
            "core.memory.learning.learn_from_text", _fake_learn)
        self._patch.start()
        # 17.3: record_correction now writes through
        # record_preference, which READS the store (restatement
        # check) and the file mirror (evidence) before the
        # mocked write — point both at the temp dir so the test
        # never depends on the real DB's contents.
        from core.memory import learning as _learn
        from core.memory import memory_files as _mf
        from core.memory.memory import MemoryStore as _MS

        self._orig_store = _learn.memory_store
        _learn.memory_store = _MS(
            pathlib.Path(self._tmp.name) / "assistant.db")
        _mf.set_memories_dir(pathlib.Path(self._tmp.name) / "memories")

    def tearDown(self):
        from core.memory import learning as _learn
        from core.memory import memory_files as _mf

        _learn.memory_store = self._orig_store
        _mf.set_memories_dir(None)
        self._patch.stop()
        self._tmp.cleanup()

    def test_record_writes_note_and_fact(self):
        r = corr.record_correction(
            self.book, task_name="morning notes",
            correction_text="No — open it in Word, not Notepad")
        self.assertTrue(r["recorded"])
        self.assertTrue(r["noted"])
        self.assertTrue(r["fact_stored"])
        self.assertEqual(r["preference"],
                         "I prefer Word over Notepad for morning notes.")
        entry = self.book._goal_entries["morning notes"]
        self.assertTrue(entry.proven)  # the note never un-proves
        self.assertIn("Word instead of Notepad", entry.failure)
        self.assertEqual(len(self.facts), 1)
        self.assertEqual(self.facts[0][1], "learned:correction")
        self.assertIn("I prefer Word over Notepad", self.facts[0][0])

    def test_record_without_entry_keeps_fact_only(self):
        r = corr.record_correction(
            self.book, task_name="evening notes",
            correction_text="use Word instead of Notepad")
        self.assertTrue(r["recorded"])
        self.assertFalse(r["noted"])
        self.assertTrue(r["fact_stored"])
        self.assertIn("no playbook entry", r["reason"])

    def test_record_without_parsed_pair_files_a_note_sentence(self):
        r = corr.record_correction(
            self.book, task_name="morning notes",
            correction_text="do it more carefully next time")
        self.assertTrue(r["recorded"])
        self.assertEqual(r["preference"], "")
        self.assertIn("remember that for morning notes",
                      self.facts[0][0])

    def test_secret_shaped_correction_reaches_neither_store(self):
        r = corr.record_correction(
            self.book, task_name="morning notes",
            correction_text="no — the password is hunter2-secret")
        self.assertFalse(r["recorded"])
        self.assertIn("secret-shaped", r["reason"])
        self.assertEqual(self.facts, [])
        self.assertEqual(
            self.book._goal_entries["morning notes"].failure, "")

    def test_retract_records_note_writes_no_fact(self):
        r = corr.retract_correction(
            self.book, task_name="morning notes",
            correction_text="no — open it in Word")
        self.assertTrue(r["retracted"])
        self.assertEqual(self.facts, [])
        self.assertIn("retracted",
                      self.book._goal_entries["morning notes"].failure)

    def test_handle_mid_task_utterance_seam(self):
        r = corr.handle_mid_task_utterance(
            self.book, task_name="morning notes",
            text="No — open it in Word, not Notepad")
        self.assertEqual(r["kind"], "correction")
        self.assertTrue(r["recorded"])
        self.assertEqual(r["replacement"], ("Word", "Notepad"))
        r = corr.handle_mid_task_utterance(
            self.book, task_name="morning notes",
            text="book a flight to Goa")
        self.assertEqual(r["kind"], "other")
        self.assertFalse(r["recorded"])
        r = corr.handle_mid_task_utterance(
            self.book, task_name="morning notes", text="never mind")
        self.assertEqual(r["kind"], "retract")
        self.assertTrue(r["retracted"])


# ---------------------------------------------------------------------------
# 4. Embedder latch repair + background download (no network)
# ---------------------------------------------------------------------------

class EmbedderLatchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_dir = te.EMBEDDING_DIR
        self._orig_ready = te.embedding_model_ready
        self._orig_onnx = te.OnnxEmbedder
        te.EMBEDDING_DIR = pathlib.Path(self._tmp.name)
        te.set_embedder(None)

    def tearDown(self):
        te.EMBEDDING_DIR = self._orig_dir
        te.embedding_model_ready = self._orig_ready
        te.OnnxEmbedder = self._orig_onnx
        te.set_embedder(None)
        self._tmp.cleanup()

    def test_failed_probe_does_not_reprobe_while_files_unchanged(self):
        built = []

        class _Fake:
            def __init__(self, *a):
                built.append(True)

        te.OnnxEmbedder = _Fake
        # No files on disk, real readiness: the probe fails and
        # the latch sets.
        self.assertIsNone(te.get_embedder())
        self.assertTrue(te._embedder_failed)
        # Files unchanged, model now "ready": the latch still holds
        # — no re-probe, no construction, no 90 MB hash.
        te.embedding_model_ready = lambda: True
        self.assertIsNone(te.get_embedder())
        self.assertEqual(built, [])

    def test_changed_files_reprobe_and_use_the_model(self):
        built = []

        class _Fake:
            def __init__(self, *a):
                built.append(True)

        te.OnnxEmbedder = _Fake
        self.assertIsNone(te.get_embedder())  # latch sets, no files
        te.embedding_model_ready = lambda: True
        # A file appears mid-session (model downloaded / placed):
        # the signature changes, the latch clears, the model loads.
        (pathlib.Path(self._tmp.name) / "minilm-l6-v2.onnx").write_bytes(
            b"x")
        got = te.get_embedder()
        self.assertIsNotNone(got)
        self.assertEqual(len(built), 1)
        # Second call reuses the singleton, no second construction.
        self.assertIs(te.get_embedder(), got)
        self.assertEqual(len(built), 1)

    def test_ensure_success_clears_the_latch(self):
        te.get_embedder()  # latch sets (no files)
        self.assertTrue(te._embedder_failed)
        te.embedding_model_ready = lambda: True
        self.assertTrue(te.ensure_embedding_model())
        self.assertFalse(te._embedder_failed)
        self.assertIsNone(te._failed_probe_sig)

    def test_ensure_failure_keeps_honest_false(self):
        # Model absent, no download attempted: the latch sets and
        # the embedder stays honestly None.
        te.embedding_model_ready = lambda: False
        self.assertIsNone(te.get_embedder())
        self.assertTrue(te._embedder_failed)


class BackgroundDownloadTests(unittest.TestCase):
    def setUp(self):
        self._orig_ready = te.embedding_model_ready
        self._orig_ensure = te.ensure_embedding_model
        te.embedding_model_ready = lambda: False
        te._download_state.update(status="idle", error="")
        te._download_thread = None

    def tearDown(self):
        te.embedding_model_ready = self._orig_ready
        te.ensure_embedding_model = self._orig_ensure
        te._download_state.update(status="idle", error="")
        te._download_thread = None

    def test_download_runs_once_in_background(self):
        started = []

        def _fake_ensure(progress_cb=None):
            started.append(True)
            time.sleep(0.05)
            return True

        te.ensure_embedding_model = _fake_ensure
        first = te.request_embedding_model_download()
        self.assertTrue(first["started"])
        self.assertEqual(first["status"], "downloading")
        second = te.request_embedding_model_download()
        self.assertFalse(second["started"])
        self.assertEqual(second["status"], "downloading")
        te._download_thread.join(timeout=5)
        self.assertEqual(te.embedding_download_status()["status"], "ready")
        self.assertEqual(len(started), 1)

    def test_download_failure_is_reported_not_raised(self):
        te.ensure_embedding_model = lambda progress_cb=None: False
        r = te.request_embedding_model_download()
        self.assertTrue(r["started"])
        te._download_thread.join(timeout=5)
        status = te.embedding_download_status()
        self.assertEqual(status["status"], "failed")
        self.assertIn("failed", status["error"])

    def test_model_already_present_starts_nothing(self):
        te.embedding_model_ready = lambda: True
        r = te.request_embedding_model_download()
        self.assertFalse(r["started"])
        self.assertEqual(r["status"], "ready")


# ---------------------------------------------------------------------------
# 5. Routine graduation (2 verified replays, not 1)
# ---------------------------------------------------------------------------

class RoutineGraduationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._routines_path = pathlib.Path(self._tmp.name) / "routines.json"
        self._book = _store(self._tmp.name)
        # planner_routines loads routines through the planner facade
        # path and saves through its own import — patch both to tmp.
        import core.brain.planner as _planner

        self._planner = _planner
        self._orig_facade = _planner._ROUTINES_PATH
        self._orig_local = routines._ROUTINES_PATH
        _planner._ROUTINES_PATH = self._routines_path
        routines._ROUTINES_PATH = self._routines_path
        self.actions = [{"tool": "open_app", "args": {"app": "word"}}]
        msg = routines.save_routine("morning notes", actions=self.actions)
        self.assertIn("saved", msg)

    def tearDown(self):
        self._planner._ROUTINES_PATH = self._orig_facade
        routines._ROUTINES_PATH = self._orig_local
        self._tmp.cleanup()

    def _replay(self, task_id, verified):
        return routines.note_routine_replay(
            "morning notes", task_id=task_id, verified=verified,
            playbook=self._book, actions=self.actions)

    def test_first_verified_replay_writes_no_lesson(self):
        r = self._replay("aaa", True)
        self.assertFalse(r["graduated"])
        self.assertEqual(r["replays"], 1)
        self.assertFalse(self._book.reuse("morning notes")["ok"])
        self.assertFalse(self._book.recall("morning notes")["ok"])

    def test_second_verified_replay_graduates_with_both_receipts(self):
        self._replay("aaa", True)
        r = self._replay("bbb", True)
        self.assertTrue(r["graduated"])
        self.assertEqual(r["proof"], "routine:morning notes:aaa+bbb")
        lookup = self._book.reuse("morning notes")
        self.assertTrue(lookup["ok"])
        self.assertEqual(lookup["proof_job_id"],
                         "routine:morning notes:aaa+bbb")
        self.assertEqual(lookup["steps"][0]["tool"], "open_app")

    def test_failed_replay_breaks_the_streak(self):
        self._replay("aaa", True)
        r = self._replay("ccc", False)
        self.assertFalse(r["graduated"])
        self.assertEqual(r["replays"], 0)
        self._replay("ddd", True)
        self.assertFalse(self._book.reuse("morning notes")["ok"])
        r = self._replay("eee", True)
        self.assertTrue(r["graduated"])
        self.assertEqual(r["proof"], "routine:morning notes:ddd+eee")

    def test_same_task_id_twice_does_not_double_count(self):
        self._replay("aaa", True)
        r = self._replay("aaa", True)
        self.assertFalse(r["graduated"])
        self.assertEqual(r["replays"], 1)

    def test_resave_preserves_the_streak(self):
        self._replay("aaa", True)
        routines.save_routine("morning notes", actions=self.actions)
        r = self._replay("bbb", True)
        self.assertTrue(r["graduated"])

    def test_unknown_routine_graduates_nothing(self):
        r = routines.note_routine_replay(
            "no such routine", task_id="aaa", verified=True,
            playbook=self._book)
        self.assertFalse(r["graduated"])
        self.assertIn("no routine", r["reason"])


# ---------------------------------------------------------------------------
# 6. run_goal recall wiring (announcement names the reworded match)
# ---------------------------------------------------------------------------

class RunGoalRecallTests(unittest.TestCase):
    def _run(self, goal_text, book):
        async def _pick(goal, observation, history):
            return {"done": "all done"}

        async def _obs():
            return {"fg": "fake", "windows": ["fake"], "texts": []}

        def _verify(expect_text, before, after, result_text):
            return ("met", "goal state observed")

        return asyncio.run(rg.run_goal(
            goal_text, pick_action=_pick, observe=_obs,
            verify_expect=_verify, playbook=book))

    def test_reworded_ask_announces_the_recall(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = _store(tmp)
            # A click_anywhere-only lesson: the M-24 filter drops
            # its steps at lookup, so nothing executes — the test
            # proves the lookup + announcement, not a live click.
            book.add("morning notes",
                     [{"tool": "click_anywhere", "args": {},
                       "description": "click"}],
                     proof_job_id="task:1")
            result = self._run("do my morning notes", book)
            self.assertIn("Playbook matched for this goal", result)
            self.assertIn("matched by reworded ask", result)
            self.assertIn("morning notes", result)
            # The lesson was not struck by the dropped step.
            self.assertTrue(book.reuse("morning notes")["ok"])

    def test_exact_ask_announces_without_tier_note(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = _store(tmp)
            book.add("morning notes",
                     [{"tool": "click_anywhere", "args": {},
                       "description": "click"}],
                     proof_job_id="task:1")
            result = self._run("morning notes", book)
            self.assertIn("Playbook matched for this goal", result)
            self.assertNotIn("matched by reworded ask", result)

    def test_no_lesson_means_no_announcement(self):
        with tempfile.TemporaryDirectory() as tmp:
            book = _store(tmp)
            result = self._run("do my morning notes", book)
            self.assertNotIn("Playbook matched", result)


if __name__ == "__main__":
    unittest.main()
