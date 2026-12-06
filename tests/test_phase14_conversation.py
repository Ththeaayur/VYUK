"""Phase 14 (14e) — continuous conversation: the directedness
gate in the live turn path, the follow-up window, and the
window's turn-voice stats.

Drives each session's real _process_utterance_turn with a
stubbed transcriber (no Whisper, no network): the turn the
gate serves reaches the brain; the turn it stands down reaches
nothing — no echo, no memory log, no brain turn. The gate is
pre-stashed with a controllable clock so the 20 s window is
exact, and the session's start time is set the same way (the
gate seeds from it at creation).
"""

import asyncio
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from core.brain.turn_machine_state import (
    DIRECTED_FOLLOW_UP_WINDOW_S, DirectednessGate, turn_addresses_her)
from gui.window_turns import TurnSurfacesMixin


class _Clock:
    def __init__(self, at=1000.0):
        self.at = at

    def __call__(self):
        return self.at


def _pcm():
    # 2048 zero bytes: the stubbed transcriber never reads it;
    # _max_chunk_rms on it is 0.0 (below the hallucination gate).
    return b"\x00" * 2048


class _LocalBase(unittest.TestCase):
    """Local engine: _process_utterance_turn with stubs."""

    def setUp(self):
        from core.voice import local_client_mic as _mic
        self._mic = _mic
        self._patch_hallucination = mock.patch.object(
            _mic, "_is_probable_hallucination", return_value=False)
        self._patch_hallucination.start()
        self.addCleanup(self._patch_hallucination.stop)
        self._patch_detector = mock.patch.object(
            _mic, "_consult_turn_detector", return_value=None)
        self._patch_detector.start()
        self.addCleanup(self._patch_detector.stop)
        self._patch_memory = mock.patch.object(
            _mic.memory_store, "log_message", return_value=None)
        self._patch_memory.start()
        self.addCleanup(self._patch_memory.stop)
        self.clock = _Clock()
        from core.voice.local_client import LocalLiveSession
        self.session = LocalLiveSession.__new__(LocalLiveSession)
        self.session._turn_lock = asyncio.Lock()
        self.session._turn_timer = None
        self.session._session_started_at = self.clock.at
        self.session._turn_directedness = DirectednessGate(
            now_fn=self.clock)
        self.session._turn_directedness.note_directed_turn_ended(
            now=self.clock.at)
        self.session._transcribe = lambda pcm: self._text
        self.session._speaking = False
        self.session._turn_tasks = set()
        self.session._last_utterance_at = 0.0
        self.session._last_brain_activity = 0.0
        self.session._last_stt_activity = 0.0
        self.session._session_tasks = []
        self.brain_turns = []
        self.echoes = []
        self.statuses = []

        async def _brain(text):
            self.brain_turns.append(text)

        self.session._brain_turn = _brain
        self.session.on_transcript = lambda role, text: \
            self.echoes.append((role, text))
        self.session._notify_status = lambda status: \
            self.statuses.append(status)
        self._text = "what's the time"

    def _run_turn(self):
        asyncio.run(self.session._process_utterance_turn(_pcm(), 0.0))

    def _gate(self):
        return self.session._turn_directedness


class LocalGateTests(_LocalBase):
    def test_first_turn_after_session_start_is_directed(self):
        self.clock.at = 1005.0  # 5 s after the seeded start
        self._run_turn()
        self.assertEqual(self.brain_turns, ["what's the time"])
        self.assertEqual(self.echoes, [("user", "what's the time")])
        self.assertEqual(self._gate().stats()["responded"], 1)
        self.assertEqual(self._gate().stats()["stood_down"], 0)

    def test_turn_after_20s_silence_stands_down(self):
        self.clock.at = 1000.0 + DIRECTED_FOLLOW_UP_WINDOW_S + 5.0
        self._run_turn()
        self.assertEqual(self.brain_turns, [])
        self.assertEqual(self.echoes, [])
        self.assertEqual(
            self._mic.memory_store.log_message.call_count, 0)
        self.assertEqual(self._gate().stats()["stood_down"], 1)
        self.assertIn("LISTENING", self.statuses)

    def test_addressed_turn_after_silence_is_directed(self):
        self.clock.at = 1000.0 + DIRECTED_FOLLOW_UP_WINDOW_S + 5.0
        self._text = "hey VYUK what's the time"
        self._run_turn()
        self.assertEqual(self.brain_turns, ["hey VYUK what's the time"])
        self.assertEqual(self._gate().stats()["responded"], 1)

    def test_follow_up_inside_window_needs_no_wake_word(self):
        self.clock.at = 1005.0
        self._run_turn()
        self.assertEqual(self.brain_turns, ["what's the time"])
        # The served turn ended at 1005; 15 s later — inside the
        # 20 s window — a plain follow-up is directed, no wake
        # word, no address.
        self.clock.at = 1020.0
        self._text = "and what about tomorrow"
        self._run_turn()
        self.assertEqual(self.brain_turns,
                         ["what's the time", "and what about tomorrow"])
        self.assertEqual(self._gate().stats()["responded"], 2)

    def test_window_closes_20s_after_the_last_directed_turn(self):
        self.clock.at = 1005.0
        self._run_turn()
        self.clock.at = 1020.0
        self._text = "and what about tomorrow"
        self._run_turn()
        # Last directed turn ended at 1020; 21 s later the
        # window has closed.
        self.clock.at = 1041.0
        self._text = "what's the weather"
        self._run_turn()
        self.assertEqual(len(self.brain_turns), 2)
        self.assertEqual(self._gate().stats()["stood_down"], 1)

    def test_typed_turn_rolls_the_window(self):
        # A typed turn is directed (typing is always directed):
        # a spoken follow-up inside 20 s of it needs no wake word.
        self.session.is_connected = True

        async def _send():
            return await self.session.send_text("remind me at 5")

        asyncio.run(_send())
        self.assertEqual(self.brain_turns, ["remind me at 5"])
        self.clock.at = self.clock.at + 10.0
        self._text = "actually make it 6"
        self._run_turn()
        self.assertEqual(self.brain_turns,
                         ["remind me at 5", "actually make it 6"])


class AddressedTests(unittest.TestCase):
    def test_addressed_forms(self):
        self.assertTrue(turn_addresses_her("hey VYUK what's the time"))
        self.assertTrue(turn_addresses_her("VYUK call mum"))
        self.assertTrue(turn_addresses_her("what time is it VYUK"))
        self.assertFalse(turn_addresses_her("what's the time"))
        self.assertFalse(turn_addresses_her("call mum"))
        # The embedded-word trap: "via oak" is not her name.
        self.assertFalse(turn_addresses_her("via oak"))
        self.assertFalse(turn_addresses_her(""))


class _LiteBase(unittest.TestCase):
    """Lite session: same gate, same shape, _respond instead of
    _brain_turn."""

    def setUp(self):
        from core.voice import lite_client_session as _lite
        self._patch_detector = mock.patch.object(
            _lite, "_consult_turn_detector", return_value=None)
        self._patch_detector.start()
        self.addCleanup(self._patch_detector.stop)
        self.clock = _Clock()
        from core.voice.lite_client_session import LiteLiveSession
        self.session = LiteLiveSession.__new__(LiteLiveSession)
        self.session._turn_lock = asyncio.Lock()
        self.session._turn_timer = None
        self.session._session_started_at = self.clock.at
        self.session._turn_directedness = DirectednessGate(
            now_fn=self.clock)
        self.session._turn_directedness.note_directed_turn_ended(
            now=self.clock.at)
        self.session._transcribe = lambda pcm: self._text
        self.session._speaking = False
        self.responded = []
        self.echoes = []
        self.statuses = []

        async def _respond(text):
            self.responded.append(text)

        self.session._respond = _respond
        self.session.on_transcript = lambda role, text: \
            self.echoes.append((role, text))
        self.session._notify_status = lambda status: \
            self.statuses.append(status)
        self._text = "what's the time"

    def _run_turn(self):
        asyncio.run(self.session._process_utterance_turn(_pcm(), 0.0))


class LiteGateTests(_LiteBase):
    def test_directed_turn_reaches_respond(self):
        self.clock.at = 1010.0
        self._run_turn()
        self.assertEqual(self.responded, ["what's the time"])

    def test_ambient_turn_stands_down(self):
        self.clock.at = 1000.0 + DIRECTED_FOLLOW_UP_WINDOW_S + 1.0
        self._run_turn()
        self.assertEqual(self.responded, [])
        self.assertEqual(self.echoes, [])


class _GroqBase(unittest.TestCase):
    """Groq session: same gate, same shape."""

    def setUp(self):
        from core.voice import cloud_text_lifecycle as _life
        self._life = _life
        self._patch_detector = mock.patch.object(
            _life, "_consult_turn_detector", return_value=None)
        self._patch_detector.start()
        self.addCleanup(self._patch_detector.stop)
        self._patch_memory = mock.patch.object(
            _life.memory_store, "log_message", return_value=None)
        self._patch_memory.start()
        self.addCleanup(self._patch_memory.stop)
        self.clock = _Clock()
        from core.voice.cloud_text_client import GroqSession
        self.session = GroqSession.__new__(GroqSession)
        self.session._turn_lock = asyncio.Lock()
        self.session._turn_timer = None
        self.session._session_started_at = self.clock.at
        self.session._turn_directedness = DirectednessGate(
            now_fn=self.clock)
        self.session._turn_directedness.note_directed_turn_ended(
            now=self.clock.at)
        self.session._transcribe = lambda pcm: self._text
        self.session._speaking = False
        self.brain_turns = []
        self.echoes = []
        self.statuses = []

        async def _brain(text):
            self.brain_turns.append(text)

        self.session._brain_turn = _brain
        self.session.on_transcript = lambda role, text: \
            self.echoes.append((role, text))
        self.session._notify_status = lambda status: \
            self.statuses.append(status)
        self._text = "what's the time"

    def _run_turn(self):
        asyncio.run(self.session._process_utterance_turn(_pcm(), 0.0))


class GroqGateTests(_GroqBase):
    def test_directed_turn_reaches_the_brain(self):
        self.clock.at = 1010.0
        self._run_turn()
        self.assertEqual(self.brain_turns, ["what's the time"])

    def test_ambient_turn_stands_down(self):
        self.clock.at = 1000.0 + DIRECTED_FOLLOW_UP_WINDOW_S + 1.0
        self._run_turn()
        self.assertEqual(self.brain_turns, [])
        self.assertEqual(self.echoes, [])
        self.assertEqual(
            self._life.memory_store.log_message.call_count, 0)


class WindowStatsTests(unittest.TestCase):
    def test_stats_read_the_live_engine(self):
        from core.brain.turn_machine_state import TurnStateMachine

        class _FakeEngine:
            pass

        host = TurnSurfacesMixin()
        engine = _FakeEngine()
        machine = TurnStateMachine(now_fn=lambda: 0.0)
        machine.on_assistant_started()
        machine.on_barge_in(genuine=False, rms=0.5)
        gate = DirectednessGate(now_fn=lambda: 1000.0)
        gate.note_directed_turn_ended(now=1000.0)
        gate.decide(now=1005.0)
        gate.decide(now=2000.0)
        engine._turn_state_machine = machine
        engine._turn_directedness = gate
        stats = host.turn_voice_stats(session=engine)
        self.assertEqual(stats["machine"]["false_barge_count"], 1)
        self.assertEqual(stats["directedness"]["responded"], 1)
        self.assertEqual(stats["directedness"]["stood_down"], 1)

    def test_stats_with_no_session_are_none_not_a_raise(self):
        host = TurnSurfacesMixin()
        stats = host.turn_voice_stats(session=None)
        # No live session is connected in this process (and the
        # facade import is guarded): both halves read None.
        self.assertIn("machine", stats)
        self.assertIn("directedness", stats)


class ResolverTests(unittest.TestCase):
    """Phase 14 (14e, C-14e-3): the referent resolver, pure —
    no session, no ledger (last_chain is always passed
    explicitly, so the real TaskLedger is never read here)."""

    def _turns(self, *pairs):
        from core.brain.context import Turn
        return [Turn(role=r, text=t) for r, t in pairs]

    def test_person_resolves_to_the_mentioned_name(self):
        from core.brain.context import resolve_referent
        turns = self._turns(
            ("user", "check my email"),
            ("assistant", "Mum emailed about the invoice."))
        result = resolve_referent(turns, "reply to him",
                                  last_chain=lambda: None)
        self.assertEqual(result["kind"], "person")
        self.assertEqual(result["name"], "Mum")
        self.assertEqual(result["resolved_text"], "reply to Mum")

    def test_person_from_sender_line(self):
        from core.brain.context import resolve_referent
        turns = self._turns(
            ("assistant",
             "You have 3 emails needing a reply. The first is from "
             "Priya about the project update."))
        result = resolve_referent(turns, "message her",
                                  last_chain=lambda: None)
        self.assertEqual(result["kind"], "person")
        self.assertEqual(result["name"], "Priya")
        self.assertEqual(result["resolved_text"], "message Priya")

    def test_person_ambiguous_asks(self):
        from core.brain.context import resolve_referent
        turns = self._turns(
            ("assistant", "Mum and Dad emailed."))
        result = resolve_referent(turns, "reply to him",
                                  last_chain=lambda: None)
        self.assertEqual(result["kind"], "unresolved")
        self.assertIn("More than one person", result["ask"])

    def test_person_none_mentioned_asks(self):
        from core.brain.context import resolve_referent
        turns = self._turns(("assistant", "Nothing needs a reply."))
        result = resolve_referent(turns, "reply to him",
                                  last_chain=lambda: None)
        self.assertEqual(result["kind"], "unresolved")
        self.assertIn("Who do you mean", result["ask"])

    def test_day_names_are_not_people(self):
        from core.brain.context import resolve_referent
        turns = self._turns(
            ("assistant", "The meeting moved from Monday to Tuesday."))
        result = resolve_referent(turns, "reply to him",
                                  last_chain=lambda: None)
        self.assertEqual(result["kind"], "unresolved")

    def test_ordinal_resolves_from_the_numbered_list(self):
        from core.brain.context import resolve_referent
        turns = self._turns(
            ("assistant",
             "You have 3 emails needing a reply:\n"
             "1. Mum — invoice due Friday.\n"
             "2. Dad — Sunday lunch.\n"
             "3. Priya — project update."))
        result = resolve_referent(turns, "read the second one",
                                  last_chain=lambda: None)
        self.assertEqual(result["kind"], "list_item")
        self.assertEqual(result["index"], 2)
        self.assertEqual(result["item"], "Dad — Sunday lunch.")
        self.assertEqual(result["resolved_text"],
                         "read Dad — Sunday lunch.")

    def test_ordinal_beyond_the_list_asks(self):
        from core.brain.context import resolve_referent
        turns = self._turns(
            ("assistant", "Two emails:\n1. Mum — invoice.\n"
             "2. Dad — lunch."))
        result = resolve_referent(turns, "read the fifth one",
                                  last_chain=lambda: None)
        self.assertEqual(result["kind"], "unresolved")
        self.assertIn("only 2", result["ask"])

    def test_ordinal_with_no_list_asks(self):
        from core.brain.context import resolve_referent
        turns = self._turns(("assistant", "Nothing needs a reply."))
        result = resolve_referent(turns, "read the second one",
                                  last_chain=lambda: None)
        self.assertEqual(result["kind"], "unresolved")
        self.assertIn("don't see a list", result["ask"])

    def test_repeat_resolves_to_the_last_chain(self):
        from core.brain.context import resolve_referent
        result = resolve_referent([], "do that again",
                                  last_chain=lambda: "call Mum")
        self.assertEqual(result["kind"], "repeat")
        self.assertEqual(result["resolved_text"], "call Mum")

    def test_repeat_with_no_chain_asks(self):
        from core.brain.context import resolve_referent
        result = resolve_referent([], "do that again",
                                  last_chain=lambda: None)
        self.assertEqual(result["kind"], "unresolved")
        self.assertIn("repeat", result["ask"])

    def test_no_referent_form_passes_through(self):
        from core.brain.context import resolve_referent
        turns = self._turns(
            ("assistant", "Mum emailed about the invoice."))
        self.assertEqual(
            resolve_referent(turns, "call mum",
                             last_chain=lambda: None)["kind"], "none")
        # Bare "do that" is a fresh command, not a repeat.
        self.assertEqual(
            resolve_referent(turns, "do that email",
                             last_chain=lambda: None)["kind"], "none")


class SessionTurnsTests(unittest.TestCase):
    """The session list: count cap + the gated compaction."""

    def test_list_caps_at_fifty_and_drops_the_oldest(self):
        from core.brain.context import (
            SESSION_TURNS_CAP, note_session_turn, session_turns)

        class _Session:
            pass

        session = _Session()
        for i in range(SESSION_TURNS_CAP + 10):
            note_session_turn(session, "user", "turn %d" % i)
        turns = session_turns(session)
        self.assertEqual(len(turns), SESSION_TURNS_CAP)
        self.assertEqual(turns[0].text, "turn 10")
        self.assertEqual(turns[-1].text, "turn 59")

    def test_compaction_stays_gated_without_an_eval(self):
        from core.brain.context import (
            COMPACTION_ENABLED, Turn, compact_session_turns,
            note_session_turn)

        class _Session:
            pass

        session = _Session()
        note_session_turn(session, "user", "hello")
        result = compact_session_turns(session, lambda turns: "summary")
        self.assertFalse(result["enabled"])
        self.assertFalse(COMPACTION_ENABLED)

    def test_compaction_eval_passes_on_a_realistic_session(self):
        # The harness proves compaction before enablement: a
        # long session compacts shorter, the newest user turn
        # survives verbatim, old tool outputs clear, and the
        # summary is deterministic. The production flag stays
        # OFF here — enablement needs a real session-replay
        # eval + a production summarise path (D-A59).
        from core.brain.context import (
            COMPACTION_ENABLED, CompactionConfig, Turn,
            evaluate_compaction)
        session = [Turn(role="user", text="check my email")]
        for i in range(30):
            session.append(Turn(
                role="assistant",
                text="Email %d from Person %d about a long invoice "
                     "with many details and numbers %d." % (i, i, i)))
            session.append(Turn(role="tool", text="tool output %d" % i))
        session.append(Turn(role="user", text="reply to him"))
        report = evaluate_compaction(
            session, CompactionConfig(threshold_tokens=100,
                                      keep_turns=2),
            summarise=lambda turns: "summary of %d turns"
                                    % len(turns))
        self.assertTrue(report["passed"], report)
        self.assertFalse(COMPACTION_ENABLED)


class LocalResolverTests(_LocalBase):
    """The resolver inside the real local _brain_turn, driven
    through the real _process_utterance_turn: substitution
    reaches the backend, an unresolvable referent is asked
    about (the backend never runs), and the session list is
    fed by served turns only."""

    def setUp(self):
        super().setUp()
        # The REAL _brain_turn (the stubbed recorder in the base
        # class would bypass the resolver); the backend is stubbed
        # instead, so the resolver's substitution is observable.
        del self.session._brain_turn
        self.session._backend = "builtin"
        self.session._history = []
        self.session._turn_action_trace = []
        self.backend_texts = []

        async def _builtin(text):
            self.backend_texts.append(text)

        self.session._brain_turn_builtin = _builtin
        self.spoken = []

        async def _speak(text):
            self.spoken.append(text)

        self.session._speak = _speak
        self._patch_chain = mock.patch.object(
            self._mic, "last_completed_chain",
            return_value="call Mum")
        self._patch_chain.start()
        self.addCleanup(self._patch_chain.stop)

    def _seed_triage(self):
        from core.brain.context import note_session_turn
        note_session_turn(
            self.session, "user", "check my email")
        note_session_turn(
            self.session, "assistant",
            "You have 3 emails needing a reply:\n"
            "1. Mum — invoice due Friday.\n"
            "2. Dad — Sunday lunch.\n"
            "3. Priya — project update.")

    def _seed_single_person(self):
        from core.brain.context import note_session_turn
        note_session_turn(
            self.session, "user", "check my email")
        note_session_turn(
            self.session, "assistant",
            "Mum emailed about the invoice.")

    def test_person_substitutes_before_the_backend(self):
        self._seed_single_person()
        self.clock.at = 1005.0
        self._text = "reply to him"
        self._run_turn()
        self.assertEqual(self.backend_texts, ["reply to Mum"])
        self.assertEqual(self.spoken, [])

    def test_person_ambiguous_after_a_three_person_triage_asks(self):
        # The triage names three people — "him" has no single
        # referent, so the turn ends with the question, not a
        # backend call (the ask-don't-guess rule, end to end).
        self._seed_triage()
        self.clock.at = 1005.0
        self._text = "reply to him"
        self._run_turn()
        self.assertEqual(self.backend_texts, [])
        self.assertEqual(len(self.spoken), 1)
        self.assertIn("More than one person", self.spoken[0])

    def test_ordinal_substitutes_before_the_backend(self):
        self._seed_triage()
        self.clock.at = 1005.0
        self._text = "read the second one"
        self._run_turn()
        self.assertEqual(self.backend_texts,
                         ["read Dad — Sunday lunch."])

    def test_repeat_reruns_the_last_chain(self):
        self.clock.at = 1005.0
        self._text = "do that again"
        self._run_turn()
        self.assertEqual(self.backend_texts, ["call Mum"])

    def test_unresolvable_referent_is_asked_not_guessed(self):
        self.clock.at = 1005.0
        self._text = "reply to him"  # nobody mentioned yet
        self._run_turn()
        self.assertEqual(self.backend_texts, [])
        self.assertEqual(len(self.spoken), 1)
        self.assertIn("Who do you mean", self.spoken[0])
        # The ask itself joins the session list as an assistant
        # turn — the owner hears it, so it is part of the
        # conversation.
        from core.brain.context import session_turns
        turns = session_turns(self.session)
        self.assertEqual(turns[-1].role, "assistant")
        self.assertIn("Who do you mean", turns[-1].text)

    def test_served_turn_feeds_the_list_and_stood_down_does_not(self):
        self.clock.at = 1005.0
        self._run_turn()
        from core.brain.context import session_turns
        self.assertEqual(
            [t.text for t in session_turns(self.session)],
            ["what's the time"])
        # The served turn ended at 1005; the window closes 20 s
        # after that, so 1026 (21 s on) stands down.
        self.clock.at = 1026.0
        self._text = "what's the weather"
        self._run_turn()
        self.assertEqual(
            [t.text for t in session_turns(self.session)],
            ["what's the time"])

    def test_lite_emit_feeds_the_assistant_side(self):
        # Lite's _emit_assistant is the choke point every lite
        # reply flows through: the assistant side of the list is
        # fed there.
        from core.voice.lite_client_session import LiteLiveSession
        from core.brain.context import session_turns
        session = LiteLiveSession.__new__(LiteLiveSession)
        session.on_transcript = lambda role, text: None
        session._emit_assistant("Mum emailed about the invoice.")
        turns = session_turns(session)
        self.assertEqual(len(turns), 1)
        self.assertEqual(turns[0].role, "assistant")
        self.assertIn("Mum emailed", turns[0].text)


if __name__ == "__main__":
    unittest.main()
