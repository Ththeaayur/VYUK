"""Heard-how-clearly flag for the funnel (Phase 18 section 3, D-RISK-3).

A voice turn is the one place a funnel call can be "heard
uncertainly": the three mic-loop brains (local, lite, Groq text)
each transcribe one finished utterance with faster-whisper, and
the segment confidences of that transcription are the only
evidence of whether the words are the user's. The gate consults
this flag: a low-confidence turn raises every free tier by one
for that turn — T0 stays free (reading is not acting), T1 asks,
T2/T3 ask with the low-confidence note added. The confidence
value itself is never shown as a number to the user (a
percentage invites argument); the sentence is "I didn't hear
that clearly".

This module is the single marker for that fact: a ContextVar
the utterance handlers set for the duration of one brain turn
(around ``_brain_turn`` / ``_respond``), read by
``_needs_confirmation``. It mirrors ``core/voice_origin.py``
(``voice_turn``): the funnel's ``execute()`` runs its stages —
including the confirm stage — in the CALLER thread, so the flag
set in the session's event-loop thread is visible where the
gate reads it (the handler dispatch alone runs in a worker
thread, with fresh contextvars — GAPS-23 F-V7 — and the gate
never runs there). Tasks created inside a turn inherit the flag
(asyncio copies the context at creation); the typed-text path
never sets it, so typed calls read ``"not-a-voice-turn"`` and
are never elevated. Live turns never set it either — Live hears
audio directly, with no ASR step to be uncertain about — so
they read the default too.

States: ``"clear"`` (every segment confident), ``"uncertain"``
(any segment low-confidence, no segments at all, or no hearing
recorded for this voice turn — fail-closed), and
``"not-a-voice-turn"`` (the default: typed and Live turns).
An unknown state passed to :func:`hearing_turn` reads as
``"uncertain"`` (fail-closed), never as clear.

Stdlib only, no tree imports — this module must never create an
import cycle (the funnel imports it, the voice sessions import
it).
"""

from __future__ import annotations

import contextlib
import contextvars

HEARING_CLEAR = "clear"
HEARING_UNCERTAIN = "uncertain"
HEARING_NOT_A_VOICE_TURN = "not-a-voice-turn"

_HEARING: contextvars.ContextVar[str] = contextvars.ContextVar(
    "vyuk_hearing", default=HEARING_NOT_A_VOICE_TURN)


def hearing() -> str:
    """How clearly the current turn was heard: "clear" |
    "uncertain" | "not-a-voice-turn" (the default)."""
    return _HEARING.get()


@contextlib.contextmanager
def hearing_turn(state: str):
    """Mark the enclosed block as heard with ``state``.

    Nesting is safe: the token restores the previous value on
    exit. An unknown or empty state reads as "uncertain"
    (fail-closed within a voice turn — a turn whose hearing was
    never recorded is not a turn heard clearly)."""
    token = _HEARING.set(
        state if state in (HEARING_CLEAR, HEARING_UNCERTAIN)
        else HEARING_UNCERTAIN)
    try:
        yield
    finally:
        _HEARING.reset(token)
