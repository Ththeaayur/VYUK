"""10e lesson tools (Wave 3 load-bearing fix-up).

The lesson store (PlaybookStore.list_lessons / forget_lesson)
had no voice entry: the audit found no tool that lists lessons
(`recall_memories` covers facts/preferences only) and no
`forget_lesson` / `forget_learned_fact` tool (the only
production caller of `forget_learned_fact` is the GUI Memory
page). These two funnel tools are that entry:

  * list_lessons — read-only. Lists every goal lesson in the
    playbook with name, proven flag, proof job, failure note,
    and step count.
  * forget_lesson — confirm-gated. Forgets ONE lesson by name
    (exact, else case-insensitive), deleting the entry and its
    struck pairs — a forgotten lesson leaves no residue that
    could block re-teaching the same task on new evidence.

Registration follows the undo_tools.py coordinator pattern:
handlers + register_all(registry), invoked from the default
pack (_register_default_tools, beside remember_user_fact /
recall_memories). The store module stays free of funnel
imports.

A lesson is a NOTE until its run verifies — never a lesson on
its own; a correction recorded mid-task (see
core/brain/task_correction.py + check_mid_task_correction in
core/brain/task_coordinator_tail.py) does not become a lesson
by being said. Forgetting a lesson is the owner's explicit
choice, so the tool is confirm-gated every time.

Own code, stdlib only. No third-party dependency is
introduced by this file.
"""

from __future__ import annotations

import json

# Test seam (the phone_link _PHONE_LINK_INJECT precedent):
# production leaves this empty. Key: "playbook" (PlaybookStore).
_LESSON_INJECT = {}


def _error(reason: str) -> str:
    return json.dumps({"ok": False, "message": reason})


def _playbook():
    """The lesson store: injected, else the production playbook."""
    if "playbook" in _LESSON_INJECT:
        return _LESSON_INJECT["playbook"]
    from .memory.playbook_store import load_playbook
    _notes, book = load_playbook()
    return book


def list_lessons_handler():
    """List every goal lesson in the playbook.

    Read-only: one store read, nothing else.
    """
    book = _playbook()
    lessons = book.list_lessons()
    if not lessons:
        return json.dumps({
            "ok": True,
            "message": "No lessons recorded yet — nothing has been "
                       "learned from a completed task.",
            "lessons": [],
        })
    lines = []
    for lesson in lessons:
        lines.append(
            "Lesson '%s'%s — %d steps%s" % (
                lesson.get("name"),
                " (proven)" if lesson.get("proven") else
                " (unproven)",
                lesson.get("steps", 0),
                (" — failed before: " + str(lesson.get("failure") or ""))
                if lesson.get("failure") else ""))
    return json.dumps({
        "ok": True,
        "message": "\n".join(lines),
        "lessons": lessons,
    })


def forget_lesson_handler(lesson):
    """Forget ONE lesson by name (exact, else case-insensitive).

    Deletes the entry and its struck pairs and saves. False
    from the store means no such lesson — an honest refusal,
    never a claimed forget.
    """
    name = str(lesson or "").strip()
    if not name:
        return _error("Say which lesson to forget — its name.")
    book = _playbook()
    if not book.forget_lesson(name):
        return _error(
            "No lesson called '%s' — say 'list lessons' to hear "
            "the ones recorded." % name)
    # A1-store: the forget is claimed only after a re-list
    # confirms the name is gone — the store's bool alone is a
    # claim, the re-read is the evidence.
    remaining = [entry.get("name") for entry in book.list_lessons()]
    if any(str(entry or "").lower() == name.lower()
           for entry in remaining):
        return _error(
            "The lesson '%s' would not stay forgotten — it is "
            "still listed. Nothing was claimed." % name)
    return json.dumps({
        "ok": True,
        "message": "Forgot the lesson '%s'." % name,
        "lesson": name,
    })


def register_all(registry) -> None:
    """Register the 2 lesson tools (10e, Wave 3 load-bearing)."""
    registry.register(
        name="list_lessons",
        description="List the lessons VYUK has learned from completed tasks — each lesson's name, whether it is proven, and how many steps it holds. Read-only; it changes nothing. Use when the user asks what VYUK has learned, what lessons it has, or to see the learned workflows.",
        parameters={"type": "object", "properties": {}},
        handler=list_lessons_handler,
    )
    registry.register(
        name="forget_lesson",
        description="Forget one lesson by its name (say 'list lessons' first to hear them) — delete the lesson and its struck pairs, so the same task can be re-taught on new evidence. The forget asks for confirmation first. Use when the user says forget a lesson, unlearn something, or that a lesson is wrong.",
        parameters={
            "type": "object",
            "properties": {
                "lesson": {"type": "string",
                           "description": "The lesson's name"},
            },
            "required": ["lesson"],
        },
        handler=forget_lesson_handler,
    )
