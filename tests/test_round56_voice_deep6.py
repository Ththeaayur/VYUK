import asyncio
import queue

import numpy as np

from core.brain.turn_machine_input import (
    accepts_confirmation, confirmation_shape)
from core.failsafe import is_cancel_all_utterance
from core.voice import mic_loop
from core.voice.wake_word import (
    _match_from_result, _match_partial_text, _match_wake_phrase)


def test_antonym_restatement_never_confirms_explicit():
    for text in ("yes, keep it", "yes, save it", "yes, undo it",
                 "yes, restore it", "yes, spare it",
                 "yes, leave it", "yes, abort", "yes, revert it",
                 "yes, stop it", "yes, hold it"):
        assert not accepts_confirmation(text, "delete"), text
    assert accepts_confirmation("yes, delete it", "delete")
    assert accepts_confirmation("yes, save it", "plain")


def test_conditional_forms_never_confirm():
    for text in ("yes unless it rains", "yes provided it is safe",
                 "yes assuming that works", "yes as long as it is safe",
                 "yes in case it breaks", "hypothetically yes delete it",
                 "in theory yes delete it", "yes once you are ready"):
        assert not accepts_confirmation(text, "plain"), text
        assert not accepts_confirmation(text, "delete"), text
    assert accepts_confirmation("yes, delete it", "delete")


def test_deferred_time_forms_never_confirm():
    for text in ("yes in an hour", "yes in 2 hours delete it",
                 "yes in three days", "yes in a bit",
                 "yes this evening", "yes this afternoon",
                 "yes on friday", "yes next monday delete it",
                 "yes at noon", "yes at midnight"):
        assert not accepts_confirmation(text, "plain"), text
        assert not accepts_confirmation(text, "delete"), text
    assert accepts_confirmation("yes", "plain")


def test_kind_spelling_variants_are_explicit():
    for kind in (b"delete", "deleteFile", "permanentDelete",
                 "delete.", "delete/file", "delete:file",
                 "file.delete", "drop_table", "shred_file",
                 "reset_all", "clear_data", "close_account",
                 "deactivate_account", None, "", 123, ["delete"]):
        assert confirmation_shape(kind) == "explicit", kind
    for kind in ("open_app", "play_music", "close_app",
                 "clear_cache", "read_email"):
        assert confirmation_shape(kind) == "plain", kind
    assert not accepts_confirmation("yes", b"delete")
    assert not accepts_confirmation("yes", "deleteFile")


def test_junk_shape_coercion_never_confirms_or_stops():
    class _Yes:
        def __str__(self):
            return "yes delete it"

    class _Stop:
        def __str__(self):
            return "stop"

    assert not accepts_confirmation(_Yes(), "delete")
    assert not accepts_confirmation(["yes", "delete it"], "delete")
    assert not is_cancel_all_utterance(_Stop())
    assert not is_cancel_all_utterance(["stop"])
    assert _match_partial_text(123, ["hey vyuk"]) is None


def test_stop_speech_directed_forms():
    for text in ("hold on", "hang on", "wait a minute",
                 "one moment", "just a moment", "stop talking",
                 "stop speaking", "enough talking", "shut up",
                 "be quiet", "quiet", "hush", "vyuk hold on",
                 "please stop talking"):
        assert is_cancel_all_utterance(text), text
    for text in ("pause", "pause the music", "hold the door",
                 "quiet music", "stop the music"):
        assert not is_cancel_all_utterance(text), text


def test_stop_hidden_and_punctuation_forms():
    for text in ("st\u200bop", "stop\u202e", "stop...everything",
                 "cancel-all", "stop\u2014now", "stop: now",
                 "ok stop ok", "right stop right"):
        assert is_cancel_all_utterance(text), text
    for text in ("don't stop", "never stop", "stop: the music",
                 "cancel-all meetings"):
        assert not is_cancel_all_utterance(text), text


def test_wake_hyphen_quoted_and_hidden_forms():
    assert _match_wake_phrase("hey-vyuk", ["hey vyuk"]) == "hey vyuk"
    assert _match_wake_phrase("'hey vyuk'", ["hey vyuk"]) == "hey vyuk"
    assert _match_wake_phrase("hey vyuk", ["hey-vyuk"]) == "hey vyuk"
    assert _match_partial_text(
        "hey\u200b vyuk", ["hey vyuk"]) == "hey vyuk"
    assert _match_partial_text("hey-vyuk", ["hey vyuk"]) == "hey vyuk"
    assert _match_from_result(
        {"text": "hey\u200b vyuk"}, ["hey vyuk"]) == "hey vyuk"
    assert _match_from_result(
        {"text": "hey-vyuk"}, ["hey vyuk"]) == "hey vyuk"
    assert _match_wake_phrase("hey vyuks", ["hey vyuk"]) is None
    assert _match_wake_phrase("ahey vyuk", ["hey vyuk"]) is None


def test_barge_pending_survives_playback_end():
    def pcm(value):
        return np.full(1024, value, dtype=np.int16).tobytes()

    first = pcm(3000)
    chunks = [first] + [pcm(1500)] * 8 + [pcm(0)] * 30
    mic_queue = queue.Queue()
    for chunk in chunks:
        mic_queue.put(chunk)

    class _Mic:
        pass

    mic = _Mic()
    mic.mic_queue = mic_queue
    state = {"speaking": True, "running": True, "utterances": []}
    taken = {"count": 0}
    real_get = mic_queue.get_nowait

    def get_nowait():
        chunk = real_get()
        taken["count"] += 1
        if taken["count"] >= 2:
            state["speaking"] = False
        return chunk

    mic_queue.get_nowait = get_nowait

    async def on_utterance(data, trailing_silence_s=0.0):
        state["utterances"].append(data)

    async def run():
        task = asyncio.create_task(mic_loop.run_mic_loop(
            mic,
            running=lambda: state["running"],
            is_speaking=lambda: state["speaking"],
            set_speaking=lambda value: state.update(
                speaking=bool(value)),
            interrupt_playback=lambda: None,
            on_utterance=on_utterance))
        await asyncio.sleep(0.5)
        state["running"] = False
        await asyncio.wait_for(task, timeout=5.0)

    asyncio.run(run())
    assert state["utterances"]
    assert state["utterances"][0].startswith(first[:64])
