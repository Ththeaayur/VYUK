"""Ask about my files — local-only question grounding (Build Phase 2).

One question, one honest answer, grounded in the files VYUK has
already indexed. This is the files half of "Ask about my
screen/files" (build plan §3, Phase 2): it unifies the pieces
that already exist — ``search_documents`` (FTS5 + semantic lane,
honest-when-absent), ``summarise_text`` (extractive, local),
``read_pdf_text`` / ``extract_file_text`` (the existing read
paths) — and adds the piece that was missing: deterministic
question-grounding with a "not found in your indexed files"
discipline, so the answer quotes the file instead of inventing
one.

Deliberate limits (see ~/workspace/VYUK-build-plan.md §3):

- LOCAL ONLY. No network, no sign-in, no model call. Works
  signed-out, offline, and with the Gemini quota exhausted.
  File content stays on the machine: it is read to answer the
  question and shown in the answer, never uploaded, stored, or
  logged beyond that answer.
- READ ONLY. No file writes, moves, or deletes. No change to
  the index roots: indexing a folder is the user's choice
  (say "remember this folder", or the Memory page's
  "Add folder…" button); this module only names the folder
  and how to index it.
- NO NEW REGISTRY TOOL in this phase. The engine is called
  from the typed-chat hook (``gui/window_session_typed.py``);
  the voice-path registry tool is Phase 3, after this engine
  is proven on real Windows.
- SCANNED-IMAGE OCR STAYS HELD (``document_memory.py``):
  a question whose only answer would need OCR of a scanned
  image or photo gets the HELD reason, never a hallucinated
  answer. The embedding model stays operator-supplied; when
  it is absent the answer says the search was keyword-only,
  never a fabricated semantic ranking.
- FAIL CLOSED, FAIL HONESTLY. Every failure path returns a
  plain sentence naming what failed and what still worked.
  An unindexed folder is named, with how to index it. No
  match is "I couldn't find that in your indexed files" —
  never a guessed answer.

Providers are injectable so the whole engine is testable
headless: ``search`` maps a query to a ``search_documents``
record, ``roots`` returns the indexed roots,
``read_file`` maps a path to ``(text, reason)`` (text or
None), ``summarise`` maps text to a ``summarise_text``
record. Defaults wire to the existing paths with lazy
imports, so importing this module stays cheap and never
drags in Qt, pypdf, or the embedding model.
"""

from __future__ import annotations

import math
import os
import unicodedata
import re

__all__ = [
    "matches_file_question",
    "answer_file_question",
    "collect_file_evidence",
    # Phase 15 (15.4): the photo-metadata provider + the
    # person -> birthday -> photo chain + the photo-index forget.
    "collect_photo_evidence",
    "find_photo_by_person_date",
    "resolve_person_birthday",
    "forget_photos",
    # Phase 19 item 11 — the current-file context (drag-drop,
    # Send-to, phone upload all set the same context).
    "set_current_files",
    "current_files",
    "clear_current_files",
    "describe_current_files",
    "deliver_to_running_instance",
    "collect_send_to_inbox",
]

# ------------------------------------------------------------------
# Phase 19 item 11 — the current-file context.
#
# Three ways to hand VYUK a file (drag-drop onto the window,
# right-click "Send to VYUK", phone upload via the companion) all
# set the SAME context: the next voice question ("summarise this",
# "what does it say about X?") answers from those files without the
# user naming a path. The context is session-only and in-memory —
# a handed file is never silently indexed, and it is cleared by
# voice ("forget that file") or at shutdown.
#
# R-19-11a (default: refused outright): a dropped executable or
# script is NEVER executed. It is refused at intake with a plain
# reason; read-as-text applies only to a named text file, never to
# an executable.
#
# Images: accepted as context, then answered with the existing
# honest HELD refusal (OCR is Phase 17 item 1's work — this item
# wires the delivery and the refusal, never a second OCR engine).
# What IS available for an image is cheap metadata: filename and
# size, no OCR.
# ------------------------------------------------------------------

_EXECUTABLE_EXTS = frozenset({
    "exe", "bat", "cmd", "ps1", "vbs", "msi", "scr", "com", "sh",
    "dll", "sys",
})
_SEND_TO_INBOX_NAME = "send_to_inbox.json"

_CURRENT_FILES: list[dict] = []


def set_current_files(paths) -> dict:
    """Set the current-file context from handed-over paths.

    Returns {"accepted": [...], "refused": [{path, reason}]}.
    Accepted entries are {path, name, size, image_held}. A handed
    file is EXPLICITLY in scope for reading (the user handed it
    over — the Phase 19 item 10 allowlist records the grant); a
    dropped banking/medical file is still read (the user chose it),
    but the ledger says so. Never executes anything."""
    global _CURRENT_FILES
    accepted, refused = [], []
    if isinstance(paths, str):
        paths = [paths]
    if not isinstance(paths, (list, tuple)):
        return {"accepted": [], "refused": [
            {"path": "", "reason": "no file paths were given"}]}
    seen = set()
    for raw in paths:
        if not isinstance(raw, str):
            refused.append({"path": "",
                            "reason": "that is not a file path"})
            continue
        path = raw.strip()
        if not path or not os.path.exists(path):
            refused.append({"path": path,
                            "reason": "that file does not exist"})
            continue
        if not os.path.isfile(path):
            refused.append({"path": path,
                            "reason": "that is a folder, not a file"})
            continue
        key = os.path.normpath(path).casefold()
        if key in seen:
            continue
        seen.add(key)
        if len(accepted) >= _MAX_CURRENT_FILES:
            refused.append({"path": path,
                            "reason": "too many files handed over "
                                      "at once; only the first "
                                      f"{_MAX_CURRENT_FILES} are kept"})
            continue
        ext = os.path.splitext(
            path.rstrip(" ."))[1].lower().lstrip(".")
        target_ext = os.path.splitext(
            os.path.realpath(path).rstrip(" ."))[1].lower().lstrip(".")
        if ext in _EXECUTABLE_EXTS or target_ext in _EXECUTABLE_EXTS:
            refused.append({"path": path,
                            "reason": "executables are never run — "
                                      "VYUK will not open this file"})
            continue
        try:
            from .funnel.tools_gate_paths import _is_protected_path
            protected = _is_protected_path(path)
        except Exception:
            protected = False
        if protected:
            refused.append({"path": path,
                            "reason": "that is a protected file — "
                                      "VYUK will not read it"})
            continue
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        entry = {"path": path, "name": os.path.basename(path),
                 "size": size,
                 "image_held": _is_image_path(path)}
        accepted.append(entry)
    _CURRENT_FILES = accepted
    return {"accepted": accepted, "refused": refused}


def current_files() -> list[dict]:
    """The current-file context (a copy — callers never mutate it)."""
    return [dict(entry) for entry in _CURRENT_FILES]


def clear_current_files() -> None:
    """Forget the handed files ("forget that file" by voice)."""
    _CURRENT_FILES.clear()


def describe_current_files() -> str:
    """The spoken acknowledgement for a handover. Text files get
    "Got the report — what do you want to know about it?"; images
    get the honest HELD refusal, naming what IS available."""
    if not _CURRENT_FILES:
        return "No file is set as the current one — hand me a file, or name one."
    shown = [_flat(e["name"], 120) for e in _CURRENT_FILES[:5]]
    names = ", ".join(shown)
    if len(_CURRENT_FILES) > 5:
        names += f", and {len(_CURRENT_FILES) - 5} more"
    if all(e["image_held"] for e in _CURRENT_FILES):
        from .document_memory import OCR_HELD_REASON

        return (f"I can see you sent {names}, but I can't read images "
                f"yet — {OCR_HELD_REASON}. Open the image on screen and "
                "ask me what's on it, or paste the text, and I can work "
                "from that.")
    if any(e["image_held"] for e in _CURRENT_FILES):
        return (f"Got {names} — what do you want to know about it? "
                f"The photos in there I can't read yet; the rest I can.")
    return f"Got {names} — what do you want to know about it?"


def _data_dir():
    from .config import DATA_DIR

    return DATA_DIR


_SEND_TO_TTL_SECONDS = 3600.0
_SEND_TO_CAP = 50
_SEND_TO_MAX_PATH_CHARS = 8192
_SEND_TO_MAX_INBOX_BYTES = 512 * 1024


def _send_to_path_usable(path):
    return isinstance(path, str) and bool(path.strip()) \
        and len(path) <= _SEND_TO_MAX_PATH_CHARS \
        and "\x00" not in path


def _send_to_loads(raw_text):
    import json

    def no_duplicates(pairs):
        seen = set()
        out = {}
        for key, value in pairs:
            if key in seen:
                raise ValueError("duplicate key in send-to inbox")
            seen.add(key)
            out[key] = value
        return out

    return json.loads(raw_text, object_pairs_hook=no_duplicates)


def _send_to_entries(raw, now):
    entries = []
    if not isinstance(raw, list):
        return entries
    for item in raw:
        if _send_to_path_usable(item):
            entries.append({"path": item, "ts": now})
        elif isinstance(item, dict) \
                and _send_to_path_usable(item.get("path")):
            stamp = item.get("ts")
            if isinstance(stamp, bool) \
                    or not isinstance(stamp, (int, float)):
                continue
            try:
                ts = float(stamp)
            except (OverflowError, ValueError):
                continue
            if -60.0 <= now - ts <= _SEND_TO_TTL_SECONDS:
                entries.append({"path": item["path"], "ts": ts})
    return entries[-_SEND_TO_CAP:]


def deliver_to_running_instance(paths) -> dict:
    """Send-to handoff: VYUK is already running (single-instance
    lock held), so a second launch cannot open a second window.
    The file paths are written to the send-to inbox in the data
    dir; the running instance polls it and picks them up as current
    context. Entries carry a timestamp and expire after an hour,
    so a crash before the poll cannot resurrect a stale file as
    current context days later. A corrupt inbox is set aside,
    never silently reset over queued paths. Returns
    {"delivered": bool, "reason": str}."""
    import json
    import time

    from . import store_base

    inbox = os.path.join(str(_data_dir()), _SEND_TO_INBOX_NAME)
    if isinstance(paths, str):
        paths = [paths]
    if not isinstance(paths, (list, tuple)):
        return {"delivered": False,
                "reason": "no file paths were given"}
    usable = [p for p in paths if _send_to_path_usable(p)]
    if not usable:
        return {"delivered": False,
                "reason": "no usable file paths were given"}
    try:
        os.makedirs(str(_data_dir()), exist_ok=True)
        now = time.time()
        existing = []
        if os.path.isfile(inbox):
            try:
                if os.path.getsize(inbox) > 1024 * 1024:
                    raise ValueError("send-to inbox too large")
                with open(inbox, encoding="utf-8") as fh:
                    existing = _send_to_entries(
                        _send_to_loads(fh.read()), now)
            except Exception:
                store_base.quarantine_file(inbox)
                existing = []
        merged = existing + [
            {"path": p, "ts": now} for p in usable]
        merged = merged[-_SEND_TO_CAP:]
        while merged and len(json.dumps(
                merged).encode("utf-8")) > _SEND_TO_MAX_INBOX_BYTES:
            merged.pop(0)
        if not merged:
            return {"delivered": False,
                    "reason": "those file paths were too long "
                              "to hand over"}
        store_base.atomic_write(inbox, json.dumps(merged))
        return {"delivered": True, "reason": ""}
    except Exception as exc:  # noqa: BLE001 — delivery never raises
        return {"delivered": False, "reason": _flat(exc, 300)}


def collect_send_to_inbox() -> list[str]:
    """Read + clear the send-to inbox (the running instance's poll).
    Returns the delivered paths that are still fresh (possibly
    empty); stale entries are dropped, not spoken about."""
    import json
    import time

    inbox = os.path.join(str(_data_dir()), _SEND_TO_INBOX_NAME)
    if not os.path.isfile(inbox):
        return []
    try:
        if os.path.getsize(inbox) > 1024 * 1024:
            raise ValueError("send-to inbox too large")
        with open(inbox, encoding="utf-8") as fh:
            entries = _send_to_entries(
                _send_to_loads(fh.read()), time.time())
    except Exception:  # noqa: BLE001 — a corrupt inbox is dropped
        entries = []
    try:
        os.remove(inbox)
    except OSError:
        pass
    return [entry["path"] for entry in entries]


# ------------------------------------------------------------------
# Question matching (typed-chat hook).
#
# Narrow on purpose: only an explicit "ask my files" phrasing
# matches. Anything else falls through to the normal turn path
# unchanged, so normal chat can never be hijacked by this hook.
# Returns the extracted question ("" = matched but no topic
# given), or None when the text is not a files question.
# ------------------------------------------------------------------

_FILE_EXTS = (
    "txt", "md", "py", "log", "json", "csv", "ini",
    "docx", "pptx", "xlsx", "pdf",
    "png", "jpg", "jpeg", "webp", "gif", "bmp", "tif", "tiff",
)
_EXT_ALT = "|".join(_FILE_EXTS)

_ASK_PATTERNS = (
    # "ask my files: <question>" / "ask about my files — <q>"
    re.compile(r"^ask (?:about )?(?:my |the )?files?\s*[:\-–—]\s*(.+)$"),
    re.compile(r"^ask (?:about )?(?:my |the )?documents?\s*[:\-–—]\s*(.+)$"),
    # "search my documents/files for <q>"
    re.compile(r"^search (?:my |the )?(?:documents?|files?) for\s+(.+)$"),
    re.compile(r"^search (?:my |the )?(?:documents?|files?)\s*[:\-–—]\s*(.+)$"),
    # "what do my documents/files say about <q>"
    re.compile(r"^what do (?:my |the )?(?:documents?|files?) say(?: about)?\s*(.+)$"),
    re.compile(r"^what do (?:my |the )?(?:documents?|files?) say\??$"),
    # "find in my files <q>" / "in my files, <q>"
    re.compile(r"^find (?:in )?(?:my |the )?(?:documents?|files?)\s+(.+)$"),
    re.compile(r"^in (?:my |the )?(?:documents?|files?)[,:]\s*(.+)$"),
    # "what's in my files about <q>" / "... that says <q>"
    re.compile(r"^what'?s in (?:my |the )?(?:documents?|files?)(?: about| on| that says?| showing)?\s*(.+)$"),
    re.compile(r"^what'?s in (?:my |the )?(?:documents?|files?)\??$"),
    # "summarise <file/topic>" — the summarise leg of the plan.
    re.compile(r"^summari[sz]e (?:my |the )?(?:file|document)\s+(.+)$"),
    re.compile(r"^summari[sz]e\s+(.+)$"),
    re.compile(r"^sum up (?:my |the )?(?:file|document)\s+(.+)$"),
    # A named file: "what does <file> say?" / "read <file>"
    re.compile(r"^what does (.+\.(?:" + _EXT_ALT + r")) say\??$"),
    re.compile(r"^what'?s in (.+\.(?:" + _EXT_ALT + r"))\??$"),
    re.compile(r"^read (.+\.(?:" + _EXT_ALT + r"))\??$"),
)

# Words that carry no grounding signal. Kept small and English;
# the matcher is token overlap, not language understanding.
_STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "what", "whats",
    "what's", "where", "which", "who", "whom", "whose", "when",
    "does", "do", "did", "can", "could", "please", "tell", "me",
    "say", "says", "show", "shows", "showing", "on", "my", "the",
    "it", "its", "this", "that", "there", "here", "and", "or",
    "of", "to", "in", "for", "with", "about", "file", "files",
    "document", "documents",
})

_IMAGE_EXTS = frozenset({
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff",
})

_MAX_PASSAGES_SHOWN = 5
_MAX_PASSAGE_CHARS = 400
_MAX_SUMMARY_SENTENCES = 5
_MAX_CURRENT_FILES = 20
_MAX_SEARCH_RESULTS = 200
_MAX_SCORE_CHARS = 20000
_MAX_DIRECT_CHARS = 2 * 1024 * 1024
_MAX_SUMMARY_INPUT_CHARS = 200000
_MAX_QUESTION_CHARS = 10000

# How to index a folder — the existing mechanism, named, never
# invented: the voice tool is "remember this folder"
# (``index_files``), and the Memory page has an "Add folder…"
# button. Index roots live in data/disk_index_roots.json and are
# only ever changed by the user choosing a folder.
_HOW_TO_INDEX = (
    "To index it, say “remember this folder” with the folder, "
    "or use the “Add folder…” button on the Memory page.")


_SUMMARISE_PATTERN_INDEXES = frozenset({10, 11, 12})


def _split_summarise(question: str) -> tuple[bool, str]:
    """The matcher keeps the summarise intent as a "summarise: "
    prefix on the extracted question; split it back off here so
    search/read see the clean topic or file reference."""
    lowered = (question or "").strip().lower()
    if lowered.startswith("summarise:"):
        return True, question.strip()[len("summarise:"):].strip()
    return False, (question or "").strip()


def _normalise(text: str) -> str:
    if not isinstance(text, str):
        return ""
    return re.sub(r"\s+", " ", text.strip().lower())


def _flat(value, cap: int = 300) -> str:
    text = str(value or "")
    text = "".join(ch if ch.isprintable() else " " for ch in text)
    text = " ".join(text.split())
    if len(text) > cap:
        text = text[:cap - 3].rstrip() + "..."
    return text


def matches_file_question(text: str) -> str | None:
    """Return the files question inside ``text``, or None.

    "" means the phrasing matched but no topic was given (the
    answer asks what to look for). A non-empty return is the
    question to ground against the indexed files. Matching is
    deliberately narrow — see the module docstring.
    """
    norm = _normalise(text)
    if not norm:
        return None
    for index, pattern in enumerate(_ASK_PATTERNS):
        match = pattern.match(norm)
        if match:
            groups = [g for g in match.groups() if g]
            question = (groups[-1] if groups else "").strip()
            question = question.rstrip("?").strip()
            if index in _SUMMARISE_PATTERN_INDEXES and question:
                # Keep the intent: the engine needs it after the
                # verb is stripped (see _split_summarise).
                return "summarise: " + question
            return question
    return None


# ------------------------------------------------------------------
# Default providers (lazy imports; never imported at module load).
# ------------------------------------------------------------------

def _default_search(query: str, limit: int = 10) -> dict:
    from .document_memory import search_documents

    return search_documents(query, limit=limit)


def _default_roots() -> list[str]:
    from .disk_index import _load_roots

    return _load_roots()


def _default_read_file(path: str):
    """(text, reason): text, or None + the honest reason."""
    from .document_memory import extract_file_text

    target = str(path or "").strip()
    if not target:
        return None, "no file given"
    if not os.path.exists(target):
        return None, f"no such file: {target}"
    text, reason = extract_file_text(target)
    if text is None:
        return None, reason or "that file could not be read"
    return text, ""


def _default_summarise(text: str) -> dict:
    from .summary import summarise_text

    return summarise_text(text, max_sentences=_MAX_SUMMARY_SENTENCES)


def _held_reason() -> str:
    from .document_memory import OCR_HELD_REASON

    return OCR_HELD_REASON


# ------------------------------------------------------------------
# Photo search (Phase 15, item 15.4) — metadata tier only.
#
# Tier 1 knows when/where a photo was taken and what its file is
# called. It does not know who is in it or what it shows. Any
# answer that implies otherwise is a failure of the item. The
# provider below is the photo-metadata provider in
# collect_file_evidence, alongside the text provider — a provider
# failure removes only its own piece (the :356 rule).
#
# "Find the photo from dad's birthday" decomposes (D2): resolve
# "dad" -> person record (people.py; two people who could be
# "dad" -> ask, never pick) -> birthday -> stored fact (never
# inferred from photo content) -> EXIF-date window search
# (search_photos_by_month_day, ±3 days, any year) -> candidates
# presented by voice ("three photos from 12 March 2025 — the first
# is IMG_2041, taken at 7:04 pm"), owner picks by voice. Every
# photo result carries why_it_matched — a result without a
# checkable reason fails the item. The semantic tier is OWED, not
# faked: the 10e embedder is not ready on this box
# (embedding_model_ready() is False), so photo search is metadata
# + filename only, and says so. No cloud rung ever for search.
# ------------------------------------------------------------------

_PHOTO_WORDS = frozenset({"photo", "photos", "picture", "pictures",
                          "image", "images", "pic", "pics", "snapshot"})

# Relationship words and the values they match in a person record
# ("dad" is stored as a name, or as relationship "father").
_RELATIONSHIP_ALIASES = {
    "dad": ("dad", "father", "daddy", "pa"),
    "mum": ("mum", "mom", "mother", "mummy", "ma"),
    "mom": ("mum", "mom", "mother", "mummy", "ma"),
    "grandad": ("grandad", "grandfather", "grandpa"),
    "grandma": ("grandma", "grandmother", "granny"),
    "sister": ("sister",),
    "brother": ("brother",),
    "wife": ("wife",),
    "husband": ("husband",),
}

_BIRTHDAY_PHOTO_RE = re.compile(
    r"photo(?:s)?\s+from\s+(.+?)'s\s+birthday\b")
_DATE_PHOTO_RE = re.compile(
    r"photo(?:s)?\s+from\s+([a-z]+)\s+(\d{4})\b")
_NAME_PHOTO_RE = re.compile(
    r"photo(?:s)?\s+(?:of|with|showing)\s+(.+)$")


def _default_people():
    from .memory.people import list_people

    return list_people()


def _default_facts():
    from .memory.memory_files import list_facts

    records, _skipped = list_facts()
    return records or []


def _photo_count(value):
    if isinstance(value, bool) or not isinstance(value, int) \
            or value < 0:
        return 0
    return min(value, 100000000)


def _photo_found(found):
    if not isinstance(found, dict):
        return {}
    results = found.get("results")
    roots = found.get("roots")
    return {
        "results": [item for item in results
                    if isinstance(item, dict)][:_MAX_SEARCH_RESULTS]
        if isinstance(results, (list, tuple)) else [],
        "checked": _photo_count(found.get("checked")),
        "roots": [_flat(root, 300) for root in roots
                  if isinstance(root, str) and root.strip()][:50]
        if isinstance(roots, (list, tuple)) else [],
        "no_exif_date": _photo_count(found.get("no_exif_date")),
        "available": found.get("available") is True,
        "reason": _flat(found.get("reason"), 300),
    }


def resolve_person_birthday(person_ref, *, people=None, facts=None):
    """Resolve "dad" -> person -> stored birthday (month, day).

    Returns {"ok": True, "person": name, "month": int, "day": int}
    or {"ok": False, "reason": "ambiguous" | "unknown_person" |
    "no_birthday", "ask": str, "candidates": [names]}. A person
    with no stored birthday is reported as unknown, never guessed
    from a photo. Two people who could match are asked about,
    never picked.
    """
    ref = str(person_ref or "").strip().lower()
    if not ref:
        return {"ok": False, "reason": "unknown_person",
                "ask": "Whose birthday do you mean?",
                "candidates": []}
    try:
        people_list = list(people) if people is not None else _default_people()
    except Exception:  # noqa: BLE001 — no people store, no resolution
        people_list = []
    matches = []
    seen_records = set()
    for record in people_list:
        if not isinstance(record, dict):
            continue
        key = str(record.get("key") or "").strip().lower()
        value = str(record.get("value") or "").strip().lower()
        tokens = set(re.split(r"[^a-z]+", value)) | {key}
        aliases = _RELATIONSHIP_ALIASES.get(ref, (ref,))
        if key == ref or any(alias in tokens for alias in aliases):
            identity = (key, value)
            if identity not in seen_records:
                seen_records.add(identity)
                matches.append(record)
    if not matches:
        return {"ok": False, "reason": "unknown_person",
                "ask": ("I don't know who %s is yet — tell me their name "
                        "and I can remember them."
                        % _flat(person_ref, 120)),
                "candidates": []}
    if len(matches) > 1:
        names = [_flat(m.get("key"), 120) or "?"
                 for m in matches]
        return {"ok": False, "reason": "ambiguous",
                "ask": ("More than one person could be %s: %s. Which one "
                        "do you mean?" % (_flat(person_ref, 120),
                                           ", ".join(names))),
                "candidates": names}
    person = str(matches[0].get("key") or person_ref)
    try:
        facts_list = list(facts) if facts is not None else _default_facts()
    except Exception:  # noqa: BLE001
        facts_list = []
    from .skills_productivity3_life_admin import _parse_birthday

    person_lower = person.lower()
    for fact in facts_list:
        if not isinstance(fact, dict):
            continue
        haystack = "%s %s %s" % (fact.get("category", ""),
                                 fact.get("key", ""),
                                 fact.get("value", ""))
        if "birthday" not in haystack.lower():
            continue
        haystack_tokens = set(re.split(
            r"[^a-z0-9]+", haystack.lower()))
        person_tokens = [token for token in re.split(
            r"[^a-z0-9]+", person_lower) if token]
        if not person_tokens or not all(
                token in haystack_tokens
                for token in person_tokens):
            continue
        parsed = _parse_birthday(
            "%s %s" % (fact.get("value", ""), fact.get("key", "")))
        if parsed is not None:
            month, day = parsed
            return {"ok": True, "person": person, "month": month,
                    "day": day}
    return {"ok": False, "reason": "no_birthday",
            "ask": ("I don't have %s's birthday stored — what date is "
                    "it? Tell me the day and month and I'll search."
                    % _flat(person, 120)),
            "candidates": [person]}


def find_photo_by_person_date(person_ref, *, people=None, facts=None,
                              search_fn=None):
    """The §4c D2 chain: person -> birthday -> EXIF-date window.

    Returns {"ok": True, "person", "birthday": (month, day),
    "results": [...], "checked": n, "roots": [...],
    "no_exif_date": n} or {"ok": False, "reason", "ask": ...}.
    A missing birthday is asked for, never inferred.
    """
    resolved = resolve_person_birthday(person_ref, people=people,
                                       facts=facts)
    if not resolved.get("ok"):
        return resolved
    search = search_fn
    if search is None:
        from .disk_index import search_photos_by_month_day
        search = search_photos_by_month_day
    try:
        found = search(resolved["month"], resolved["day"],
                       window_days=3, limit=10)
    except Exception as exc:  # noqa: BLE001 — a failed search is a failed search
        return {"ok": False, "reason": "search_failed",
                "ask": "I couldn't search your photos just now (%s)."
                       % _flat(exc, 300)}
    if not isinstance(found, dict):
        return {"ok": False, "reason": "search_failed",
                "ask": "Photo search isn't available right now."}
    clean = _photo_found(found)
    if found.get("available") is False:
        return {"ok": False, "reason": "not_indexed",
                "ask": "No photos are indexed yet — %s"
                       % (clean["reason"]
                          or "index a photo folder first")}
    return {"ok": True, "person": resolved["person"],
            "birthday": (resolved["month"], resolved["day"]),
            "results": clean["results"],
            "checked": clean["checked"],
            "roots": clean["roots"],
            "no_exif_date": clean["no_exif_date"]}


def collect_photo_evidence(question, *, people=None, facts=None,
                           search_fn=None, name_search_fn=None):
    """The photo-metadata provider for a question.

    Returns {"photo_results": [...], "photo_note": str,
    "photo_search": {...}} — never raises. A photo question with
    no match is a complete answer: it states roots + window +
    count checked and offers a widening. "What's in this photo?"
    before Tier 2 lands gets the honest answer: when/where it was
    taken is known, what it shows is not.
    """
    out = {"photo_results": [], "photo_note": "", "photo_search": {}}
    lowered = _normalise(question)
    if not re.search(r"\b(photo|photos|picture|pictures|image|images|"
                     r"pic|pics|snapshot)\b", lowered):
        return out
    match = _BIRTHDAY_PHOTO_RE.search(lowered)
    if match:
        found = find_photo_by_person_date(
            match.group(1).strip(), people=people, facts=facts,
            search_fn=search_fn)
        out["photo_search"] = found
        if not found.get("ok"):
            out["photo_note"] = found.get("ask") or found.get("reason") or ""
            return out
        results = found.get("results") or []
        out["photo_results"] = results
        if not results:
            month, day = found["birthday"]
            import calendar as _calendar
            out["photo_note"] = (
                "I checked %d indexed photo(s) in %s for photos within "
                "3 days of %s %d — %s's birthday — and found none. "
                "%d photo(s) have no usable date, so they were not in "
                "that search. Say 'widen the search' to look within "
                "two weeks, or name a different folder."
                % (found.get("checked") or 0,
                   ", ".join(found.get("roots") or ["no folders"]),
                   _calendar.month_name[month], day,
                   _flat(found["person"], 120),
                   found.get("no_exif_date") or 0))
        return out
    date_match = _DATE_PHOTO_RE.search(lowered)
    if date_match:
        from .disk_index import search_photos_by_date
        import calendar as _calendar
        import datetime as _dt
        month_name = date_match.group(1)
        year = int(date_match.group(2))
        if year < 1:
            out["photo_note"] = (
                "I can't search photos from year %04d - "
                "give me a real year, like 2024." % year)
            return out
        months = {name.lower(): number for number, name in
                  enumerate(_calendar.month_name) if name}
        if month_name not in months:
            out["photo_note"] = (
                "I can't search photos from %s %d - give me a "
                "real month and year, like March 2024."
                % (_flat(month_name, 40), year))
            return out
        if month_name in months:
            start = _dt.datetime(year, months[month_name], 1)
            if months[month_name] == 12 and year == 9999:
                end = _dt.datetime(9999, 12, 31, 23, 59, 59)
            elif months[month_name] == 12:
                end = _dt.datetime(year + 1, 1, 1)
            else:
                end = _dt.datetime(year, months[month_name] + 1, 1)
            try:
                found = search_photos_by_date(start, end, limit=10)
            except Exception as exc:  # noqa: BLE001
                out["photo_note"] = ("I couldn't search your photos "
                                     "just now (%s)."
                                     % _flat(exc, 300))
                return out
            clean = _photo_found(found)
            out["photo_search"] = found if isinstance(
                found, dict) else {}
            out["photo_results"] = clean["results"]
            if not out["photo_results"] and not clean["available"]:
                out["photo_note"] = (
                    clean["reason"]
                    or "No photos are indexed yet - index a photo "
                       "folder first.")
            elif not out["photo_results"]:
                out["photo_note"] = (
                    "I checked %d indexed photo(s) in %s for photos "
                    "from %s %d and found none."
                    % (clean["checked"],
                       ", ".join(clean["roots"] or ["no folders"]),
                       month_name, year))
            return out
    name_match = _NAME_PHOTO_RE.search(lowered)
    if name_match:
        search = name_search_fn
        if search is None:
            from .disk_index import search_photos_by_name
            search = search_photos_by_name
        try:
            found = search(name_match.group(1).strip(), limit=10)
        except Exception as exc:  # noqa: BLE001
            out["photo_note"] = ("I couldn't search your photos "
                                 "just now (%s)." % _flat(exc, 300))
            return out
        clean = _photo_found(found)
        out["photo_search"] = found if isinstance(found, dict) else {}
        out["photo_results"] = clean["results"]
        if not out["photo_results"] and not clean["available"]:
            out["photo_note"] = (
                clean["reason"]
                or "No photos are indexed yet - index a photo "
                   "folder first.")
        elif not out["photo_results"]:
            out["photo_note"] = (
                "I checked %d indexed photo(s) and found none whose "
                "name matches %r."
                % (clean["checked"],
                   _flat(name_match.group(1).strip(), 120)))
        return out
    # A photo question with no resolvable pattern: say what IS
    # knowable (when/where), not what is not (what it shows).
    out["photo_note"] = (
        "I can tell you when and where a photo was taken, and find "
        "photos by date or by name — but I can't see what's in a "
        "photo yet. Try 'find the photo from dad's birthday' or "
        "'find photos from March 2024'.")
    return out


def forget_photos(confirm=False, *, count_fn=None, forget_fn=None):
    """'Forget everything you indexed about my photos.'

    Without confirm: names the count and asks. With confirm: drops
    the whole photo index (photos + reserved captions) and reports
    the count. The text index is untouched. Never deletes a photo
    file — only its index rows.
    """
    if count_fn is None:
        from .disk_index import photo_index_status
        count_fn = photo_index_status
    if forget_fn is None:
        from .disk_index import forget_photo_index
        forget_fn = forget_photo_index
    try:
        status = count_fn()
    except Exception:  # noqa: BLE001
        status = ""
    if confirm is not True:
        shown = _flat(status, 300) if isinstance(status, str) else ""
        return ("You have %s Say 'yes, forget them' to drop the whole "
                "photo index — your photos stay where they are, only "
                "the index goes." % (shown or "photos indexed."))
    try:
        dropped = forget_fn()
    except Exception as exc:  # noqa: BLE001
        return ("I couldn't forget the photo index just now (%s)."
                % _flat(exc, 300))
    if isinstance(dropped, bool) or not isinstance(dropped, int) \
            or dropped < 0:
        return ("I couldn't forget the photo index just now "
                "(the forget did not report a count).")
    return ("Forgot the photo index — %d photo(s) dropped. Your photos "
            "are untouched; say 'index my photos' to rebuild it."
            % dropped)


# ------------------------------------------------------------------
# Grounding helpers (pure).
# ------------------------------------------------------------------

def _tokens(text: str) -> set[str]:
    if not isinstance(text, str):
        return set()
    words = []
    current = []
    lowered = text[:_MAX_QUESTION_CHARS].lower()
    for index, ch in enumerate(lowered):
        previous = lowered[index - 1] if index else ""
        following = lowered[index + 1] if index + 1 < len(lowered) else ""
        if ch.isalnum() or unicodedata.category(ch)[0] == "M":
            current.append(ch)
        elif current and ch in "'_-" and following.isalnum():
            current.append(ch)
        elif current and ch in ".," and previous.isdigit() \
                and following.isdigit():
            current.append(ch)
        elif current:
            words.append("".join(current).strip("'_-"))
            current = []
    if current:
        words.append("".join(current).strip("'_-"))
    tokens = set()
    for word in words:
        if not word or word in _STOPWORDS:
            continue
        if len(word) >= 2 or word.isdigit():
            tokens.add(word)
        if "," in word and word.replace(",", "").replace(
                ".", "").isdigit():
            tokens.add(word.replace(",", ""))
    return tokens


def _score(question_tokens: set[str], passage: str,
           semantic_score=None) -> float:
    """Token overlap; a semantic hit keeps a small bonus so a
    meaning match (no shared words) is still shown, below any
    keyword match."""
    if not question_tokens:
        return 0
    overlap = len(question_tokens & _tokens(passage[:_MAX_SCORE_CHARS]))
    score = float(overlap * 2)
    if isinstance(semantic_score, (int, float)) \
            and not isinstance(semantic_score, bool) \
            and math.isfinite(semantic_score) and semantic_score > 0:
        score += 1
    return score


def _truncate(text: str, limit: int = _MAX_PASSAGE_CHARS) -> str:
    cleaned = "".join(
        ch if ch.isprintable() else " " for ch in str(text or ""))
    text = " ".join(cleaned.split())
    if len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text


def _location(item: dict, fallback_index: int) -> str:
    """Where a passage lives: file + passage/chunk/page number."""
    doc_id = str(item.get("doc_id") or "")
    match = re.match(r"^disk:[0-9a-fA-F]+:(\d{1,9})$", doc_id)
    if match:
        return f"passage {int(match.group(1)) + 1}"
    for key in ("page", "chunk", "passage_no"):
        value = item.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int) and 0 <= value <= 1000000:
            if key == "page":
                return f"page {value}" if value >= 1 else \
                    f"passage {fallback_index + 1}"
            return f"{key} {value + 1}"
        if isinstance(value, str) and value.strip().isdigit() \
                and len(value.strip()) <= 7:
            number = int(value.strip())
            if number > 1000000:
                continue
            if key == "page" and number >= 1:
                return f"page {number}"
            if key != "page":
                return f"{key} {number + 1}"
    return f"passage {fallback_index + 1}"


def _display_name(item: dict) -> str:
    title = _flat(item.get("title"), 160)
    source = str(item.get("source") or "").strip()
    if title and title != os.path.basename(source):
        return title
    return _flat(os.path.basename(source) or source, 160) or "untitled"


def _is_image_path(ref: str) -> bool:
    cleaned = str(ref or "").strip().lower().rstrip(" .")
    return os.path.splitext(cleaned)[1] in _IMAGE_EXTS


def _extract_file_ref(question: str) -> str | None:
    """A path-like file reference inside the question, if any:
    a quoted path, a Windows/Unix path, or a bare filename with
    a known extension. None when the question is a topic, not
    a file."""
    text = (question or "").strip()
    quoted = re.search(r'"([^"]+)"', text)
    if quoted:
        candidate = quoted.group(1).strip()
        ext = os.path.splitext(candidate)[1].lower().lstrip(".")
        if ext in _FILE_EXTS or (
                ext and ("/" in candidate or "\\" in candidate)):
            return candidate
    # A path (drive letter, slash, or backslash) ending in a
    # known extension.
    spaced = re.search(
        r"([A-Za-z]:[\\/][^\"']+?\.(?:" + _EXT_ALT + r")"
        r"|(?:~|\.{1,2})[\\/][^\"']+?\.(?:" + _EXT_ALT + r")"
        r"|/[^\s\"'][^\"']*?\.(?:" + _EXT_ALT + r")"
        r"|[^\s\"']+[\\/][^\"']+?\.(?:" + _EXT_ALT + r"))\b",
        text, re.IGNORECASE)
    if spaced and " " in spaced.group(0):
        return spaced.group(0).strip()
    path_match = re.search(
        r"([A-Za-z]:[\\/][^\s\"']+|(?:[~/][^\s\"']+|[^\s\"']*[\\/][^\s\"']+))"
        r"\.(?:" + _EXT_ALT + r")\b", text, re.IGNORECASE)
    if path_match:
        return path_match.group(0).strip()
    bare = re.search(r"\b([A-Za-z0-9_][\w\-.]*\.(?:" + _EXT_ALT + r"))\b",
                     text, re.IGNORECASE)
    if bare:
        return bare.group(1).strip()
    return None


def _extract_folder_ref(question: str) -> str | None:
    """A folder-like reference inside the question, if any: a
    quoted path or a path with a separator and no file
    extension. Used only for the unindexed-folder reason."""
    text = (question or "").strip()
    quoted = re.search(r'"([^"]+)"', text)
    if quoted:
        candidate = quoted.group(1).strip()
        if ("/" in candidate or "\\" in candidate
                or re.match(r"^[A-Za-z]:", candidate)):
            # A quoted FILE (known extension) is a file ref, not
            # a folder ref — the direct-file leg handles it. The
            # unquoted branch below already excludes file
            # extensions; the quoted branch did not, so a handed
            # file quoted into the question was misread as an
            # unindexed folder (Wave 4e, W-27).
            if os.path.splitext(candidate)[1].lower() not in (
                    "." + ext for ext in _FILE_EXTS):
                return candidate
    path_match = re.search(
        r"([A-Za-z]:[\\/][^\s\"']+|[~/][^\s\"']+|[^\s\"']*[\\/][^\s\"']+)",
        text)
    if path_match:
        candidate = path_match.group(0).strip().rstrip(",")
        if os.path.splitext(candidate)[1].lower() not in (
                "." + ext for ext in _FILE_EXTS):
            return candidate
    return None


def _is_under_roots(path: str, roots: list[str]) -> bool:
    norm = os.path.normpath(str(path or "").strip().lower())
    for root in roots or []:
        root_norm = os.path.normpath(str(root or "").strip().lower())
        if not root_norm:
            continue
        if norm == root_norm or norm.startswith(
                root_norm.rstrip(os.sep) + os.sep):
            return True
        flat = norm.replace("\\", "/")
        flat_root = root_norm.replace("\\", "/").rstrip("/")
        if flat == flat_root or flat.startswith(flat_root + "/"):
            return True
        if flat_root == "" and flat.startswith("/"):
            return True
        if re.fullmatch(r"[a-z]:", flat_root) \
                and flat.startswith(flat_root + "/"):
            return True
    return False


def _summarise_intent(question: str, summarise_flag: bool = False) -> bool:
    if summarise_flag:
        return True
    lowered = (question or "").strip().lower()
    return (lowered.startswith("summarise")
            or lowered.startswith("summarize")
            or lowered.startswith("sum up")
            or " summarise " in f" {lowered} "
            or " summarize " in f" {lowered} ")


# ------------------------------------------------------------------
# Evidence collection. Every provider is optional; a provider
# that fails only removes its own piece, never the answer.
# ------------------------------------------------------------------

def collect_file_evidence(question: str, *, search=None, roots=None,
                          read_file=None, summarise=None, people=None,
                          facts=None, photo_search_fn=None) -> dict:
    """Gather the file evidence for ``question``.

    Keys: ``question``, ``roots`` (list), ``results`` (ranked
    passage dicts), ``lanes`` (list), ``semantic_note`` (""),
    ``search_error`` ("" or a sentence), ``direct_text``
    ("" or a named file's text), ``direct_ref`` ("" or the
    file reference), ``direct_error`` ("" or a sentence),
    ``held_reason`` ("" or the scanned-image OCR reason),
    ``unindexed_folder`` ("" or the folder named), ``summary``
    ("" or the extractive summary), ``summarise`` (bool).
    Never raises.
    """
    if not isinstance(question, str):
        question = ""
    question = question[:_MAX_QUESTION_CHARS]
    summarise_flag, question = _split_summarise(question)
    evidence: dict = {
        "question": (question or "").strip(),
        "summarise": summarise_flag,
        "roots": [],
        "results": [],
        "lanes": [],
        "semantic_note": "",
        "search_error": "",
        "direct_text": "",
        "direct_ref": "",
        "direct_error": "",
        "held_reason": "",
        "unindexed_folder": "",
        "summary": "",
        # Phase 15 (15.4): the photo-metadata provider, alongside
        # the text provider. A provider failure removes only its
        # own piece.
        "photo_results": [],
        "photo_note": "",
        "photo_search": {},
        "named_file_missing": "",
        "named_file_ambiguous": [],
    }
    question = evidence["question"]
    roots_fn = roots or _default_roots
    try:
        got_roots = roots_fn()
    except Exception:  # noqa: BLE001 — roots are advisory
        got_roots = []
    if isinstance(got_roots, str):
        got_roots = [got_roots]
    if not isinstance(got_roots, (list, tuple)):
        got_roots = []
    evidence["roots"] = [_flat(r, 300) for r in got_roots
                         if isinstance(r, str) and r.strip()][:50]

    # Phase 15 (15.4): the photo-metadata provider runs alongside
    # the text provider, FIRST — so a photo answer survives the
    # text search's early returns (unindexed folder, unavailable
    # search). Its failure removes only its own piece.
    try:
        photo = collect_photo_evidence(question, people=people,
                                       facts=facts,
                                       search_fn=photo_search_fn)
    except Exception:  # noqa: BLE001 — a broken photo provider is no photo provider
        photo = {"photo_results": [], "photo_note": "",
                 "photo_search": {}}
    raw_photos = photo.get("photo_results") or []
    evidence["photo_results"] = [
        item for item in raw_photos if isinstance(item, dict)
    ][:_MAX_SEARCH_RESULTS] if isinstance(
        raw_photos, (list, tuple)) else []
    evidence["photo_note"] = _flat(photo.get("photo_note"), 1000)
    evidence["photo_search"] = photo.get("photo_search") or {}

    # A named folder that is not indexed: name it, do not search
    # a store that cannot hold it. A file ref that IS the same
    # path wins over the folder ref: a quoted file with an
    # unknown extension is still a file, and the direct-file
    # leg below is the one that reads it (Wave 4e, W-27).
    folder_ref = _extract_folder_ref(question)
    if folder_ref and folder_ref == _extract_file_ref(question):
        folder_ref = None
    if folder_ref and evidence["roots"]:
        if not _is_under_roots(folder_ref, evidence["roots"]):
            evidence["unindexed_folder"] = folder_ref
            return evidence
    if folder_ref and not evidence["roots"]:
        evidence["unindexed_folder"] = folder_ref
        return evidence

    # A named file: read it directly (the read_pdf_text /
    # extract_file_text leg). A scanned image gets the HELD
    # reason, never a hallucinated answer.
    file_ref = _extract_file_ref(question)
    if file_ref and ("/" in file_ref or "\\" in file_ref):
        evidence["direct_ref"] = file_ref
        if _is_image_path(file_ref):
            try:
                evidence["held_reason"] = _held_reason()
            except Exception:  # noqa: BLE001 — the reason text
                evidence["held_reason"] = (
                    "images are not indexed yet — OCR is not "
                    "available in this build, so scanned "
                    "documents and photos are held, not faked "
                    "as indexed")
            return evidence
        read_fn = read_file or _default_read_file
        try:
            got = read_fn(file_ref)
            text, reason = got
        except Exception as exc:
            evidence["direct_error"] = _flat(
                f"That file couldn't be read ({exc}).", 500)
            return evidence
        if text is None:
            evidence["direct_error"] = _flat(
                reason or "that file could not be read", 500)
            return evidence
        if not isinstance(text, str):
            evidence["direct_error"] = (
                "That file couldn't be read as text.")
            return evidence
        if not text.strip():
            evidence["direct_error"] = (
                f"{_flat(file_ref, 200)} has no extractable text: "
                "it is empty or whitespace only, so there is "
                "nothing in it to answer from.")
            return evidence
        if len(text) > _MAX_DIRECT_CHARS:
            evidence["direct_error"] = (
                f"{_flat(file_ref, 200)} extracted to more than "
                "2 MB of characters; it was not read in part or "
                "presented as complete.")
            return evidence
        evidence["direct_text"] = text
        return evidence

    if not question:
        return evidence

    search_fn = search or _default_search
    try:
        record = search_fn(question)
    except Exception as exc:  # noqa: BLE001 — search failure is
        evidence["search_error"] = (
            "I couldn't search your files just now "
            f"({_flat(exc, 300)}).")
        return evidence
    if not isinstance(record, dict):
        evidence["search_error"] = (
            "File search isn't available right now — the search "
            "returned nothing usable.")
        return evidence
    if record.get("available") is False:
        reason = _flat(record.get("reason"), 300)
        evidence["search_error"] = (
            "File search isn't available right now"
            + (f": {reason}" if reason else "."))
        return evidence
    lanes = record.get("lanes") or []
    evidence["lanes"] = [_flat(lane, 60) for lane in lanes
                         if isinstance(lane, str)][:10] \
        if isinstance(lanes, (list, tuple)) else []
    if record.get("semantic_available") is False and record.get("reason"):
        evidence["semantic_note"] = (
            "Semantic search isn't available — "
            f"{_flat(record.get('reason'), 300)}; this answer is "
            "from keyword search, not meaning.")
    raw = record.get("results") or []
    if not isinstance(raw, (list, tuple)):
        evidence["search_error"] = (
            "File search isn't available right now — the search "
            "returned nothing usable.")
        return evidence
    raw = list(raw[:_MAX_SEARCH_RESULTS])
    question_tokens = _tokens(question)
    scored = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        passage = item.get("passage")
        if not isinstance(passage, str) or not passage.strip():
            continue
        item = dict(item)
        for field in ("source", "title", "doc_id"):
            if not isinstance(item.get(field), str):
                item[field] = ""
        score = _score(question_tokens, passage,
                       item.get("semantic_score"))
        scored.append((score, index, item))
    scored.sort(key=lambda entry: (-entry[0], entry[1]))
    results = []
    seen_passages = set()
    for score, _index, item in scored:
        if score <= 0:
            continue
        key = (str(item.get("source") or "").casefold(),
               " ".join(str(item.get("passage") or "").split())
               .casefold())
        if key in seen_passages:
            continue
        seen_passages.add(key)
        results.append(item)
    if file_ref and "/" not in file_ref and "\\" not in file_ref:
        wanted = os.path.basename(file_ref).casefold()
        named = [item for item in results
                 if os.path.basename(
                     str(item.get("source") or "")).casefold()
                 == wanted]
        if not named:
            evidence["named_file_missing"] = file_ref
        sources = []
        for item in named:
            source = str(item.get("source") or "")
            if source and source.casefold() not in [
                    known.casefold() for known in sources]:
                sources.append(source)
        if len(sources) > 1:
            evidence["named_file_ambiguous"] = sources
        results = named
    evidence["results"] = results
    return evidence


# ------------------------------------------------------------------
# Answering. Pure over the evidence: no search, no network.
# ------------------------------------------------------------------

def answer_file_question(question: str, *, search=None, roots=None,
                         read_file=None, summarise=None, people=None,
                         facts=None, photo_search_fn=None) -> str:
    """Answer ``question`` from the indexed files, grounded or
    refused. Quotes matched passages verbatim with file +
    location, names an unindexed folder with how to index it,
    and says plainly when nothing matches — it never invents
    an answer. Never raises.
    """
    if not isinstance(question, str):
        question = ""
    question = question.strip()[:_MAX_QUESTION_CHARS]
    summarise_flag, question = _split_summarise(question)
    if not question:
        return ("Tell me what to look for in your files — for "
                "example, “search my documents for invoice total”.")

    try:
        evidence = collect_file_evidence(
            question, search=search, roots=roots,
            read_file=read_file, summarise=summarise, people=people,
            facts=facts, photo_search_fn=photo_search_fn)
    except Exception as exc:  # noqa: BLE001 — evidence
        # collection promises never to raise; belt under it.
        return ("I couldn't look in your files just now "
                f"({_flat(exc, 300)}).")

    if evidence["held_reason"]:
        return evidence["held_reason"]
    if evidence["unindexed_folder"]:
        folder = _flat(evidence["unindexed_folder"], 300)
        return (f"That folder isn't indexed: {folder}. "
                f"{_HOW_TO_INDEX}")
    if not evidence["roots"] and not evidence["direct_text"] \
            and not evidence["direct_error"]:
        # A named file needs no index: a handed file is
        # explicitly in scope, so the direct-file leg below
        # answers even when nothing is indexed (Wave 4e, W-27).
        # The gate only governs searching the index.
        return ("Nothing is indexed yet — no folder has been "
                "chosen for VYUK to search. " + _HOW_TO_INDEX)
    if evidence["direct_error"]:
        return _flat(evidence["direct_error"], 600)
    if evidence["search_error"] and not (
            evidence.get("photo_results") or evidence.get("photo_note")):
        return evidence["search_error"]

    # Direct-file leg: ground lines of the named file against
    # the question, or summarise it when asked.
    if evidence["direct_text"]:
        text = evidence["direct_text"]
        ref = _flat(evidence["direct_ref"], 300)
        summary_failed = False
        if _summarise_intent(question, evidence.get("summarise")):
            summary_fn = summarise or _default_summarise
            try:
                record = summary_fn(text[:_MAX_SUMMARY_INPUT_CHARS])
            except Exception:  # noqa: BLE001 — summariser
                record = None  # failure falls back to quoting
            summary = record.get("summary") if isinstance(
                record, dict) else None
            if isinstance(summary, str) and summary.strip():
                out = [f"Summary of {ref}:"]
                out.append(_flat(summary, 4000))
                if len(text) > _MAX_SUMMARY_INPUT_CHARS:
                    out.append(
                        "(Summarised from the first "
                        f"{_MAX_SUMMARY_INPUT_CHARS} of "
                        f"{len(text)} characters; the rest was "
                        "not included.)")
                out.append(f"From: {ref}")
                return "\n".join(out)
            summary_failed = True
        numbered = [(number, ln.strip()) for number, ln in
                    enumerate(text.splitlines(), start=1) if ln.strip()]
        lines = [ln for _number, ln in numbered]
        question_tokens = _tokens(question)
        # The file name itself is not a question word: drop the
        # file reference's tokens so a "what does X say" turn
        # does not rank on the filename alone.
        question_tokens -= _tokens(evidence["direct_ref"])
        ranked = sorted(
            ((_score(question_tokens, ln), number, ln)
             for number, ln in numbered),
            key=lambda item: (-item[0], item[1]))
        hits = [(score, number, ln)
                for score, number, ln in ranked if score > 0]
        if not hits:
            out = [f"In {ref}:"]
            if summary_failed:
                out.insert(0, "I couldn't summarise it, so "
                              "here is what it holds:")
            out.extend(f"• {_truncate(ln)}"
                       for ln in lines[:_MAX_PASSAGES_SHOWN])
            if len(lines) > _MAX_PASSAGES_SHOWN:
                out.append(f"(…and {len(lines) - _MAX_PASSAGES_SHOWN} "
                           "more lines.)")
            return "\n".join(out)
        out = [f"From {ref}:"]
        if summary_failed:
            out.insert(0, "I couldn't summarise it, so here "
                          "are the matching lines:")
        for _score_value, number, ln in hits[:_MAX_PASSAGES_SHOWN]:
            out.append(f"• {_truncate(ln)} (line {number})")
        if len(hits) > _MAX_PASSAGES_SHOWN:
            out.append(f"(…and {len(hits) - _MAX_PASSAGES_SHOWN} "
                       "more matching lines.)")
        return "\n".join(out)

    results = evidence["results"] or []
    # Phase 15 (15.4): a photo question is answered by the photo
    # block first — the top candidates with dates and why each
    # matched, or the no-match answer (roots + window + count
    # checked + how to widen). A photo is never described from
    # pixels in Tier 1.
    photo_results = evidence.get("photo_results") or []
    photo_note = evidence.get("photo_note") or ""
    if photo_results:
        out = ["Photos I found:"]
        for index, photo in enumerate(photo_results[:_MAX_PASSAGES_SHOWN]):
            taken = photo.get("taken_at")
            if taken is not None:
                try:
                    taken_text = taken.strftime("%d %B %Y at %H:%M")
                except Exception:  # noqa: BLE001
                    taken_text = _flat(taken, 80)
            else:
                taken_text = "unknown date"
            out.append(f"{index + 1}. {_flat(photo.get('name'), 160)}"
                       f" — taken {taken_text}")
            out.append("   Why it matched: "
                       f"{_flat(photo.get('why_it_matched'), 200) or 'metadata'}")
        if len(photo_results) > _MAX_PASSAGES_SHOWN:
            out.append(f"(…and {len(photo_results) - _MAX_PASSAGES_SHOWN} more.)")
        out.append("Say 'the first one' (or a number) to open it.")
        return "\n".join(out)
    if photo_note and not results:
        return _flat(photo_note, 1000)
    if evidence.get("named_file_missing") and not results:
        missing = _flat(evidence["named_file_missing"], 200)
        return (f"I couldn't find {missing} in your indexed "
                "files, so I did not answer from a different "
                "file. Check the name, or hand me the file.")
    if not results:
        out = ["I couldn't find that in your indexed files."]
        if evidence["roots"]:
            out.append("Indexed folders: " + ", ".join(evidence["roots"]))
        out.append("Try different words, or check the folder is "
                   "one of the indexed ones.")
        return "\n".join(out)

    ambiguous = evidence.get("named_file_ambiguous") or []
    ambiguous_note = ""
    if len(ambiguous) > 1:
        ambiguous_note = (
            "More than one indexed file has that name ("
            + ", ".join(_flat(source, 200)
                        for source in ambiguous[:5])
            + "), so matches from each are shown with their "
              "folder.")
    summary_failed = False
    if _summarise_intent(question, evidence.get("summarise")):
        summary_fn = summarise or _default_summarise
        try:
            joined_full = "\n\n".join(
                str(item.get("passage") or "")[:_MAX_SCORE_CHARS]
                for item in results[:_MAX_PASSAGES_SHOWN])
            joined = joined_full[:_MAX_SUMMARY_INPUT_CHARS]
            record = summary_fn(joined)
        except Exception:  # noqa: BLE001 — summariser failure
            record = None  # falls back to quoting below
            joined_full = ""
        summary = record.get("summary") if isinstance(
            record, dict) else None
        if isinstance(summary, str) and summary.strip():
            out = ["From your files:"]
            if ambiguous_note:
                out.append(ambiguous_note)
            out.append(_flat(summary, 4000))
            for index, item in enumerate(results[:_MAX_PASSAGES_SHOWN]):
                out.append(f"• {_display_name(item)} — "
                           f"{_flat(item.get('source'), 300)} "
                           f"({_location(item, index)})")
            if len(results) > _MAX_PASSAGES_SHOWN:
                out.append(
                    f"(Summarised from the first "
                    f"{_MAX_PASSAGES_SHOWN} of {len(results)} "
                    "matching passages.)")
            if len(joined_full) > _MAX_SUMMARY_INPUT_CHARS:
                out.append(
                    "(The summary input was truncated; not "
                    "every character was included.)")
            if evidence["semantic_note"]:
                out.append(evidence["semantic_note"])
            return "\n".join(out)
        summary_failed = True

    out = ["From your files:"]
    if ambiguous_note:
        out.append(ambiguous_note)
    if summary_failed:
        out.insert(0, "I couldn't summarise them, so here "
                      "are the matching passages:")
    for index, item in enumerate(results[:_MAX_PASSAGES_SHOWN]):
        passage = _truncate(str(item.get("passage") or ""))
        out.append(f"• “{passage}”")
        out.append(f"  — {_display_name(item)} "
                   f"({_flat(item.get('source'), 300)}, "
                   f"{_location(item, index)})")
    if len(results) > _MAX_PASSAGES_SHOWN:
        out.append(f"(…and {len(results) - _MAX_PASSAGES_SHOWN} "
                   "more matching passages.)")
    if evidence["semantic_note"]:
        out.append(evidence["semantic_note"])
    return "\n".join(out)
