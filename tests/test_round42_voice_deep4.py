import math

from core.always_allow import is_always_allow_utterance
from core.brain.turn_machine_input import PushToTalk, accepts_confirmation
from core.failsafe import is_cancel_all_utterance
from core.languages import utterance_negates
from core.voice.live_latency import (
    AttemptLedger, LatencyLedger, ReflexTimings, TurnLatency,
    classify_attempt, distribution_summary, format_turn_summary)
from core.voice.local_client_vad import (
    NoiseFloorEstimator, _noise_floor_snapshot,
    _publish_noise_floor_snapshot)
from core.voice.wake_word import (
    _match_from_result, _match_partial_text,
    _result_word_confidences)


def test_irreversible_filler_is_not_restatement():
    for text in ("yes please", "yes thanks", "ok please",
                 "yes vyuk", "yes, um", "sure thing", "yes now",
                 "do it now", "haan please", "sí por favor",
                 "oui merci", "はいはい", "好的好的"):
        assert not accepts_confirmation(text, "delete"), text
        assert accepts_confirmation(text, "plain"), text
    assert accepts_confirmation("yes, delete it", "delete")
    assert accepts_confirmation("yes quickly delete it", "delete")
    assert accepts_confirmation("はい、削除して", "delete")


def test_uncertain_or_questioning_never_confirms():
    for text in ("yes maybe", "yes probably", "yes I guess",
                 "yes, whatever", "yes if you must",
                 "yes? delete it", "sí, quizás", "oui, peut-être",
                 "हाँ, शायद"):
        assert not accepts_confirmation(text, "plain"), text
        assert not accepts_confirmation(text, "delete"), text


def test_negation_idioms_all_languages():
    for text in ("no hay problema, sí", "pas mal, oui",
                 "no doubt, yes", "non male, sì",
                 "問題ない、はい", "没问题，好的"):
        assert not utterance_negates(text), text
    assert utterance_negates("no problemo, yes")
    assert utterance_negates("no problem, don't")


def test_cancel_all_now_and_addressed_forms():
    for text in ("stop now", "stop right now", "stop vyuk",
                 "abort", "cancel it all", "बस करो",
                 "chup karo", "chup raho"):
        assert is_cancel_all_utterance(text), text
    for text in ("stop the music", "stop the music now",
                 "open chrome now", "don't stop"):
        assert not is_cancel_all_utterance(text), text


def test_ptt_latency_honesty():
    ptt = PushToTalk()
    assert ptt.press(now=10.0)
    assert ptt.press(now=20.0)
    assert ptt.press_count == 1
    result = ptt.mark_first_partial(now=20.1)
    assert result["latency_s"] > 10
    assert result["within_budget"] is False
    early = PushToTalk()
    early.press(now=10.0)
    assert early.mark_first_partial(now=9.0) == {
        "latency_s": None, "within_budget": False}
    for bad in (math.nan, math.inf, True, "10"):
        broken = PushToTalk()
        assert broken.press(now=bad) is False
        assert broken.active is False
    toggle = PushToTalk(mode=" Toggle ")
    assert toggle.mode == "toggle"
    assert toggle.press(now=0.0)
    assert not toggle.press(now=1.0)


def test_wake_match_and_confidence_shapes():
    assert _match_from_result(
        {"text": "via oak."}, ["via oak"]) == "via oak"
    assert _match_from_result(
        {"text": "[unk] via oak"}, ["via oak"]) is None
    assert _match_partial_text(
        "Hey, via oak!", ["hey via oak"]) == "hey via oak"
    assert _match_from_result({"text": "via oak"}, "via oak")
    pairs = _result_word_confidences({"result": [
        {"word": "a\nforged", "conf": True},
        {"word": "b", "conf": math.nan},
        {"word": "c", "conf": 2.0},
        {"word": "d", "conf": 0.5},
    ]})
    assert pairs == [("a forged", None), ("b", None),
                     ("c", None), ("d", 0.5)]


def test_barge_estimator_shapes():
    estimator = NoiseFloorEstimator(cap_factor=0.1)
    assert estimator.cap_factor == 1.0
    for i in range(6):
        estimator.observe(1000.0, now=float(i))
    assert estimator.effective_threshold(config_floor=400.0) == 400.0
    assert estimator.effective_threshold(config_floor=True) >= 400.0
    guarded = NoiseFloorEstimator()
    for i in range(6):
        guarded.observe(1000.0, in_utterance="true", now=float(i))
    assert guarded.sample_count() == 0
    _publish_noise_floor_snapshot(math.nan, "x", True, "many")
    snap = _noise_floor_snapshot()
    assert snap["noise_floor_rms"] is None
    assert snap["effective_threshold_rms"] is None
    assert snap["samples"] == 0


def test_latency_ledger_and_turn_shapes():
    ledger = LatencyLedger(maxlen=math.inf)
    ledger.add("junk")
    ledger.add({"first_sound_ms": 100.0, "within_budget": True})
    assert len(ledger.recent()) == 1
    assert ledger.worst_first_sound_ms() == 100.0
    turn = TurnLatency(clock=lambda: 0.0)
    turn.note_voice(at=10.0)
    turn.note_voice(at=5.0)
    turn.note_first_audio(at=10.4)
    assert abs(turn.summary()["first_sound_ms"] - 400.0) < 0.01
    turn.note_filler("one\ntwo " + "x" * 200)
    filler = turn.summary()["filler"]
    assert "\n" not in filler and len(filler) <= 80
    line = format_turn_summary(
        {"total_ms": 5, "durations": "junk", "counts": "junk"},
        "turn\nforged")
    assert "\n" not in line and "5 ms" in line
    assert format_turn_summary("junk", "turn")


def test_reflex_and_attempt_shapes():
    reflex = ReflexTimings(maxlen="many")
    reflex.record({"iter": 1, "step_ms": True,
                   "reaction_ms": math.nan, "reused": "false"})
    reflex.record({"iter": 1, "step_ms": -5.0,
                   "reaction_ms": 50.0, "reused": True})
    reflex.update_verification(1, "yes")
    summary = reflex.summary()
    assert summary["stages"]["step_ms"]["n"] == 0
    assert summary["reaction_ms"]["n"] == 1
    assert summary["reused_frames"] == 1
    assert reflex.recent()[1]["verified"] == "yes"
    assert distribution_summary("123", 10)["n"] == 0
    assert distribution_summary([True, -1, math.inf, 5], 10)["n"] == 1
    assert classify_attempt(50, None, "false") == "unverified"
    assert classify_attempt(-1, None, True) == "unverified"
    assert classify_attempt(
        50, {"earliest_ms": 100, "latest_ms": 10},
        True) == "unverified"
    ledger = AttemptLedger(maxlen=math.inf)
    ledger.record_attempt(attempt_id=1, reaction_ms=-5,
                          outcome="hit")
    assert ledger.entries()[0]["reaction_ms"] is None
    replayed = AttemptLedger.from_dict({"attempts": "junk"})
    assert len(replayed) == 0


def test_always_allow_other_languages():
    for text in ("siempre permite la cámara",
                 "toujours autorise la caméra",
                 "sempre permita a câmera",
                 "हमेशा अनुमति दो कैमरा",
                 "いつも許可してカメラ",
                 "总是允许摄像头",
                 "always allow the camera"):
        assert is_always_allow_utterance(text), text
    assert not is_always_allow_utterance(
        "always disallow the camera")
    assert not is_always_allow_utterance("allow the camera")
