"""Phase 19 item 6 — discoverability: the "what can I say?" coach.

934 tools, and a new user knows five commands. The catalog is a list
to browse, not a coach: it does not know what the user is doing, does
not suggest the next command, and is not reachable by voice. This
module is the coach: a voice command, a help surface's data, and
contextual suggestions.

The coach needs *task-shaped* examples ("To send a WhatsApp message,
say…"), not tool descriptions written for the model. The curated set
below is data (a list the owner can edit), not code — 30 tasks at
launch covering the daily essentials first. Every example is a real
command; the owner field-checks each one before it counts as real.
A coach cannot make 934 tools discoverable — it makes the *common*
tasks discoverable, and keeping the set current is a per-phase habit
(one line in each future phase plan: "update the coach examples").

Rules (plan §6c):
  D1 "What can I say?" / "What can you do?" / "How do I…?" are
     first-class voice commands, answered IN CONTEXT: context comes
     from the foreground window / current surface (the same
     foreground info ``capture_guard.foreground_info()`` already
     reads) — never from a screenshot.
  D4 after a completed task, VYUK may offer ONE follow-on — only
     when there is an obvious next step, never a tip of the day,
     never on every turn. "Stop suggesting" stops it (a stored
     preference, honoured everywhere).
  D5 the coach never suggests a tool that is not available in the
     current state (signed-out, offline, local-only) — it reads the
     same capability shape as the installer plan §3. Suggesting
     "read my email" while signed out is a lie.

Cost: the coach is a local lookup — <= 1 s when invoked, 0 ms on
turns where it is not invoked. No cloud call, ever.
"""

from __future__ import annotations

import re

# One entry: the task (what the user wants), the example utterance
# (exactly what to say), what happens, the context it belongs to,
# and what it needs. ``needs`` is the availability filter (D5):
# "local" works always; "online" needs an internet connection;
# "google" needs a Google sign-in and an internet connection;
# "phone" needs the paired phone / Phone Link.
EXAMPLES = (
    {"task": "Send a WhatsApp message", "say": "Send a WhatsApp message to Ana saying I'll be ten minutes late",
     "happens": "VYUK shows the exact text for approval, then sends it in your WhatsApp Web chat and checks it landed",
     "context": "home", "needs": "online"},
    {"task": "Check my calendar", "say": "What's on my calendar today?",
     "happens": "VYUK reads today's events aloud", "context": "home", "needs": "google"},
    {"task": "Add a calendar event", "say": "Add a meeting with Priya tomorrow at 3pm",
     "happens": "VYUK confirms the details by voice, then adds the event", "context": "home", "needs": "google"},
    {"task": "Send an email", "say": "Send an email to Sam about the budget",
     "happens": "VYUK drafts it and asks for approval before sending", "context": "home", "needs": "google"},
    {"task": "Set a timer", "say": "Set a timer for ten minutes",
     "happens": "VYUK starts the timer and tells you when it rings", "context": "home", "needs": "local"},
    {"task": "Remind me", "say": "Remind me to call Mum at 6pm",
     "happens": "VYUK sets the reminder and says it at the time", "context": "home", "needs": "local"},
    {"task": "Analyse a file", "say": "Ask my files: summarise the report in Downloads",
     "happens": "VYUK answers from the folders you chose to index, quoting the matched passages; an unindexed folder is named with how to index it", "context": "files", "needs": "local"},
    {"task": "Find something in my files", "say": "Find the invoice from March in my files",
     "happens": "VYUK searches your files and shows the matches", "context": "files", "needs": "local"},
    {"task": "Research a topic", "say": "Research electric bikes and write it up",
     "happens": "VYUK collects web, PDF and file sources and writes a sourced document", "context": "home", "needs": "online"},
    {"task": "Build a spreadsheet", "say": "Build me a monthly budget in Excel",
     "happens": "VYUK writes the workbook with formulas and a chart, re-reads it, and says plainly when no calc engine is installed to prove the totals", "context": "spreadsheet", "needs": "local"},
    {"task": "Fix a bug in code", "say": "Fix the bug in my project",
     "happens": "VYUK reproduces the failing test, fixes it minimally, and proves it green", "context": "code", "needs": "local"},
    {"task": "Build an app", "say": "Make me a small game and run it",
     "happens": "VYUK writes the code, runs it, and shows it to you", "context": "code", "needs": "local"},
    {"task": "Compare hotels online", "say": "Search the web for hotels in Pune for Friday",
     "happens": "VYUK searches and compares options online; booking and paying stay with you on the site - VYUK never pays", "context": "home", "needs": "online"},
    {"task": "Call someone", "say": "Call Mum on my phone",
     "happens": "VYUK asks you to confirm, then dials through Phone Link; you speak once it connects", "context": "home", "needs": "phone"},
    {"task": "Take a note", "say": "Note this down: buy milk on the way home",
     "happens": "VYUK saves the note and can read it back later", "context": "home", "needs": "local"},
    {"task": "Open an app", "say": "Open Chrome",
     "happens": "VYUK launches the app", "context": "home", "needs": "local"},
    {"task": "Click something on screen", "say": "Click the Settings button",
     "happens": "VYUK finds the control and clicks it", "context": "home", "needs": "local"},
    {"task": "What is on my screen?", "say": "What is on my screen?",
     "happens": "VYUK reads the window in front of you aloud; a sensitive window is refused before capture", "context": "home", "needs": "local"},
    {"task": "Control music", "say": "Play some focus music",
     "happens": "VYUK starts playback and says honestly whether it confirmed sound", "context": "home", "needs": "online"},
    {"task": "Check the weather", "say": "What's the weather tomorrow?",
     "happens": "VYUK reads the forecast", "context": "home", "needs": "online"},
    {"task": "Check my battery", "say": "How much battery is left?",
     "happens": "VYUK reads the charge level and whether the PC is plugged in", "context": "home", "needs": "local"},
    {"task": "Work on a document", "say": "Open my budget spreadsheet",
     "happens": "VYUK opens the file in Excel", "context": "spreadsheet", "needs": "local"},
    {"task": "Find a spreadsheet", "say": "Find my budget spreadsheet in my files",
     "happens": "VYUK searches your files and shows the matches", "context": "spreadsheet", "needs": "local"},
    {"task": "Read a PDF", "say": "Ask my files: what does the contract say about payment terms?",
     "happens": "VYUK answers from the indexed copy, quoting the matched passages; an unindexed folder is named with how to index it", "context": "files", "needs": "local"},
    {"task": "Search the web", "say": "Search the web for the best noise-cancelling headphones",
     "happens": "VYUK searches live and reads a sourced summary of the results", "context": "browser", "needs": "online"},
    {"task": "Go to a website", "say": "Go to YouTube",
     "happens": "VYUK opens the site in your browser", "context": "browser", "needs": "online"},
    {"task": "Type into a form", "say": "Type my address into this form",
     "happens": "VYUK fills the field you name — never a password", "context": "browser", "needs": "local"},
    {"task": "Run a program", "say": "Run the tests in my project",
     "happens": "VYUK runs the command and reads the result back", "context": "code", "needs": "local"},
    {"task": "Create a file", "say": "Create a file called notes.txt with my shopping list",
     "happens": "VYUK writes the file and confirms where it saved it", "context": "files", "needs": "local"},
    {"task": "Check my PC's health", "say": "Is my PC healthy?",
     "happens": "VYUK reports CPU, memory and disk use; it does not run a full self-check", "context": "home", "needs": "local"},
    {"task": "Turn on hands-free mode", "say": "Enter hands-free mode",
     "happens": "VYUK listens for the wake word so you don't need to press anything", "context": "home", "needs": "local"},
    {"task": "Report a problem", "say": "That was wrong",
     "happens": "With feedback turned on in Settings, VYUK records a redacted report on this PC only; nothing is sent until you approve it there", "context": "home", "needs": "local"},
)

# Foreground app -> coach context. Unknown apps fall back to the
# starter set and say so (plan §6g).
_APP_CONTEXTS = (
    (("excel", "libreoffice calc", "spreadsheet"), "spreadsheet"),
    (("code", "visual studio", "pycharm", "notepad"), "code"),
    (("chrome", "firefox", "edge", "browser"), "browser"),
    (("explorer", "files", "word", "pdf", "acrobat"), "files"),
)

# A follow-on is offered only when the just-finished task has an
# obvious next step (D4) — never a tip of the day, never every turn.
LIVE_STOP_NOTE = (
    "Typed stop and the Stop button stop VYUK on this PC. "
    "A spoken stop during Gemini Live voice is heard by "
    "Gemini, not checked on this PC first, so use the Stop "
    "button when you need a certain stop.")

FOLLOW_ONS = {
    "Send a WhatsApp message": "Want me to read back what they reply?",
    "Build a spreadsheet": "Want me to check the totals again later?",
    "Research a topic": "Want me to read the write-up aloud?",
    "Compare hotels online": "Want me to save the details of the one you pick?",
    "Analyse a file": "Want me to find anything else in that file?",
}


def _available(example: dict, *, signed_in: bool, online: bool,
               phone_paired: bool) -> bool:
    needs = example["needs"]
    if needs == "local":
        return True
    if needs == "online":
        return online
    if needs == "google":
        return signed_in and online
    if needs == "phone":
        return phone_paired
    return False


_NEEDS_REASON = {
    "online": "it needs an internet connection, and this PC looks offline right now",
    "google": "it needs Google sign-in and an internet connection",
    "phone": "it needs your phone paired through Phone Link first",
}


def context_for(foreground: str) -> str:
    """Foreground app/window title -> coach context. Never from a
    screenshot — the caller passes the foreground info string."""
    lowered = str(foreground or "")[:512].lower()
    for needles, context in _APP_CONTEXTS:
        if any(re.search(r"\b" + re.escape(n) + r"\b", lowered)
               for n in needles):
            return context
    return "home"


def suggest(*, foreground: str = "", signed_in: bool = False,
            online: bool = True, phone_paired: bool = False,
            limit: int = 3) -> list[dict]:
    """The "What can I say?" answer, in context: up to ``limit``
    starter suggestions for the current context, then home tasks —
    all available in the current state (D5)."""
    try:
        limit = max(0, min(int(limit), 20))
    except (TypeError, ValueError, OverflowError):
        limit = 3
    context = context_for(foreground)
    pool = [e for e in EXAMPLES
            if _available(e, signed_in=signed_in, online=online,
                          phone_paired=phone_paired)]
    in_context = [e for e in pool if e["context"] == context]
    rest = [e for e in pool if e["context"] != context
            and e["context"] == "home"]
    picked = (in_context + rest)[:limit]
    if context != "home" and len(picked) < limit:
        picked += [e for e in pool if e not in picked][:limit - len(picked)]
    return picked


def speak_suggestions(suggestions: list[dict]) -> str:
    """The spoken form: three starter suggestions, all real commands."""
    if not suggestions:
        return ("I have no suggestions to offer right now. "
                "Say 'help' for the full list.")
    lines = ["Here's what you can say:"]
    for i, s in enumerate(suggestions, 1):
        lines.append(f"{i}. {s['say']}")
    return " ".join(lines)


def answer_how_do_i(query: str, *, signed_in: bool = False,
                    online: bool = True,
                    phone_paired: bool = False) -> dict | None:
    """'How do I send a WhatsApp message?' -> the exact utterance to
    use. Token-overlap match over the curated set (local lookup, no
    cloud call); None when nothing matches, so the caller can say so
    instead of inventing an answer."""
    words = set(re.findall(r"[a-z0-9]+", str(query or "")[:512].lower()))
    words -= {"how", "do", "i", "can", "you", "a", "an", "the", "to",
              "what", "is", "it", "me", "my"}
    if not words:
        return None
    best, best_score = None, 0
    for example in EXAMPLES:
        # Token overlap can mislead ("check my calendar" matching
        # "check the budget"): the query must hit the TASK title
        # itself, not just the example utterance, and score >= 2.
        title_words = set(re.findall(r"[a-z0-9]+",
                                     example["task"].lower()))
        say_words = set(re.findall(r"[a-z0-9]+",
                                   example["say"].lower()))
        if not (words & title_words):
            continue
        score = len(words & (title_words | say_words))
        if score > best_score:
            best, best_score = example, score
    single = next(iter(words)) if len(words) == 1 else ""
    if best is None or (best_score < 2 and not (
            best_score == 1 and len(single) >= 5
            and single not in {"check", "click"})):
        return None
    result = {"task": best["task"], "say": best["say"],
              "happens": best["happens"]}
    if not _available(best, signed_in=signed_in, online=online,
                      phone_paired=phone_paired):
        result["unavailable"] = _NEEDS_REASON.get(
            best["needs"], "it is not available right now")
    return result


FOLLOW_ON_TOOLS = {
    "social_send": "Send a WhatsApp message",
    "write_spreadsheet": "Build a spreadsheet",
    "research_writeup": "Research a topic",
    "ask_about_file": "Analyse a file",
}


def follow_on_for_tool(tool_name: str, *,
                       suggestions_off: bool = False) -> str | None:
    task = FOLLOW_ON_TOOLS.get(str(tool_name or ""))
    if task is None:
        return None
    return follow_on(task, suggestions_off=suggestions_off)


def follow_on(task: str, *, suggestions_off: bool = False) -> str | None:
    """D4: at most one follow-on, only for a task with an obvious
    next step. "Stop suggesting" silences it for the session."""
    if suggestions_off:
        return None
    return FOLLOW_ONS.get(task)


def group_examples(*, signed_in: bool = False, online: bool = True,
                   phone_paired: bool = False) -> dict[str, list[dict]]:
    """The help surface's data: tasks grouped by what the user wants
    (message someone, find something, fix the PC…), not by tool
    family. Only available tasks appear (D5)."""
    groups: dict[str, list[dict]] = {}
    for example in EXAMPLES:
        if not _available(example, signed_in=signed_in, online=online,
                          phone_paired=phone_paired):
            continue
        groups.setdefault(example["context"], []).append(example)
    return groups
