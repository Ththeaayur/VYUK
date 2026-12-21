"""Phase 19 item 3 — voice-first setup bootstrap.

The people who need voice control most cannot use a mouse to set it
up — and today setup needs one: every onboarding page is a Qt widget
navigated by click, with no voice hook anywhere in
``gui/onboarding_flow.py`` / ``gui/onboarding_pages.py``. This module
is the voice-navigation layer over the EXISTING stage machine: the
same stages, the same gates, the same order — the voice layer asks
the current page's question aloud and advances on a spoken answer.

Stages (``gui/firstrun_g.py`` FIRST_RUN_STAGES): interaction -> brain
-> permissions -> first_mission. The spoken forms below follow the
same order as the first-run prompts (mic, name, language, brain
choice, Google sign-in) and the existing stage persistence
(``FirstRunProgress`` — per-stage open/done/skipped, resumable).

Design (plan §3c):
  D1 voice setup mode: on first launch the app speaks the first
     question and listens. No mouse input is required at any step.
  D2 one question at a time, spoken + shown. The visual page stays
     — a sighted helper can see what is happening — but it is never
     REQUIRED. Every page answers to "yes", "no", "next", "go back",
     "repeat that", "skip".
  D3 steps that cannot be voiced are NAMED, not faked: Google sign-in
     happens in the browser — the app speaks the steps and waits for
     a spoken "done" (or the existing ``_cloud_auth_ready`` gate).
     If the user cannot do the browser step alone, the app says so
     plainly and offers local-only setup instead.
  D4 escape hatches, always spoken: "repeat that", "go back",
     "skip this step", "stop setup, I'll come back later" (state is
     saved per stage, so setup resumes where it stopped).
  D5 first wow by voice: the guided first task on Home is the last
     setup step; setup is not done until the first wow lands.
  D6 installer handoff: the installer finish page carries one line
     and auto-launches into voice setup mode (see installer/vyuk.iss).

Honest limits (plan §3g): the installer itself cannot be voice-driven
(VYUK is not running yet) — the bootstrap starts at first launch. A
user with no working mic and no mouse cannot set up by voice either:
the fallback is a helper, and the app must say that in one sentence
instead of failing silently. Windows' own permission prompts (UAC)
cannot be clicked by voice — never by design.

This module is pure (no Qt): the GUI wires it to the stage machine
and the voice loop; headless tests prove the spoken forms, the answer
parsing, and the stage advance.
"""

from __future__ import annotations

import os
import sys

STAGES = ("interaction", "brain", "permissions", "first_mission")

# Wave 4c (W-74): which onboarding dialog step each voice stage
# shows. The voice driver speaks the stage's question; the dialog
# shows the matching page so a sighted helper sees the same step.
# The mapping is the driver's, not the dialog's — the dialog's own
# page order is unchanged, and W-23 (Wave 4e) reuses this seam
# instead of inventing a second mapping.
STAGE_DIALOG_STEPS = {
    "interaction": "hello",
    "brain": "signin",
    "permissions": "voice",
    "first_mission": "first_task",
}

# The spoken form of each stage: one question, the options spoken
# aloud. Short sentences — a setup question is not a paragraph.
SPOKEN_FORMS = {
    "interaction": {
        "question": ("Hi, I'm VYUK. I'll set you up by voice — you "
                     "don't need the mouse. Can you hear me? Say yes."),
        "options": ("yes", "no"),
        "help": ("Say yes if you can hear me, or no if you can't. "
                 "Say 'repeat that' to hear this again."),
    },
    "brain": {
        "question": ("How should I think — on this PC only, or with "
                     "Google's cloud brain too? Say 'local only' for "
                     "this PC, or 'cloud' for Google."),
        "options": ("local only", "cloud", "both"),
        "help": ("Local only works offline and sends nothing to a "
                 "cloud. Cloud needs a Google sign-in in your browser."),
    },
    "permissions": {
        "question": ("I need permission to hear your microphone. "
                     "Say yes to always allow it — you can turn it "
                     "off any time in Settings. Or say 'skip' "
                     "to decide later. Anything else, like your "
                     "screen or files, I will ask about separately "
                     "when you first ask me to use it."),
        "options": ("yes", "no", "skip"),
        "help": ("Say yes to always allow the microphone — "
                 "Settings can turn it off again — "
                 "or skip to decide later. I won't listen "
                 "until you ask me to."),
    },
    "first_mission": {
        "question": ("Let's try your first task. Say 'what can I say' "
                     "to hear what I can do, or say a task — for "
                     "example, 'what's on my calendar today'."),
        "options": ("what can I say", "a task"),
        "help": ("Say 'what can I say' and I'll list a few things to "
                 "try, or just say the task you want."),
    },
}

# Steps that cannot be voiced, named up front (D3). The spoken text
# is what the app says when it reaches one; the wait is for the
# spoken "done" or the existing gate firing.
UNVOICEABLE_STEPS = {
    "google_sign_in": {
        "say": ("Your browser just opened. Sign in with Google, then "
                "come back here and say 'done'. If you can't do that "
                "step alone, say 'skip sign-in' and I'll work offline "
                "— you can sign in later."),
        "wait_for": ("done", "skip sign-in"),
    },
    "browser_extension": {
        "say": ("Your browser is asking to install the VYUK extension. "
                "Say 'done' when you've allowed it, or 'skip' to do it "
                "later — I'll still work, just not inside the browser."),
        "wait_for": ("done", "skip"),
    },
    "windows_permission": {
        "say": ("Windows itself is asking a question on screen — I "
                "can't answer those by voice. Ask someone to click it, "
                "or say 'skip' and I'll carry on without it."),
        "wait_for": ("done", "skip"),
    },
}

# The installer finish-page line (D6): spoken by the app on first
# launch, written on the installer's finish page.
INSTALLER_FINISH_LINE = (
    "VYUK is installed — it will talk you through setup when it opens."
)

# Answers the voice layer understands, anywhere in setup (D2/D4).
NAVIGATION_ANSWERS = ("yes", "no", "next", "go back", "repeat that",
                      "skip", "skip this step", "stop setup",
                      "stop setup, i'll come back later", "done",
                      "skip sign-in", "local only", "cloud", "both")


def spoken_form(stage: str) -> dict:
    """The spoken form of a stage. Raises KeyError on an unknown
    stage — a stage with no spoken form is a bug, not a silent page."""
    return SPOKEN_FORMS[stage]


def parse_setup_answer(utterance: str) -> str:
    """Map a spoken answer to an action: "yes" / "no" / "next" /
    "back" / "repeat" / "skip" / "stop" / "done" / "local" / "cloud" /
    "both" / "task:<words>" / "unknown". Never raises; an unheard
    answer is "unknown", and the caller re-asks."""
    if not isinstance(utterance, str):
        return "unknown"
    text = "".join(
        ch for ch in utterance
        if ch.isprintable()
        and ch not in "\u202a\u202b\u202c\u202d\u202e"
                      "\u2066\u2067\u2068\u2069\u200e\u200f"
                      "\u200b\u200c\u200d\ufeff")
    text = text.strip().lower().replace("\u2019", "'")
    text = text.strip("\"\u201c\u201d")
    text = " ".join(text.replace("-", " ").split())
    text = text.strip(" .!?")
    while text.startswith("please "):
        text = text[len("please "):].strip(" .!?")
    while text.endswith(" please"):
        text = text[:-len(" please")].strip(" .!?")
    while text.endswith(" thanks") or text.endswith(" thank you"):
        text = text.rsplit(" thank", 1)[0].strip(" .!?")
    while text.endswith(" please"):
        text = text[:-len(" please")].strip(" .!?")
    if not text:
        return "unknown"
    if text.startswith(("don't ", "do not ", "never ")) \
            or (text.startswith("not ") and text != "not now"):
        return "unknown"
    if text in ("stop setup", "stop setup, i'll come back later",
                "stop setup, i will come back later", "stop",
                "cancel", "cancel that", "cancel setup",
                "stop setup now", "quit setup", "exit setup",
                "pause setup", "stop for now", "come back later"):
        return "stop"
    if text in ("go back", "back"):
        return "back"
    if text in ("repeat that", "repeat", "say that again"):
        return "repeat"
    if text in ("skip", "skip this step", "skip sign in",
                "skip it", "skip this"):
        return "skip"
    if text in ("done", "finished", "i'm done", "i am done"):
        return "done"
    if text in ("local only", "local", "this pc only",
                "on this pc", "offline"):
        return "local"
    if text in ("cloud", "google", "cloud brain",
                "google cloud"):
        return "cloud"
    if text == "both":
        return "both"
    if text in ("always allow", "always allow microphone",
                "always allow the microphone"):
        return "always"
    if text in ("allow once", "allow microphone once",
                "allow the microphone once", "just this once"):
        return "allow_once"
    if text in ("yes", "yeah", "yep", "ok", "okay", "sure",
                "yeah sure", "yes please", "allow",
                "allow microphone", "allow the microphone"):
        return "yes"
    if text in ("no", "nope", "not now", "no thanks",
                "no thank you"):
        return "no"
    if text in ("next", "continue", "go on"):
        return "next"
    if text in ("what can i say", "what can you do"):
        return "task:what can i say"
    return f"task:{text}"


def next_stage(current: str, action: str) -> str | None:
    """Advance the stage machine on a voice action. Returns the next
    stage, the same stage (for "repeat"), or None when setup ends
    ("stop" — state is saved per stage, so it resumes here).

    "yes"/"next"/"done"/"local"/"cloud"/"both" advance; "no" on the
    interaction stage means "I can't hear you" and stays (the caller
    offers the helper fallback); "skip" marks the stage skipped and
    advances; "back" goes to the previous stage."""
    if current not in STAGES:
        raise KeyError(f"unknown setup stage: {current!r}")
    idx = STAGES.index(current)
    if action == "stop":
        return None
    if action == "repeat":
        return current
    if action == "back":
        return STAGES[idx - 1] if idx > 0 else current
    if action == "no" and current == "interaction":
        return current  # can't hear VYUK: stay, offer the helper path
    if not isinstance(action, str):
        return current
    if action in ("yes", "next", "done", "skip", "local", "cloud",
                  "both", "always", "allow_once") or (
                      action.startswith("task:")
                              and action[5:].strip()):
        return STAGES[idx + 1] if idx + 1 < len(STAGES) else None
    return current


def normalize_states(states) -> dict:
    """Stage states in the driver's legacy keys, from either the
    legacy keys or the dialog's step ids (hello/signin/voice/
    first_task — what FirstRunProgress.summary() actually returns
    for a first-run dialog). Unknown keys are dropped and any
    value that is not done/skipped reads as open, so a corrupt
    record re-asks instead of silently completing a stage."""
    out = {name: "open" for name in STAGES}
    if not isinstance(states, dict):
        return out
    step_to_stage = {step: stage
                     for stage, step in STAGE_DIALOG_STEPS.items()}
    rank = {"open": 0, "skipped": 1, "done": 2}
    seen = {}
    for name, value in states.items():
        stage = name if name in out else step_to_stage.get(name)
        if stage is None:
            continue
        cleaned = value.strip().lower() \
            if isinstance(value, str) else "open"
        if cleaned not in rank:
            cleaned = "open"
        if stage not in seen or rank[cleaned] < rank[seen[stage]]:
            seen[stage] = cleaned
    out.update(seen)
    return out


def resume_stage(states: dict) -> str | None:
    """Where setup resumes: the first stage that is not done/skipped.
    ``states`` maps stage -> "open"/"done"/"skipped" (FirstRunProgress
    shape, either key set — see normalize_states). None when every
    stage is done or skipped."""
    normalized = normalize_states(states)
    for stage in STAGES:
        if normalized[stage] == "open":
            return stage
    return None


def unvoiceable_say(step: str) -> str:
    """The spoken text for a step that cannot be voiced (D3)."""
    return UNVOICEABLE_STEPS[step]["say"]


# ----------------------------------------------------------------------
# Wave 4c (W-74) — the voice setup mode: flag + driver.
#
# The installer promises "voice setup mode" (installer/vyuk.iss
# [Run] --voice-setup) and main.py translates the flag into the
# VYUK_VOICE_SETUP env var before Qt is imported. The GUI reads
# it in _run_onboarding and starts the driver below; the driver
# is the reusable seam W-23 (Wave 4e) invokes — it does NOT
# rewrite onboarding, it only drives the existing stage machine
# by voice. Pure: no Qt, no voice loop — the GUI supplies the
# three callbacks (speak / show_stage / on_finish) and the
# listen loop feeds utterances to answer().
# ----------------------------------------------------------------------

def voice_setup_requested(argv=None, environ=None) -> bool:
    """True when the app was launched into voice setup mode: the
    --voice-setup flag, or the VYUK_VOICE_SETUP env var main.py
    sets from it. Both forms exist so the flag survives the
    process boundary (installer -> exe) and the env var survives
    a programmatic launch; either one alone is enough. Pure —
    argv/environ are injectable for tests."""
    raw_args = argv if argv is not None else sys.argv[1:]
    if isinstance(raw_args, str):
        args = [raw_args]
    else:
        try:
            args = list(raw_args)
        except Exception:
            args = []
    if "--voice-setup" in args:
        return True
    env = environ if environ is not None else os.environ
    try:
        value = env.get("VYUK_VOICE_SETUP", "")
    except Exception:
        return False
    if value is True:
        return True
    return str(value).strip().lower() in ("1", "true", "yes", "on")


def first_launch_voice_setup(stage_states, *,
                             voice_requested=False) -> bool:
    """Should this first launch start voice setup? (Wave 4e, W-23.)

    True when voice setup was explicitly requested (the
    --voice-setup flag / VYUK_VOICE_SETUP env, read by
    ``voice_setup_requested``) OR when the first run has never
    started — every stage still "open". ``stage_states`` is the
    FirstRunProgress summary (stage -> "open"/"done"/"skipped");
    a missing stage reads as open, so a fresh install (no
    progress ever written) starts by voice. A first run that was
    already begun reads False: the owner started the silent
    wizard once, so a later launch does not re-enter voice
    unasked — the wizard stands, and a voice-requested launch
    still resumes it (the driver takes the stored states).
    Pure — no Qt, no dialog.
    """
    if voice_requested is True:
        return True
    states = normalize_states(stage_states)
    return all(states[name] == "open" for name in STAGES)


# The helper fallback, spoken when "no" answers the interaction
# stage — the user cannot hear VYUK, so the driver stays on the
# stage (next_stage does the same) and says this instead of
# advancing into a setup nobody can hear.
_NO_HEAR_LINE = (
    "If you can't hear me, ask someone nearby to help, or check "
    "your speakers are on. Say 'repeat that' to hear me again, "
    "or 'stop setup' to come back later.")


class VoiceSetupDriver:
    """The voice setup state machine (W-74). One driver per
    onboarding run; the GUI creates it, starts it, and feeds it
    utterances from the listen loop.

    Callbacks (all supplied by the GUI, all synchronous):
      speak(text) — say the text aloud (and show it, if the GUI
        wants the words on screen too).
      show_stage(stage) — show the dialog page for the stage
        (STAGE_DIALOG_STEPS maps stage -> dialog step).
      on_cloud() — the user chose the cloud brain: open the
        Google sign-in flow in the browser. Optional; None
        means the dialog's own sign-in button is the way in.
      on_finish(states) — setup ended (finished or stopped):
        states maps stage -> "open"/"done"/"skipped", the
        FirstRunProgress shape, so the dialog can mark the
        finished steps done and accept.

    The driver never touches Qt, the voice loop, or the dialog
    directly — W-23 wires the listen loop to answer(); this
    module only decides what to say next."""

    def __init__(self, *, speak, show_stage, on_finish, on_cloud=None):
        self._speak = speak
        self._show_stage = show_stage
        self._on_finish = on_finish
        self._on_cloud = on_cloud
        self.stage: str | None = None
        self.states: dict[str, str] = {name: "open" for name in STAGES}
        self.waiting: str | None = None  # unvoiceable step, if any
        self.brain_choice: str | None = None
        self.mic_allowed = False
        self.mic_choice: str | None = None
        self.first_task: str | None = None
        self._finished = False

    @property
    def active(self) -> bool:
        """True while setup is running (a stage is current)."""
        return self.stage is not None

    def start(self, states: dict | None = None) -> None:
        """Begin (or resume) voice setup: the first stage that is
        not done/skipped, its page shown and its question spoken.
        A run with nothing open finishes at once."""
        if self.stage is not None:
            return
        self._finished = False
        self.waiting = None
        self.brain_choice = None
        self.mic_allowed = False
        self.mic_choice = None
        self.first_task = None
        self.states = normalize_states(states) if states else {
            name: "open" for name in STAGES}
        self.stage = resume_stage(self.states)
        if self.stage is None:
            self._finish()
            return
        self._show(self.stage)
        self._say(spoken_form(self.stage)["question"])

    def _say(self, text) -> None:
        try:
            self._speak(text)
        except Exception:
            pass

    def _show(self, stage) -> None:
        try:
            self._show_stage(stage)
        except Exception:
            pass

    def answer(self, utterance: str) -> None:
        """Feed one spoken answer in. Never raises; an unheard
        answer re-asks the current question."""
        if self.stage is None:
            return
        action = parse_setup_answer(utterance)
        if self.waiting is not None:
            self._answer_waiting(action)
            return
        if action == "stop":
            self._finish()
            return
        if action == "repeat":
            self._ask_current()
            return
        if action == "back":
            nxt = next_stage(self.stage, "back")
            self._move_to(nxt)
            return
        if action == "no" and self.stage == "interaction":
            # Cannot hear VYUK: stay on the stage and offer the
            # helper path (next_stage stays too — the line here
            # is the driver's half of that decision).
            self._say(_NO_HEAR_LINE)
            return
        if action == "unknown":
            self._say(spoken_form(self.stage)["help"])
            self._ask_current()
            return
        if action in ("local", "both", "cloud") \
                and self.stage != "brain":
            self._say(spoken_form(self.stage)["help"])
            self._ask_current()
            return
        if action in ("always", "allow_once") \
                and self.stage != "permissions":
            self._say(spoken_form(self.stage)["help"])
            self._ask_current()
            return
        if self.stage == "brain" and action in (
                "yes", "next", "done", "no"):
            self._say(spoken_form(self.stage)["help"])
            self._ask_current()
            return
        if self.stage == "permissions" and action in (
                "next", "done"):
            self._say(spoken_form(self.stage)["help"])
            self._ask_current()
            return
        if self.stage == "first_mission" and action in (
                "yes", "next", "done", "no"):
            self._say(spoken_form(self.stage)["help"])
            self._ask_current()
            return
        if action == "cloud" and self.stage == "brain":
            self.brain_choice = "cloud"
            self._start_cloud_wait()
            return
        if action in ("local", "both") and self.stage == "brain":
            self.brain_choice = action
        if action in ("yes", "always", "allow_once") \
                and self.stage == "permissions":
            self.mic_allowed = True
            self.mic_choice = "allow_once" \
                if action == "allow_once" else "always"
        if action.startswith("task:"):
            if self.stage == "first_mission":
                task = " ".join(action[5:].split())
                if task in ("um", "uh", "er", "hmm", "help",
                            "what", "hello", "hi", "hey",
                            "never mind", "whatever"):
                    self._say(spoken_form(self.stage)["help"])
                    self._ask_current()
                    return
                self.first_task = task[:200]
                self.states[self.stage] = "done"
                self._advance()
            else:
                self._say(spoken_form(self.stage)["help"])
                self._ask_current()
            return
        if action == "skip" or (
                action == "no" and self.stage == "permissions"):
            self.states[self.stage] = "skipped"
            if self.stage == "brain":
                self.brain_choice = None
            if self.stage == "permissions":
                self.mic_allowed = False
                self.mic_choice = None
            action = "skip"
        elif action in ("yes", "next", "done", "local", "both",
                        "always", "allow_once"):
            self.states[self.stage] = "done"
        else:
            self._ask_current()
            return
        self._advance()

    def _advance(self) -> None:
        idx = STAGES.index(self.stage)
        for stage in STAGES[idx + 1:]:
            if self.states[stage] == "open":
                self._move_to(stage)
                return
        self._move_to(None)

    def _answer_waiting(self, action: str) -> None:
        """An answer while the driver waits on an unvoiceable
        step (today only google_sign_in). "done" marks the brain
        stage done and advances; "skip" marks it skipped and
        advances; "repeat" re-says the step; "stop" ends setup;
        anything else re-says the step (the wait is for done or
        skip, and the driver says so)."""
        if action == "stop":
            self._finish()
            return
        if action == "back":
            self.waiting = None
            self.brain_choice = None
            self._ask_current()
            return
        if action == "repeat":
            self._say(unvoiceable_say(self.waiting))
            return
        if action == "done":
            self.states[self.stage] = "done"
            self.waiting = None
            self._advance()
            return
        if action == "local":
            self.states[self.stage] = "done"
            self.waiting = None
            self.brain_choice = "local"
            self._advance()
            return
        if action in ("skip", "no"):
            self.states[self.stage] = "skipped"
            self.waiting = None
            if self.stage == "brain":
                self.brain_choice = "both"
            self._advance()
            return
        self._say(unvoiceable_say(self.waiting))

    def _start_cloud_wait(self) -> None:
        """The user chose the cloud brain: open the sign-in flow,
        speak the unvoiceable step, and wait for "done" or
        "skip sign-in". The brain stage is NOT marked done yet —
        it completes only when the sign-in is done or skipped."""
        opened = False
        if self._on_cloud is not None:
            try:
                opened = self._on_cloud() is not False
            except Exception:
                opened = False
        self.waiting = "google_sign_in"
        if opened:
            self._say(unvoiceable_say("google_sign_in"))
        else:
            self._say(
                "I could not open the Google sign-in for you. "
                "Use the sign-in button on screen if you can, "
                "then say 'done'. Or say 'skip sign-in' and "
                "I'll work offline — you can sign in later.")

    def _ask_current(self) -> None:
        """Re-speak the current stage's question."""
        if self.stage is not None:
            self._say(spoken_form(self.stage)["question"])

    def _move_to(self, stage: str | None) -> None:
        """Move to the next stage (None = setup finished)."""
        self.stage = stage
        if stage is None:
            self._finish()
            return
        self._show(stage)
        self._say(spoken_form(stage)["question"])

    def _finish(self) -> None:
        """End the run: stage None, states handed to the GUI."""
        if self._finished:
            return
        self._finished = True
        self.stage = None
        self.waiting = None
        try:
            self._on_finish(dict(self.states))
        except Exception:
            pass
