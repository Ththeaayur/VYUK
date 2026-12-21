import math
import time

from core.brain.turn_machine_input import (
    PushToTalk, accepts_confirmation, confirmation_shape,
    explicit_confirmation_prompt)
from core.failsafe import is_cancel_all_utterance
from core.voice.live_latency import (
    AttemptLedger, TurnLatency, TurnStageTimer,
    distribution_summary, format_turn_summary)
from core.voice.local_client_vad import (
    NoiseFloorEstimator, _effective_vad_threshold,
    _vad_threshold)
from core.voice.wake_word import (
    _log_wake_confidences, _match_partial_text,
    _result_word_confidences)


def test_deferred_or_conditional_never_confirms():
    for text in ("yes, later", "yes, tomorrow", "do it later",
                 "go ahead later", "sure, in a minute",
                 "yes if it rains", "yes when I say",
                 "yes, after lunch", "ok at 5pm",
                 "sí mañana", "oui demain", "हाँ कल",
                 "はい、明日", "好的，明天"):
        assert not accepts_confirmation(text, "plain"), text
        assert not accepts_confirmation(text, "delete"), text
    assert accepts_confirmation("yes, delete it", "delete")
    assert accepts_confirmation("yes", "plain")


def test_irreversible_kind_variants():
    for kind in ("delete_file", "delete-file", "erase",
                 "wipe", "send money", "pay", "transfer"):
        assert confirmation_shape(kind) == "explicit", kind
    assert confirmation_shape("open_app") == "plain"
    assert not accepts_confirmation("yes", "delete_file")


def test_explicit_prompt_flattens_and_bounds():
    prompt = explicit_confirmation_prompt(
        "delete\nFAKE", "x\u202e" + "y" * 5000, "z\n" * 500)
    assert "\n" not in prompt
    assert "\u202e" not in prompt
    assert len(prompt) < 900


def test_ptt_raising_clock_never_crashes():
    def boom():
        raise RuntimeError("boom")
    ptt = PushToTalk(now_fn=boom)
    assert ptt.press() is False
    assert ptt.active is False
    assert ptt.mark_first_partial() == {
        "latency_s": None, "within_budget": False}


def test_cancel_all_polite_question_forms():
    for text in ("can you stop", "could you stop please",
                 "stop it", "wait stop", "stop wait",
                 "enough already", "that's enough",
                 "रोको", "ferma"):
        assert is_cancel_all_utterance(text), text
    for text in ("can you stop the music",
                 "don't stop", "stop the music"):
        assert not is_cancel_all_utterance(text), text


def test_wake_partial_string_and_junk_shapes():
    assert _match_partial_text("via oak", "via oak") == "via oak"
    assert _match_partial_text("v", "via oak") is None
    assert _match_partial_text("via oak", None) is None
    assert _match_partial_text("via oak", {"via oak": 1}) is None
    assert _match_partial_text("via oak", [123, None]) is None


def test_wake_confidence_log_bounds_and_shapes():
    pairs = _result_word_confidences(
        {"result": [{"word": "x\u202e", "conf": 0.5}] * 10000})
    assert len(pairs) == 100
    assert pairs[0] == ("x", 0.5)
    assert _result_word_confidences({"result": "via"}) == []
    assert _result_word_confidences([1, 2]) == []
    _log_wake_confidences([1, 2])
    _log_wake_confidences({"text": "via\noak"}, source="x\ny")


def test_barge_future_query_keeps_samples():
    estimator = NoiseFloorEstimator()
    base = time.monotonic()
    for i in range(6):
        estimator.observe(100, now=base + i * 0.1)
    assert estimator.noise_floor() == 100.0
    assert estimator.noise_floor(now=base + 99999) == 100.0
    assert estimator.sample_count() == 6


def test_effective_threshold_junk_falls_back():
    class Fake:
        def __init__(self, value):
            self.value = value

        def effective_threshold(self, now=None):
            return self.value
    for junk in (math.nan, math.inf, -5, 0, "loud", None):
        assert _effective_vad_threshold(Fake(junk)) == \
            _vad_threshold(), junk


def test_latency_distribution_shapes():
    assert distribution_summary([10, 20], -1)["count_over"] == 0
    assert distribution_summary(["10", "20"], "30")["n"] == 0
    assert distribution_summary(range(20000), 30)["n"] == 10000
    assert distribution_summary(123, 30)["n"] == 0


def test_attempt_ledger_honesty():
    ledger = AttemptLedger()
    ledger.record_attempt(attempt_id=1, tell_id=["x"],
                          reaction_ms=10, outcome="hit")
    assert ledger.summary()["attempts"] == 1
    bare = AttemptLedger()
    entry = bare.record_attempt(attempt_id=2, outcome="hit")
    assert entry["outcome"] == "unverified"
    timed = AttemptLedger()
    timed.record_attempt(attempt_id=3, t_dispatch_ms=100,
                         reaction_ms=10, outcome="hit")
    timed.update_verification(3, verified=True, t_effect_ms=50)
    assert timed.entries()[0]["effect_ms"] is None
    replay = AttemptLedger.from_dict({"attempts": [
        {"attempt_id": 1, "outcome": "hit", "reaction_ms": 10},
        {"attempt_id": 1, "outcome": "miss", "reaction_ms": 10,
         "t_effect_ms": 999}]})
    assert replay.entries()[0]["t_effect_ms"] is None
    assert replay.entries()[1]["t_effect_ms"] == 999.0


def test_stage_timer_and_format_shapes():
    timer = TurnStageTimer(clock=lambda: "x")
    timer.mark("stt")
    timer.mark(["junk"])
    timer.add("chat_ms", "50")
    timer.count("tool_calls", 1.9)
    timer.count("tool_calls", 2)
    summary = timer.finish()
    assert summary["counts"] == {"tool_calls": 2}
    assert summary["durations"] == {}
    line = format_turn_summary(
        {"total_ms": 5, "completed": "false",
         "counts": {"tool_calls": "3\nforged"}}, "x\u202e")
    assert "\n" not in line
    assert "\u202e" not in line
    assert "did not reach" in line
    turn = TurnLatency(clock=lambda: (_ for _ in ()).throw(
        RuntimeError("boom")))
    turn.note_voice()
    turn.note_first_audio()
    assert turn.summary()["first_sound_ms"] is None
