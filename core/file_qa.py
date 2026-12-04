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

import os
import re

__all__ = [
    "matches_file_question",
    "answer_file_question",
    "collect_file_evidence",
]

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
    return re.sub(r"\s+", " ", (text or "").strip().lower())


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
# Grounding helpers (pure).
# ------------------------------------------------------------------

def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9][a-z0-9'_-]*", (text or "").lower())
    return {w for w in words if w not in _STOPWORDS and len(w) >= 2}


def _score(question_tokens: set[str], passage: str,
           semantic_score=None) -> float:
    """Token overlap; a semantic hit keeps a small bonus so a
    meaning match (no shared words) is still shown, below any
    keyword match."""
    if not question_tokens:
        return 0
    overlap = len(question_tokens & _tokens(passage))
    score = float(overlap * 2)
    if semantic_score is not None:
        score += 1
    return score


def _truncate(text: str, limit: int = _MAX_PASSAGE_CHARS) -> str:
    text = " ".join((text or "").split())
    if len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text


def _location(item: dict, fallback_index: int) -> str:
    """Where a passage lives: file + passage/chunk/page number."""
    doc_id = str(item.get("doc_id") or "")
    match = re.match(r"^disk:[0-9a-f]+:(\d+)$", doc_id)
    if match:
        return f"passage {int(match.group(1)) + 1}"
    for key in ("page", "chunk", "passage_no", "passage"):
        value = item.get(key)
        if isinstance(value, int):
            return f"{key} {value + 1}" if key != "page" else f"page {value}"
        if isinstance(value, str) and value.strip():
            return f"{key} {value}"
    return f"passage {fallback_index + 1}"


def _display_name(item: dict) -> str:
    title = str(item.get("title") or "").strip()
    source = str(item.get("source") or "").strip()
    if title and title != os.path.basename(source):
        return title
    return os.path.basename(source) or source or "untitled"


def _is_image_path(ref: str) -> bool:
    return os.path.splitext(str(ref or "").strip().lower())[1] in _IMAGE_EXTS


def _extract_file_ref(question: str) -> str | None:
    """A path-like file reference inside the question, if any:
    a quoted path, a Windows/Unix path, or a bare filename with
    a known extension. None when the question is a topic, not
    a file."""
    text = (question or "").strip()
    quoted = re.search(r'"([^"]+)"', text)
    if quoted and "." in quoted.group(1):
        return quoted.group(1).strip()
    # A path (drive letter, slash, or backslash) ending in a
    # known extension.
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
        if norm == root_norm or norm.startswith(root_norm + os.sep):
            return True
        # Windows-style separators on a non-Windows host (and
        # vice versa): compare with both separators normalised.
        flat = norm.replace("\\", "/")
        flat_root = root_norm.replace("\\", "/")
        if flat == flat_root or flat.startswith(flat_root + "/"):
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
                          read_file=None, summarise=None) -> dict:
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
    }
    question = evidence["question"]
    roots_fn = roots or _default_roots
    try:
        got_roots = roots_fn()
    except Exception:  # noqa: BLE001 — roots are advisory
        got_roots = []
    if isinstance(got_roots, str):
        got_roots = [got_roots]
    evidence["roots"] = [str(r) for r in (got_roots or []) if str(r).strip()]

    # A named folder that is not indexed: name it, do not search
    # a store that cannot hold it.
    folder_ref = _extract_folder_ref(question)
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
    if file_ref and ("/" in file_ref or "\\" in file_ref
                     or '"' in question):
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
            text, reason = read_fn(file_ref)
        except Exception as exc:  # noqa: BLE001 — unreadable
            evidence["direct_error"] = (
                f"That file couldn't be read ({exc}).")
            return evidence
        if text is None:
            evidence["direct_error"] = str(reason or
                                           "that file could not be read")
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
            f"I couldn't search your files just now ({exc}).")
        return evidence
    if not isinstance(record, dict):
        evidence["search_error"] = (
            "File search isn't available right now — the search "
            "returned nothing usable.")
        return evidence
    if record.get("available") is False:
        evidence["search_error"] = (
            "File search isn't available right now"
            + (f": {record.get('reason')}" if record.get("reason")
               else "."))
        return evidence
    evidence["lanes"] = [str(l) for l in (record.get("lanes") or [])]
    if record.get("semantic_available") is False and record.get("reason"):
        evidence["semantic_note"] = (
            "Semantic search isn't available — "
            f"{record.get('reason')}; this answer is from "
            "keyword search, not meaning.")
    raw = record.get("results") or []
    question_tokens = _tokens(question)
    scored = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        passage = str(item.get("passage") or "")
        if not passage.strip():
            continue
        score = _score(question_tokens, passage,
                       item.get("semantic_score"))
        scored.append((score, index, item))
    scored.sort(key=lambda entry: (-entry[0], entry[1]))
    evidence["results"] = [
        item for score, _index, item in scored if score > 0
    ]
    return evidence


# ------------------------------------------------------------------
# Answering. Pure over the evidence: no search, no network.
# ------------------------------------------------------------------

def answer_file_question(question: str, *, search=None, roots=None,
                         read_file=None, summarise=None) -> str:
    """Answer ``question`` from the indexed files, grounded or
    refused. Quotes matched passages verbatim with file +
    location, names an unindexed folder with how to index it,
    and says plainly when nothing matches — it never invents
    an answer. Never raises.
    """
    question = (question or "").strip()
    summarise_flag, question = _split_summarise(question)
    if not question:
        return ("Tell me what to look for in your files — for "
                "example, “search my documents for invoice total”.")

    try:
        evidence = collect_file_evidence(
            question, search=search, roots=roots,
            read_file=read_file, summarise=summarise)
    except Exception as exc:  # noqa: BLE001 — evidence
        # collection promises never to raise; belt under it.
        return f"I couldn't look in your files just now ({exc})."

    if evidence["held_reason"]:
        return evidence["held_reason"]
    if evidence["unindexed_folder"]:
        folder = evidence["unindexed_folder"]
        return (f"That folder isn't indexed: {folder}. "
                f"{_HOW_TO_INDEX}")
    if not evidence["roots"]:
        return ("Nothing is indexed yet — no folder has been "
                "chosen for VYUK to search. " + _HOW_TO_INDEX)
    if evidence["direct_error"]:
        return evidence["direct_error"]
    if evidence["search_error"]:
        return evidence["search_error"]

    # Direct-file leg: ground lines of the named file against
    # the question, or summarise it when asked.
    if evidence["direct_text"]:
        text = evidence["direct_text"]
        ref = evidence["direct_ref"]
        if _summarise_intent(question, evidence.get("summarise")):
            summary_fn = summarise or _default_summarise
            try:
                record = summary_fn(text)
            except Exception:  # noqa: BLE001 — summariser
                record = None  # failure falls back to quoting
            if isinstance(record, dict) and record.get("summary"):
                out = [f"Summary of {ref}:"]
                out.append(str(record["summary"]).strip())
                out.append(f"From: {ref}")
                return "\n".join(out)
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        question_tokens = _tokens(question)
        # The file name itself is not a question word: drop the
        # file reference's tokens so a "what does X say" turn
        # does not rank on the filename alone.
        question_tokens -= _tokens(evidence["direct_ref"])
        ranked = sorted(
            ((_score(question_tokens, ln), i, ln)
             for i, ln in enumerate(lines)),
            key=lambda item: (-item[0], item[1]))
        hits = [(score, i, ln) for score, i, ln in ranked if score > 0]
        if not hits:
            # No grounded line: say what the file holds, in
            # order, capped — never a guessed answer.
            out = [f"In {ref}:"]
            out.extend(f"• {_truncate(ln)}"
                       for ln in lines[:_MAX_PASSAGES_SHOWN])
            if len(lines) > _MAX_PASSAGES_SHOWN:
                out.append(f"(…and {len(lines) - _MAX_PASSAGES_SHOWN} "
                           "more lines.)")
            return "\n".join(out)
        out = [f"From {ref}:"]
        for _score_value, i, ln in hits[:_MAX_PASSAGES_SHOWN]:
            out.append(f"• {_truncate(ln)} (line {i + 1})")
        return "\n".join(out)

    results = evidence["results"] or []
    if not results:
        out = ["I couldn't find that in your indexed files."]
        if evidence["roots"]:
            out.append("Indexed folders: " + ", ".join(evidence["roots"]))
        out.append("Try different words, or check the folder is "
                   "one of the indexed ones.")
        return "\n".join(out)

    if _summarise_intent(question, evidence.get("summarise")):
        summary_fn = summarise or _default_summarise
        try:
            joined = "\n\n".join(
                str(item.get("passage") or "")
                for item in results[:_MAX_PASSAGES_SHOWN])
            record = summary_fn(joined)
        except Exception:  # noqa: BLE001 — summariser failure
            record = None  # falls back to quoting below
        if isinstance(record, dict) and record.get("summary"):
            out = ["From your files:"]
            out.append(str(record["summary"]).strip())
            for index, item in enumerate(results[:_MAX_PASSAGES_SHOWN]):
                out.append(f"• {_display_name(item)} — "
                           f"{item.get('source', '')} "
                           f"({_location(item, index)})")
            if evidence["semantic_note"]:
                out.append(evidence["semantic_note"])
            return "\n".join(out)

    out = ["From your files:"]
    for index, item in enumerate(results[:_MAX_PASSAGES_SHOWN]):
        passage = _truncate(str(item.get("passage") or ""))
        out.append(f"• “{passage}”")
        out.append(f"  — {_display_name(item)} "
                   f"({item.get('source', '')}, "
                   f"{_location(item, index)})")
    if len(results) > _MAX_PASSAGES_SHOWN:
        out.append(f"(…and {len(results) - _MAX_PASSAGES_SHOWN} "
                   "more matching passages.)")
    if evidence["semantic_note"]:
        out.append(evidence["semantic_note"])
    return "\n".join(out)
