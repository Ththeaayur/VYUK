"""Hands-free mode for parents/elderly — Build Phase 7.

A *mode*, not a second app. One simplified Home surface, large
text, few big buttons, wake word on by default *inside this mode
only*, always-listening while it is on, and a confirm-by-voice
loop for every effectful action.

Deliberate limits (see ~/workspace/VYUK-build-plan.md §3 Phase 7):

- ENTER BY GUI SWITCH OR CONFIRMED VOICE (Wave 4e, W-04,
  owner decision D-04). Voice CAN arm this mode — but never
  silently: the arm runs through the funnel tool
  ``enter_hands_free``, which is confirm-gated, so the owner
  hears the proposal and says an explicit yes first, and the
  tool's result is spoken aloud as the announcement that the
  mode is on. ``enter_mode`` accepts ``"gui-switch"`` and
  ``"voice-confirmed"`` — the latter only ever passed by that
  tool after the gate approved. Any other source (notably a
  bare ``"voice"``) refuses whole. Voice *can* always disarm
  it ("exit hands-free mode" / "stop hands-free"), and exiting
  restores normal Home.
- WAKE WORD DEFAULTS. Outside the mode the wake default stays
  OFF (``WAKE_SHIPS_ENABLED_BY_DEFAULT = False`` in
  ``core/voice/wake_word.py`` — unchanged here). Inside the
  mode it is ON, *when the Vosk wake model is actually on disk*.
  Wake model missing → an honest line, and the push-to-talk /
  mic button still works. No new recording or storage: voice
  data follows the existing voice paths only.
- CONFIRM BY VOICE GOES THROUGH THE EXISTING CONFIRM GATE.
  Nothing here changes ``core/confirm_gate.py``. The voice
  handler this module builds (``voice_confirm_handler``) is a
  handler *for* that gate: it speaks the plain-words prompt,
  listens for the reply, and returns the literal bool ``True``
  only on an explicit spoken yes. Anything else — no, silence,
  "maybe", an unheard reply — is a denial, and the action does
  NOT run. The gate's own default-deny (no handler, handler
  raises, timeout, non-bool True) still applies on top.
- DESCRIPTORS STAY DESCRIPTORS. The simplified surface is
  described with ``core/accessibility.describe_window`` over a
  caller-supplied snapshot of the mode's buttons. The mode
  READS those descriptors; it never turns them into acting
  tools, never labels the user, and never infers anything
  about anyone (the refusals in ``core/accessibility.py``
  are honoured, not worked around).
- ROUTING ONLY. Call / message / calendar tasks route through
  EXISTING paths only — the SIP voice-agent path in
  ``core/voice_agent.py`` for calls, the existing calendar /
  email-send tools for the rest. No dialer is built here, no
  new calling integration, no Phone Link work (that is Phase 8).
- NO NEW REGISTRY TOOL in this phase. The engine is called
  from the typed-chat hook (``gui/window_session_typed.py``)
  for exit/repeat commands and from the Home switch/panel
  (``gui/hands_free_widget.py``); the live voice loop calls
  ``handle_spoken_turn`` with the transcript it already has.
- FAIL CLOSED, FAIL HONESTLY. Wake unavailable → honest line.
  Confirm unheard / ambiguous → the action does NOT run,
  VYUK asks again. Unclear speech → "I didn't catch that —
  could you say it again?" — never a guessed action. Exiting
  the mode always works, including by voice.

$0 / privacy: pure local computation over existing paths.
Mode state is one local JSON setting under DATA_DIR; no
recording, no new storage of voice data, no network, no
sign-in needed for the mode itself.

This module is stdlib-only and Qt-free, so it is testable
headless. GUI lives in ``gui/hands_free_widget.py``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "WAKE_DEFAULT_OUTSIDE_MODE",
    "WAKE_PHRASE",
    "LARGE_FONT_PT",
    "BUTTON_MIN_HEIGHT_PX",
    "HIGH_CONTRAST_BG",
    "HIGH_CONTRAST_TEXT",
    "HIGH_CONTRAST_ACCENT",
    "MODE_BADGE_TEXT",
    "HANDS_FREE_BUTTONS",
    "HandsFreeState",
    "new_state",
    "enter_mode",
    "exit_mode",
    "wake_word_enabled",
    "wake_status_line",
    "matches_exit_command",
    "matches_repeat_command",
    "matches_enter_command",
    "is_unclear_speech",
    "record_answer",
    "repeat_last_answer",
    "begin_voice_confirm",
    "resolve_voice_confirm",
    "voice_confirm_handler",
    "handle_spoken_turn",
    "hands_free_surface",
    "hands_free_surface_description",
    "mode_file_path",
    "save_mode",
    "load_mode",
    "try_live_hands_free_turn",
]

#: The wake default OUTSIDE this mode — OFF, mirroring
#: ``WAKE_SHIPS_ENABLED_BY_DEFAULT = False`` in
#: ``core/voice/wake_word.py``. This module never changes it.
WAKE_DEFAULT_OUTSIDE_MODE = False

#: The wake phrase the Vosk spotter listens for (same phrase as
#: the existing wake-word engine: "Hey VYUK").
WAKE_PHRASE = "Hey VYUK"

#: Simplified-surface presentation. Large text, high contrast,
#: few big buttons — wired to the existing design-system themes
#: by the GUI panel, not by inventing a second theme here.
LARGE_FONT_PT = 20
BUTTON_MIN_HEIGHT_PX = 64
HIGH_CONTRAST_BG = "#FFFFFF"
HIGH_CONTRAST_TEXT = "#000000"
HIGH_CONTRAST_ACCENT = "#0033CC"

#: The visible pill/badge text while the mode is on.
MODE_BADGE_TEXT = "Hands-free mode is ON"

#: The essential few buttons. Each entry names the EXISTING path
#: it routes to — the mode adds no new capability, it only makes
#: the existing ones big and few. "Call" routes to the existing
#: SIP voice-agent path (core/voice_agent.py, operator-supplied
#: SIP trunk per call, never stored); it is NOT a dialer and NOT
#: Phone Link calling (Phase 8).
HANDS_FREE_BUTTONS = (
    ("speak", "Speak", "Push-to-talk microphone (existing mic button)"),
    ("calendar", "Calendar today",
     "Calendar today (existing calendar tools / morning briefing)"),
    ("messages", "Messages", "Messages (existing messages surface)"),
    ("call", "Call",
     "Call via the existing SIP voice-agent path only "
     "(core/voice_agent.py) — no dialer, no new integration"),
    ("help", "Help", "Plain-words help for this mode"),
    ("exit", "Exit hands-free",
     "Leave hands-free mode and restore normal Home"),
)

#: Spoken exit phrases. Voice can always disarm the mode.
_EXIT_PHRASES = (
    "exit hands-free mode",
    "stop hands-free mode",
    "turn off hands-free mode",
    "leave hands-free mode",
    "exit hands-free",
    "stop hands-free",
    "turn off hands-free",
    "turn hands-free off",
    "hands-free off",
)

#: Spoken repeat phrases. "slowly"/"slower" selects the slower
#: re-speak; anything else repeats at the normal rate.
_REPEAT_PHRASES = (
    "say that again",
    "say it again",
    "repeat that",
    "say that slowly",
    "say it slowly",
    "say that slower",
    "say it slower",
    "repeat that slowly",
)

#: Spoken phrases that sound like entering the mode. Voice can
#: NEVER arm it — these are recognised only so the refusal can
#: be spoken in plain words ("hands-free mode can only be
#: switched on from the screen").
_ENTER_PHRASES = (
    "enter hands-free mode",
    "start hands-free mode",
    "turn on hands-free mode",
    "turn on hands-free",
    "hands-free on",
    "hands-free mode on",
    # Wave 4e (W-04, D-04): the owner's own arming phrase —
    # "go hands-free" — routes to the confirm-gated voice
    # arming, never to a silent arm.
    "go hands-free",
    "go hands free",
)

#: Explicit yes — the ONLY replies that approve a pending
#: confirm-by-voice action. Anything else is not a yes.
_YES_WORDS = (
    "yes",
    "yeah",
    "yep",
    "yes please",
    "go ahead",
    "do it",
    "confirm",
    "please do",
    "okay do it",
)

#: Explicit no — cancels the pending action outright.
_NO_WORDS = (
    "no",
    "nope",
    "no thanks",
    "not now",
    "cancel",
    "don't do it",
    "do not do it",
    "stop",
)

#: Filler-only speech counts as unclear, never as an intent.
_FILLER_WORDS = frozenset({"um", "uh", "hmm", "er", "ah", "mmm"})

#: The plain-words re-ask for unclear speech. Never a guess.
UNCLEAR_LINE = "I didn't catch that — could you say it again?"

#: Spoken when a yes arrives in an unproven session (Phase 18
#: §2, D-PROV-3): the session has not been proven the owner's,
#: so a spoken yes cannot approve — the popup stays up for an
#: on-screen answer, or the owner proves the session (screen
#: unlock, or the voice PIN) and asks again. A "no" needs no
#: proof and is never refused this way.
UNPROVEN_VOICE_REFUSAL = (
    "That session hasn't been proven as yours yet, so a spoken "
    "yes can't approve it. Unlock it on screen, or use your "
    "voice PIN, then ask again."
)

#: Spoken when the mode is armed by voice (Wave 4e, W-04,
#: D-04): the audible announcement, never silent. The funnel
#: tool returns this line and the live loop speaks it.
HANDS_FREE_ARMED_LINE = (
    "Hands-free mode is on and saved. This switch does not by "
    "itself start the microphone, so use the Speak button or "
    "the wake word if listening is already on. Say \"exit "
    "hands-free mode\" any time to switch it off."
)

#: Spoken when an arming phrase arrives while the mode is
#: already on.
HANDS_FREE_ALREADY_ON_LINE = (
    "Hands-free mode is already on. Use the Speak button or "
    "the wake word if listening is already on."
)

#: Spoken when the wake model is missing inside the mode.
WAKE_UNAVAILABLE_LINE = (
    "Listening for the wake word isn't available in this build — "
    "the wake-word model isn't on this machine yet. The Speak "
    "button still works: tap it and talk, and I'll listen."
)

#: Spoken when there is nothing to repeat yet.
NOTHING_TO_REPEAT_LINE = (
    "I haven't said anything yet in hands-free mode, so there "
    "is nothing to repeat."
)

MODE_FILE_NAME = "hands_free_mode.json"

#: Re-speak rates: normal, and slower for "say it slowly".
SPEAK_RATE_NORMAL = 1.0
SPEAK_RATE_SLOW = 0.7


def _normalise(text):
    """Lower-case, strip punctuation, collapse whitespace."""
    if not isinstance(text, str):
        return ""
    cleaned = re.sub(r"[^a-z0-9' ]+", " ", text.lower())
    return " ".join(cleaned.split())


def _normalised(phrases):
    """Phrase list normalised the same way transcripts are, so
    "exit hands-free mode" matches "exit hands free mode"."""
    return frozenset(_normalise(p) for p in phrases)


_EXIT_NORM = _normalised(_EXIT_PHRASES)
_REPEAT_NORM = _normalised(_REPEAT_PHRASES)
_ENTER_NORM = _normalised(_ENTER_PHRASES)


@dataclass
class HandsFreeState:
    """The mode's state. Local only; persisted as one JSON
    setting (see ``save_mode`` / ``load_mode``).

    ``active`` is True only while the mode is on. ``entered_via``
    records how it was entered — ``"gui-switch"`` or
    ``"voice-confirmed"`` (Wave 4e, W-04, D-04: voice arming is
    allowed only after the confirm gate approved it).
    ``last_answer`` is the last answer spoken in the mode, so "say
    that again" / "say it slowly" can re-speak it. It persists in
    the mode file (Wave 4e, W-05): the live voice loop is
    stateless across turns — each turn loads the mode from disk —
    so a memory-only last answer could never survive to the next
    turn there. It is already-spoken text in the mode's own local
    file, never a new recording or a new store.
    ``pending_confirm`` is the action currently awaiting an
    explicit spoken yes, or None. ``wake_available`` is None until
    probed (wake model on disk?), then True/False.
    """

    active: bool = False
    entered_via: str | None = None
    last_answer: str = ""
    pending_confirm: dict | None = None
    wake_available: bool | None = None


def new_state() -> HandsFreeState:
    """A fresh, mode-off state."""
    return HandsFreeState()


def enter_mode(state: HandsFreeState, source: str) -> HandsFreeState:
    """Enter the mode — GUI switch, or confirmed voice.

    ``source`` must be exactly ``"gui-switch"`` or
    ``"voice-confirmed"``. ``"voice-confirmed"`` is only ever
    passed by the ``enter_hands_free`` funnel tool after the
    confirm gate approved the arm (Wave 4e, W-04, D-04: the
    owner hears the proposal and says an explicit yes, and the
    arm is announced aloud — never silent). Any other source
    (notably a bare ``"voice"``) refuses whole: the state is
    returned unchanged and ``active`` stays False.
    """
    if source not in ("gui-switch", "voice-confirmed"):
        return state
    state.active = True
    state.entered_via = source
    # A new session starts fresh: the last answer belongs to the
    # previous session, and "say that again" must not repeat it.
    state.last_answer = ""
    state.pending_confirm = None
    return state


def exit_mode(state: HandsFreeState) -> HandsFreeState:
    """Exit the mode. Always works — including by voice, and
    including while a confirm is pending (a pending action is
    dropped, never run). Exiting restores normal Home; the
    GUI applies that on ``active == False``."""
    state.active = False
    state.entered_via = None
    state.pending_confirm = None
    return state


def wake_word_enabled(state: HandsFreeState,
                      wake_model_ready: bool | None = None) -> bool:
    """Is the wake word on? ON by default INSIDE this mode only
    (when the model is on disk); OFF everywhere else.

    ``wake_model_ready`` may be injected (tests, callers that
    already probed); when None it is probed lazily via the
    existing ``core/voice/local_assets.py`` check, guarded —
    a probe failure counts as unavailable, never as on.
    """
    if not state.active:
        return WAKE_DEFAULT_OUTSIDE_MODE
    if wake_model_ready is None:
        wake_model_ready = _probe_wake_model_ready()
    state.wake_available = bool(wake_model_ready)
    return bool(wake_model_ready)


def _probe_wake_model_ready() -> bool:
    """The existing wake-model-on-disk check, guarded."""
    try:
        from .voice.local_assets import wake_model_ready
    except Exception:  # noqa: BLE001 — probe failure = unavailable
        return False
    try:
        return bool(wake_model_ready())
    except Exception:  # noqa: BLE001 — probe failure = unavailable
        return False


def wake_status_line(state: HandsFreeState,
                     wake_model_ready: bool | None = None) -> str:
    """The honest one-line wake status for the mode.

    Inside the mode with the model on disk: listening for
    "Hey VYUK". Inside without it: the honest unavailable
    line (push-to-talk still works). Outside the mode: the
    wake word is off.
    """
    if not state.active:
        return "The wake word is off outside hands-free mode."
    if wake_word_enabled(state, wake_model_ready=wake_model_ready):
        return f'Listening for "{WAKE_PHRASE}".'
    return WAKE_UNAVAILABLE_LINE


def matches_exit_command(text: str) -> bool:
    """An explicit spoken/typed exit phrase, or False."""
    return _normalise(text) in _EXIT_NORM


def matches_repeat_command(text: str):
    """A repeat phrase, or None.

    Returns ``{"repeat": True, "slow": bool}`` — ``slow`` when
    the phrase asks for it slowly — else None.
    """
    norm = _normalise(text)
    if norm in _REPEAT_NORM:
        return {"repeat": True, "slow": ("slow" in norm)}
    return None


def matches_enter_command(text: str) -> bool:
    """A phrase that sounds like arming the mode by voice.

    Recognised so the live voice loop (``try_live_hands_free_turn``)
    can route it to the confirm-gated ``enter_hands_free`` funnel
    tool — matching here never arms anything by itself.
    """
    norm = _normalise(text)
    return norm in _ENTER_NORM


def is_unclear_speech(text: str) -> bool:
    """Unclear speech: empty, filler-only, or no real words.

    Unclear speech is never treated as an intent and never
    guessed at — the caller answers with UNCLEAR_LINE.
    """
    norm = _normalise(text)
    if not norm:
        return True
    words = norm.split()
    if all(w in _FILLER_WORDS for w in words):
        return True
    if not any(re.search(r"[a-z]{2,}", w) for w in words):
        return True
    return False


def record_answer(state: HandsFreeState, text: str) -> None:
    """Remember the last answer spoken in the mode so it can be
    repeated. The answer persists with the mode file (see
    ``save_mode``) so the stateless live loop can repeat it on
    the next turn — it is already-spoken text, never a new
    recording."""
    if isinstance(text, str) and text.strip():
        state.last_answer = text.strip()


def repeat_last_answer(state: HandsFreeState, slow: bool = False):
    """Re-speak the last answer.

    Returns ``{"text": ..., "rate": ...}`` — rate
    SPEAK_RATE_SLOW (0.7) when ``slow`` was asked for, else
    SPEAK_RATE_NORMAL — or ``{"text": NOTHING_TO_REPEAT_LINE,
    "rate": normal}`` when nothing was said yet. Never raises.
    """
    if not state.last_answer:
        return {"text": NOTHING_TO_REPEAT_LINE,
                "rate": SPEAK_RATE_NORMAL}
    return {"text": state.last_answer,
            "rate": SPEAK_RATE_SLOW if slow else SPEAK_RATE_NORMAL}


def begin_voice_confirm(state: HandsFreeState, tool_name: str,
                        plain_summary: str) -> str:
    """Open a confirm-by-voice loop for one effectful action.

    ``plain_summary`` is what VYUK is about to do, in plain
    words ("send a message to Priya saying ..."). The pending
    action is recorded; the returned prompt is what VYUK reads
    out. Nothing runs here — approval comes only from
    ``resolve_voice_confirm`` returning "approved", and the
    caller must still run the action through the existing
    confirm gate (see ``voice_confirm_handler``).
    """
    state.pending_confirm = {
        "tool_name": tool_name,
        "plain_summary": plain_summary,
    }
    return (
        f"I am about to {plain_summary}. "
        "Should I go ahead? Say yes to confirm, or no to cancel."
    )


def resolve_voice_confirm(state: HandsFreeState, transcript: str):
    """Resolve one spoken reply to a pending confirm.

    Returns ``(decision, spoken_line)`` where decision is
    "approved" (explicit yes only), "denied" (explicit no),
    "reask" (unheard / ambiguous — the action does NOT run and
    the pending confirm stays open), or "none" (no confirm was
    pending). An unheard or ambiguous reply never approves.
    """
    pending = state.pending_confirm
    if pending is None:
        return "none", ""
    norm = _normalise(transcript)
    if norm in _YES_WORDS or norm.startswith(("yes ", "yeah ", "go ahead ")):
        state.pending_confirm = None
        return "approved", "Okay, going ahead."
    if norm in _NO_WORDS or norm.startswith(("no ", "nope ", "don't ")):
        state.pending_confirm = None
        return "denied", "Okay, I won't do that."
    # Ambiguous / unheard: do NOT run the action, ask again.
    return "reask", (
        "I didn't catch that — could you say it again? "
        f"Say yes if I should {pending['plain_summary']}, "
        "or no if I shouldn't."
    )


def voice_confirm_handler(speak, listen):
    """Build a confirm-gate handler that confirms by voice.

    ``speak(text)`` reads a prompt aloud; ``listen()`` returns
    the next spoken transcript (or "" when nothing was heard).
    The returned handler fits ``core/confirm_gate.py``'s
    ``register_handler`` contract: it receives
    ``(tool_name, args_summary)``, speaks the plain-words
    prompt, listens, and returns the literal bool ``True``
    only on an explicit spoken yes. Every other outcome —
    no, silence, "maybe", an unheard reply, a ``listen``
    failure — returns ``False`` (a denial). The gate's own
    default-deny still applies on top: a handler that raises
    or times out is denied by the gate itself.

    The handler keeps its own HandsFreeState for the pending
    loop (one confirm at a time); callers that already hold a
    mode state should pass it via ``state`` on
    ``begin_voice_confirm`` instead — this factory is for the
    gate-registration path, where the gate owns the call.

    Phase 18 §2 (D-PROV-3) — THE REAL GAP, fixed here: this
    handler never consulted ``voice_confirm_allowed()``, so a
    spoken "yes" in an unproven session would approve (the
    GUI voice path in gui/window_services_confirm.py already
    checks; this gate-registration path did not). Before an
    "approved" decision becomes a True, the handler now asks
    ``voice_confirm_allowed()``; when False it speaks
    UNPROVEN_VOICE_REFUSAL and returns False — the pending
    confirm is already cleared by resolve_voice_confirm, so
    the user asks again after proving the session. A "no"
    needs no proof and is unaffected.
    """
    local_state = HandsFreeState(active=True)

    def _spoken_yes_allowed() -> bool:
        try:
            from .funnel.tools_gate import voice_confirm_allowed
        except Exception:  # noqa: BLE001 — unreadable: no voice yes
            return False
        try:
            return bool(voice_confirm_allowed())
        except Exception:  # noqa: BLE001 — unreadable: no voice yes
            return False

    def handler(tool_name, args_summary, request_id=None):
        prompt = begin_voice_confirm(
            local_state, tool_name,
            _plain_summary_from_gate(tool_name, args_summary))
        try:
            speak(prompt)
        except Exception:  # noqa: BLE001 — a speak failure denies
            local_state.pending_confirm = None
            return False
        try:
            transcript = listen()
        except Exception:  # noqa: BLE001 — an unheard reply denies
            local_state.pending_confirm = None
            return False
        decision, line = resolve_voice_confirm(local_state, transcript)
        if decision == "approved":
            if not _spoken_yes_allowed():
                try:
                    speak(UNPROVEN_VOICE_REFUSAL)
                except Exception:  # noqa: BLE001 — the denial stands
                    pass
                return False
            return True
        if decision == "denied":
            try:
                speak(line)
            except Exception:  # noqa: BLE001 — denial stands
                pass
            return False
        # Re-ask once, then deny: the gate must never wait on a
        # second unheard reply inside one handler call.
        try:
            speak(line)
            transcript = listen()
        except Exception:  # noqa: BLE001 — an unheard reply denies
            local_state.pending_confirm = None
            return False
        decision, _line = resolve_voice_confirm(local_state, transcript)
        if decision != "approved":
            return False
        if not _spoken_yes_allowed():
            try:
                speak(UNPROVEN_VOICE_REFUSAL)
            except Exception:  # noqa: BLE001 — the denial stands
                pass
            return False
        return True

    return handler


def _plain_summary_from_gate(tool_name, args_summary) -> str:
    """Plain-words summary for the gate's masked args summary.

    The gate hands the handler a short masked summary, never
    raw args; the voice prompt reads it back in plain words
    without inventing detail the summary does not carry.
    """
    summary = str(args_summary or "").strip()
    if summary:
        return f"do {tool_name} ({summary})"
    return f"do {tool_name}"


def handle_spoken_turn(state: HandsFreeState, transcript: str):
    """Route one spoken transcript while the mode is on.

    Returns ``(kind, payload)`` — the live voice loop acts on
    the kind, the engine never executes anything itself:

    - ("exit", line): an exit phrase — disarm, restore Home.
    - ("already_on", line): an arming phrase while the mode is
      already on — nothing changes; the arm itself is handled
      by the ``enter_hands_free`` funnel tool when the mode is
      off (Wave 4e, W-04, D-04: confirm-gated, announced aloud).
    - ("repeat", {"text", "rate"}): re-speak the last answer.
    - ("confirm", (decision, line)): a reply to a pending
      confirm — "approved" is the ONLY decision that lets the
      caller run the action, and only through the confirm gate.
    - ("unclear", UNCLEAR_LINE): unclear speech — re-ask, never
      a guessed action.
    - ("fall_through", None): anything else — the normal voice
      path handles it unchanged (the mode adds no new intents).

    When the mode is off, every transcript falls through: the
    mode owns nothing outside itself.
    """
    if not state.active:
        return "fall_through", None
    if matches_exit_command(transcript):
        exit_mode(state)
        return "exit", (
            "Hands-free mode is off. Back to the normal Home screen."
        )
    if matches_enter_command(transcript):
        return "already_on", HANDS_FREE_ALREADY_ON_LINE
    if state.pending_confirm is not None:
        decision, line = resolve_voice_confirm(state, transcript)
        return "confirm", (decision, line)
    repeat = matches_repeat_command(transcript)
    if repeat is not None:
        return "repeat", repeat_last_answer(state, slow=repeat["slow"])
    if is_unclear_speech(transcript):
        return "unclear", UNCLEAR_LINE
    return "fall_through", None


def hands_free_surface() -> dict:
    """The simplified Home surface spec for the mode.

    Large text, high contrast, the essential few buttons, and
    the visible mode badge. A spec, not widgets — the GUI
    panel (``gui/hands_free_widget.py``) renders it. Every
    button names the existing path it routes to; none of them
    is a new capability.
    """
    return {
        "mode": "hands-free",
        "badge_text": MODE_BADGE_TEXT,
        "font_pt": LARGE_FONT_PT,
        "button_min_height_px": BUTTON_MIN_HEIGHT_PX,
        "background": HIGH_CONTRAST_BG,
        "text": HIGH_CONTRAST_TEXT,
        "accent": HIGH_CONTRAST_ACCENT,
        "buttons": [
            {"id": bid, "label": label, "routes_to": routes_to}
            for bid, label, routes_to in HANDS_FREE_BUTTONS
        ],
    }


def hands_free_surface_description() -> dict:
    """Describe the simplified surface with the accessibility
    descriptors — descriptors-only, read-only.

    Builds a caller-supplied snapshot of the mode's buttons
    and passes it to ``core/accessibility.describe_window``.
    The descriptor describes; it never acts, never labels
    the user, and never reads a live screen. A snapshot
    flagged live would refuse whole inside the descriptor.
    """
    from .accessibility import describe_window

    snapshot = {
        "controls": [
            {"name": label, "role": "Button"}
            for _bid, label, _routes in HANDS_FREE_BUTTONS
        ],
    }
    return describe_window(snapshot)


def mode_file_path():
    """Where the mode setting lives: one local JSON file under
    DATA_DIR. Lazy import so importing this module stays cheap.
    """
    from .config import DATA_DIR

    return DATA_DIR / MODE_FILE_NAME


def save_mode(state: HandsFreeState, path=None) -> bool:
    """Persist the mode setting locally. Never raises — a
    failed save returns False and the in-memory state stands."""
    target = path if path is not None else mode_file_path()
    target = Path(target)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            # Wave 4e (W-04): entered_via is persisted too, so a
            # restore never misreports a voice-confirmed arm as
            # a GUI-switch arm. Old files lack the key and read
            # back as "gui-switch" (see load_mode).
            # Wave 4e (W-05): last_answer is persisted too — the
            # live voice loop loads the mode fresh every turn, so
            # a memory-only last answer could never be repeated.
            json.dump({"hands_free": bool(state.active),
                       "entered_via": state.entered_via,
                       "last_answer": state.last_answer}, fh)
        return True
    except Exception:  # noqa: BLE001 — persistence never breaks the mode
        return False


def load_mode(path=None) -> HandsFreeState:
    """Load the persisted mode setting. Missing / corrupt /
    unreadable file → mode off. Never raises."""
    state = HandsFreeState()
    target = path if path is not None else mode_file_path()
    target = Path(target)
    try:
        with open(target, encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception:  # noqa: BLE001 — unreadable setting = mode off
        return state
    if isinstance(data, dict) and data.get("hands_free") is True:
        # Restoring a setting the user chose earlier. Old files
        # carry no entered_via key and read back as "gui-switch"
        # (the only arming path that existed when they were
        # written); a voice-confirmed arm persists its own key.
        state.active = True
        entered = data.get("entered_via")
        state.entered_via = (
            entered if entered in ("gui-switch", "voice-confirmed")
            else "gui-switch")
        state.last_answer = str(data.get("last_answer") or "")
    return state


def try_live_hands_free_turn(text: str):
    """The live voice-turn matcher (Wave 4e, W-04/W-05).

    Returns ``(consumed, message)``. Voice-only: it requires an
    active voice turn (``voice_origin.voice_turn_active``), so a
    typed "go hands-free" falls through to the model unchanged.
    Inside a voice turn:

    * mode off + an arming phrase ("go hands-free", ...) executes
      the funnel tool ``enter_hands_free`` — confirm-gated, so
      the owner hears the proposal and says an explicit yes
      first, and the tool's result is the audible announcement
      that the mode is on (D-04: never silent);
    * mode on: exit / repeat / confirm-reply / unclear turns are
      handled by :func:`handle_spoken_turn` against the persisted
      state and consumed with its line (the exit also persists
      the disarm); anything else falls through to the normal turn.
      Every consumed line is recorded as the last answer and the
      state is persisted, so the next turn's "say that again"
      can repeat it — the loop is stateless across turns, so the
      file is the only memory it has.

    Anything else returns ``(False, None)`` and the caller sends
    the turn normally. Never raises: a failure here falls through
    to the normal turn, never breaks it.
    """
    try:
        from .voice_origin import voice_turn_active
        if not voice_turn_active():
            return False, None
    except Exception:  # noqa: BLE001 — no voice context, no match
        return False, None
    try:
        state = load_mode()
        if not state.active:
            if not matches_enter_command(text):
                return False, None
            from .funnel.tools_registry import tools as _tools
            result = _tools.execute("enter_hands_free", {})
            message = str(result.get("result")
                          or result.get("message") or "")
            # The announcement becomes the last answer, so "say
            # that again" right after arming repeats it — but
            # only when the arm actually landed (a refused
            # confirmation records nothing).
            armed = load_mode()
            if armed.active:
                record_answer(armed, message)
                save_mode(armed)
            return True, message
        kind, payload = handle_spoken_turn(state, text)
        if kind == "fall_through":
            return False, None
        if kind == "repeat":
            line = str(payload.get("text") or "")
        elif kind == "confirm":
            line = str(payload[1])
        else:
            line = str(payload)
        record_answer(state, line)
        save_mode(state)
        return True, line
    except Exception:  # noqa: BLE001 — fall through to the turn
        return False, None
