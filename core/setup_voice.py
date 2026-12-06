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

STAGES = ("interaction", "brain", "permissions", "first_mission")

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
        "question": ("I need permission to hear your microphone, see "
                     "your screen when you ask, and read files you "
                     "point me at. Is that OK? Say yes, or say 'skip' "
                     "to decide later."),
        "options": ("yes", "no", "skip"),
        "help": ("Say yes to allow the microphone, screen and files, "
                 "or skip to decide later. I won't read anything "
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
    text = (utterance or "").strip().lower()
    if not text:
        return "unknown"
    if text in ("stop setup", "stop setup, i'll come back later",
                "stop setup, i will come back later"):
        return "stop"
    if text in ("go back", "back"):
        return "back"
    if text in ("repeat that", "repeat", "say that again"):
        return "repeat"
    if text in ("skip", "skip this step", "skip sign-in"):
        return "skip"
    if text in ("done", "finished", "i'm done", "i am done"):
        return "done"
    if text in ("local only", "local", "this pc only"):
        return "local"
    if text in ("cloud", "google"):
        return "cloud"
    if text == "both":
        return "both"
    if text in ("yes", "yeah", "yep", "ok", "okay", "sure"):
        return "yes"
    if text in ("no", "nope", "not now"):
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
    if action in ("yes", "next", "done", "skip", "local", "cloud",
                  "both") or action.startswith("task:"):
        return STAGES[idx + 1] if idx + 1 < len(STAGES) else None
    return current


def resume_stage(states: dict) -> str | None:
    """Where setup resumes: the first stage that is not done/skipped.
    ``states`` maps stage -> "open"/"done"/"skipped" (FirstRunProgress
    shape). None when every stage is done or skipped."""
    for stage in STAGES:
        if states.get(stage, "open") == "open":
            return stage
    return None


def unvoiceable_say(step: str) -> str:
    """The spoken text for a step that cannot be voiced (D3)."""
    return UNVOICEABLE_STEPS[step]["say"]
