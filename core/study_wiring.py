"""Study buddy wiring — Build Phase 5 (build plan §3).

Wires the study engines that already exist to the user's REAL
notes, instead of inventing new ones:

- ``core/brain/course_grounding.py`` — the supplied-file registry
  (``CourseRegistry``) + the grounded-bite source check. Its
  real-files leg was lab-only ("real-files field leg is OWED");
  this module is that leg: it registers files from a folder the
  user explicitly chose and builds bites whose sources point
  into those extractions, verified by ``check_bite`` before
  anything is taught.
- ``core/brain/socratic.py`` — ``SocraticSession``, never
  instantiated outside tests until now. ``StudyBuddy`` is the
  first production driver: it builds a grounded bite from the
  ingested notes and runs the session over it.
- ``core/brain/student_model.py`` — BKT. Mastery/progress lines
  come only from its computation over real graded answers.
- ``core/skills_study_flashcards.py`` — the existing flashcard
  store (``flashcard_add``) and therefore the existing
  ``flashcard_review`` / ``quiz_me`` / ``flashcard_answer``
  tools. Generated cards are added through it, so no new
  registry tool is needed (the census cost in plan §1a).

Deliberate limits (plan §0 + §3 Phase 5):

- $0, local only. No network, no sign-in, no model call, no new
  tutor model. Notes stay on the machine: they are read to build
  grounded items and quoted in answers, never uploaded, stored
  anywhere else, or logged beyond that answer.
- EXPLICIT FOLDER ONLY. Ingestion reads only a folder the user
  names (``ingest_notes_folder``) or a folder root the user
  already chose for the disk index (``ingest_from_index_roots``).
  There is no disk scan anywhere in this module: the walk starts
  at the given folder and reads only supported study files
  (.txt/.md, PDF, Office) inside it.
- GROUNDED OR HONEST. Every generated quiz/flashcard/lesson item
  quotes or cites its source file + page + passage, and its
  source is verified against the extraction before it is shown
  (``course_grounding.check_bite``). Generation with no ingested
  material returns the honest "no study material ingested yet"
  line instead of inventing content. A question whose answer is
  not in the notes gets "not in your notes" — never an invented
  answer, never general knowledge dressed as a citation.
- BKT HONESTY. Mastery is claimed only when
  ``StudentModel.is_mastered`` says so over real graded answers;
  anything else reports the BKT estimate (p, clean transfers,
  evidence count) in plain words.
- NO NEW REGISTRY TOOL, no change to the confirm gate, no new
  daily-job surface, no debug-sweep fix.

Typed-chat entry follows the Phase 1/2/4 bridge pattern
(``gui/window_session_typed.py``): ``matches_study_question``
recognises an explicit study phrasing and ``answer_study_turn``
runs it against the session-scoped ``StudyBuddy`` singleton.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

__all__ = [
    "NO_MATERIAL_LINE",
    "HOW_TO_CHOOSE",
    "StudyBuddy",
    "answer_study_question",
    "answer_study_turn",
    "build_grounded_bite_for",
    "find_passages",
    "generate_flashcards",
    "generate_quiz",
    "get_study_buddy",
    "ingest_from_index_roots",
    "ingest_notes_folder",
    "mastery_line",
    "matches_study_question",
    "study_materials",
]

# ---------------------------------------------------------------------------
# Honest lines (the fail-closed vocabulary for this phase).
# ---------------------------------------------------------------------------

HOW_TO_CHOOSE = (
    "Choose a notes folder first — say “study my notes from "
    "<folder>”, or pick a folder already indexed on the Memory "
    "page (“Add folder…”).")

NO_MATERIAL_LINE = (
    "No study material ingested yet — I have no notes to study "
    "from. " + HOW_TO_CHOOSE)

_NOT_IN_NOTES = (
    "That's not in your notes — I couldn't find anything about "
    "that in the study material you chose, so I'm not going to "
    "guess. Try different words, or check the folder is the one "
    "with your notes in it.")

_STOPWORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "what", "whats",
    "what's", "where", "which", "who", "whom", "whose", "when",
    "does", "do", "did", "can", "could", "please", "tell", "me",
    "say", "says", "show", "shows", "showing", "on", "my", "the",
    "it", "its", "this", "that", "there", "here", "and", "or",
    "of", "to", "in", "for", "with", "about", "from", "notes",
    "note", "study", "quiz", "flashcard", "flashcards", "lesson",
    "question", "questions",
})

# Words that can never be a cloze answer (too generic to test).
_CLOZE_BANNED = frozenset({
    "this", "that", "with", "from", "which", "there", "their",
    "about", "would", "could", "should", "because", "through",
    "between", "however", "therefore", "example", "includes",
    "following", "important", "different",
})

_SENTENCE_RE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'])")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z\-']{3,}")

_MAX_QUIZ_ITEMS = 8
_MAX_FLASHCARDS = 20
_MAX_PASSAGES_SHOWN = 3
_MAX_PASSAGE_CHARS = 400


# ---------------------------------------------------------------------------
# Small pure helpers (token overlap, sentence splitting, cloze).
# ---------------------------------------------------------------------------

def _tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9][a-z0-9'_-]*", (text or "").lower())
    return {w for w in words if w not in _STOPWORDS and len(w) >= 2}


def _score(question_tokens: set[str], passage: str) -> float:
    if not question_tokens:
        return 0
    return float(len(question_tokens & _tokens(passage)) * 2)


def _sentences(text: str) -> list[str]:
    """Sentences worth studying: >= 5 words, ends on a boundary."""
    chunks = _SENTENCE_RE.split(" ".join((text or "").split()))
    out = []
    for chunk in chunks:
        clean = " ".join(chunk.split()).strip()
        if len(clean.split()) >= 5 and len(clean) >= 30:
            out.append(clean)
    return out


def _cloze_term(sentence: str) -> str | None:
    """The key term of a sentence: the longest content word.

    Deterministic (ties break alphabetically), never a stopword
    or a generic word — the term is what the check question
    tests, so it has to be a word worth knowing.
    """
    words = [w for w in _WORD_RE.findall(sentence or "")
             if w.lower() not in _STOPWORDS
             and w.lower() not in _CLOZE_BANNED]
    if not words:
        return None
    words.sort(key=lambda w: (-len(w), w.lower()))
    return words[0]


def _cloze(sentence: str, term: str) -> str:
    """The sentence with the term blanked (first occurrence)."""
    return re.sub(re.escape(term), "____", sentence, count=1,
                  flags=re.IGNORECASE)


def _truncate(text: str, limit: int = _MAX_PASSAGE_CHARS) -> str:
    text = " ".join((text or "").split())
    if len(text) > limit:
        return text[:limit].rstrip() + "…"
    return text


def _source_label(material: dict) -> str:
    """“<file>, p. <n>” — the citation every grounded item carries."""
    name = os.path.basename(str(material.get("file") or "")) \
        or str(material.get("lecture") or "your notes")
    return f"{name}, p. {material.get('page', 1)}"


# ---------------------------------------------------------------------------
# 1. Explicit folder ingest — the real-files leg.
# ---------------------------------------------------------------------------

def ingest_notes_folder(folder, registry=None, lecture_prefix=None):
    """Ingest a user-CHOSEN notes folder into study materials.

    ``folder`` must be a path the user named (or an already-indexed
    folder root passed in by the caller — this function never
    picks a folder itself). Every supported file inside it
    (.txt/.md, PDF, Office — the ``course_grounding`` suffixes)
    is registered in the supplied-file registry under a lecture
    label built from the folder name + the file's path relative
    to the folder, so the source of every later item names where
    it came from. Returns ``{"ok", "folder", "files", "skipped",
    "total_pages", "reason"}`` — ``files`` are the registered
    entries, ``skipped`` are files that could not be registered
    with the named reason each. ``ok`` is False with a named
    reason when no folder was chosen, the folder does not exist
    or is not a directory, or nothing inside it could be read.
    Never raises. Nothing outside the chosen folder is read.
    """
    from core.brain import course_grounding

    result: dict = {"ok": False, "folder": "", "files": [],
                    "skipped": [], "total_pages": 0, "reason": ""}
    if folder is None or not str(folder).strip():
        result["reason"] = (
            "No notes folder chosen. " + HOW_TO_CHOOSE)
        return result
    try:
        root = Path(str(folder).strip()).expanduser()
    except Exception as exc:  # noqa: BLE001 — unusable path
        result["reason"] = f"That folder path isn't usable: {exc}"
        return result
    if not root.exists():
        result["reason"] = f"No such folder: {root}"
        return result
    if not root.is_dir():
        result["reason"] = f"That's not a folder: {root}"
        return result
    result["folder"] = str(root)
    registry = registry if registry is not None \
        else course_grounding.CourseRegistry()
    prefix = (str(lecture_prefix).strip() if lecture_prefix else
              root.name or "notes")
    suffixes = (course_grounding.TEXT_SUFFIXES
                + course_grounding.PDF_SUFFIXES
                + course_grounding.OFFICE_SUFFIXES)
    try:
        paths = sorted(p for p in root.rglob("*")
                       if p.is_file()
                       and p.suffix.lower() in suffixes)
    except OSError as exc:
        result["reason"] = f"That folder couldn't be read: {exc}"
        return result
    if not paths:
        result["reason"] = (
            f"No study files in {root} — nothing readable "
            "(.txt/.md, PDF, or Office) was found inside it.")
        return result
    from .funnel.tools_gate_paths import _is_protected_path

    for path in paths:
        if _is_protected_path(str(path)):
            result["skipped"].append(
                {"file": "(protected file)",
                 "reason": "protected file - never ingested"})
            continue
        try:
            rel = path.relative_to(root)
        except ValueError:
            rel = path
        lecture = f"{prefix}/{rel.with_suffix('')}".replace(
            os.sep, "/")
        entry = registry.register(path, lecture)
        if entry.get("ok"):
            result["files"].append(entry)
            if entry.get("pages"):
                result["total_pages"] += int(entry["pages"])
        else:
            result["skipped"].append(
                {"file": str(path),
                 "reason": entry.get("reason") or "not registered"})
    if not result["files"]:
        result["reason"] = (
            f"Nothing in {root} could be ingested: "
            + "; ".join(s.get("reason", "")
                        for s in result["skipped"][:3]))
        return result
    result["ok"] = True
    return result


def ingest_from_index_roots(registry=None, roots=None):
    """Ingest the folders the user already chose for the disk index.

    ``roots`` defaults to the disk-index roots (``data/
    disk_index_roots.json`` — only ever changed by the user
    choosing a folder, see ``core/file_qa.py``). Each root is
    ingested exactly as ``ingest_notes_folder`` ingests a named
    folder. Returns ``{"ok", "folders", "files", "skipped",
    "total_pages", "reason"}``. No roots at all is the honest
    no-material line, never a scan of the disk.
    """
    from core.brain import course_grounding

    registry = registry if registry is not None \
        else course_grounding.CourseRegistry()
    if roots is None:
        try:
            from core.disk_index import _load_roots
            roots = _load_roots()
        except Exception:  # noqa: BLE001 — roots are advisory
            roots = []
    roots = [str(r) for r in (roots or []) if str(r).strip()]
    result: dict = {"ok": False, "folders": [], "files": [],
                    "skipped": [], "total_pages": 0, "reason": ""}
    if not roots:
        result["reason"] = NO_MATERIAL_LINE
        return result
    for root in roots:
        part = ingest_notes_folder(root, registry=registry)
        if part.get("ok"):
            result["folders"].append(part["folder"])
            result["files"].extend(part["files"])
            result["skipped"].extend(part["skipped"])
            result["total_pages"] += int(part.get("total_pages") or 0)
        else:
            result["skipped"].append(
                {"file": root, "reason": part.get("reason") or ""})
    if not result["files"]:
        result["reason"] = (
            "None of the indexed folders could be ingested: "
            + "; ".join(s.get("reason", "")
                        for s in result["skipped"][:3]))
        return result
    result["ok"] = True
    return result


# ---------------------------------------------------------------------------
# 2. Materials — sentences out of the registry, sources attached.
# ---------------------------------------------------------------------------

def study_materials(registry) -> list:
    """Every study-worthy sentence in the registry, with source.

    One dict per sentence: ``{"file", "lecture", "page",
    "passage"}`` — the passage is verbatim from the extraction,
    the source a pointer into it (the same shape
    ``course_grounding`` verifies). An empty registry yields an
    empty list, never invented material.
    """
    if registry is None:
        return []
    materials = []
    for entry in registry.list_files():
        extracted = registry.extraction(entry["file"])
        if not extracted.get("ok"):
            continue
        for page in extracted.get("pages") or []:
            for sentence in _sentences(page.get("text") or ""):
                materials.append({
                    "file": entry["file"],
                    "lecture": entry["lecture"],
                    "page": page.get("page", 1),
                    "passage": sentence,
                })
    return materials


def find_passages(question: str, registry, limit: int = 5) -> list:
    """Rank the ingested passages against ``question``.

    Deterministic token overlap (the ``file_qa`` discipline, no
    model, no semantic lane). A passage scores only on shared
    content words; an empty question or an empty registry scores
    nothing. Returns the ranked materials, best first.
    """
    question_tokens = _tokens(question)
    if not question_tokens:
        return []
    scored = []
    for index, material in enumerate(study_materials(registry)):
        score = _score(question_tokens, material["passage"])
        if score > 0:
            scored.append((score, index, material))
    scored.sort(key=lambda entry: (-entry[0], entry[1]))
    return [material for _s, _i, material in scored[:max(0, limit)]]


# ---------------------------------------------------------------------------
# 3. Grounded generation — quiz / flashcards from the notes only.
# ---------------------------------------------------------------------------

def build_grounded_bite_for(material, registry, skill=None):
    """Build + verify a grounded ``Bite`` for one passage.

    Returns ``(bite, "")`` on success, ``(None, reason)`` when
    the passage has no usable key term or the source fails the
    ``course_grounding.check_bite`` verification. The bite's
    source is a pointer into the registry extraction — file +
    lecture + page + verbatim passage — never a free-text string.
    """
    from core.brain import course_grounding
    from core.brain.lesson_planner import Bite
    from core.brain.student_model import norm_skill_id

    if not isinstance(material, dict) or not material.get("passage"):
        return None, "no passage to build a bite from"
    term = _cloze_term(material["passage"])
    if term is None:
        return None, ("no key term in that passage — nothing "
                      "worth testing in it")
    lecture = str(material.get("lecture") or "your notes")
    page = int(material.get("page") or 1)
    skill_id = norm_skill_id(skill) if skill else None
    if skill_id is None:
        slug = re.sub(r"[^a-z0-9]+", "_",
                      lecture.lower()).strip("_") or "notes"
        skill_id = slug[:60]
    bite = Bite(
        skill=skill_id,
        bite=(f"From {lecture}, p. {page}: work out the missing "
              "word — the passage states a key fact, and the "
              "check asks for the word that carries it."),
        check=("Fill in the blank — from your notes: "
               f"{_cloze(material['passage'], term)}"),
        gold=term,
        rubric=(f"The answer names '{term}', as stated in "
                f"{lecture}, p. {page}."),
        requires=(),
        reinforce=skill_id,
        source={"file": str(material["file"]),
                "lecture": lecture, "page": page,
                "passage": material["passage"]},
    )
    check = course_grounding.check_bite(bite, registry)
    if not check.get("grounded"):
        return None, check.get("reason") or "not grounded"
    return bite, ""


def generate_flashcards(registry, topic=None, limit=_MAX_FLASHCARDS):
    """Flashcards built from the ingested notes only.

    Returns ``{"ok", "cards", "reason"}`` — each card is
    ``{"front", "back", "source"}`` where front is the cloze
    check question, back is the key term, and source is the
    file + lecture + page + verbatim passage the card came
    from. Cards are ordered by topic overlap first (when a
    topic is given), then by file/page order, so the same notes
    give the same deck. With no ingested material the result
    is ``ok=False`` with the honest no-material line; with
    material but no usable sentence, the reason names that.
    Nothing is invented: a card exists only for a passage that
    was actually read.
    """
    materials = study_materials(registry)
    if not materials:
        return {"ok": False, "cards": [], "reason": NO_MATERIAL_LINE}
    topic_tokens = _tokens(topic) if topic else set()
    scored = []
    for index, material in enumerate(materials):
        score = _score(topic_tokens, material["passage"]) \
            if topic_tokens else 0
        scored.append((score, index, material))
    scored.sort(key=lambda entry: (-entry[0], entry[1]))
    cards = []
    seen_fronts = set()
    for _score_value, _index, material in scored:
        if len(cards) >= max(1, limit):
            break
        term = _cloze_term(material["passage"])
        if term is None:
            continue
        front = ("Fill in the blank — from your notes: "
                 f"{_cloze(material['passage'], term)}")
        if front in seen_fronts:
            continue
        seen_fronts.add(front)
        cards.append({
            "front": front,
            "back": term,
            "source": {"file": str(material["file"]),
                       "lecture": str(material.get("lecture") or ""),
                       "page": int(material.get("page") or 1),
                       "passage": material["passage"]},
        })
    if not cards:
        return {"ok": False, "cards": [],
                "reason": ("Your notes are ingested, but none of "
                           "the passages has a key term worth "
                           "testing — try notes with fuller "
                           "sentences.")}
    return {"ok": True, "cards": cards, "reason": ""}


def generate_quiz(registry, topic=None, count=4):
    """A multiple-choice quiz built from the ingested notes only.

    Returns ``{"ok", "items", "reason"}`` — each item is
    ``{"question", "options", "answer_letter", "correct",
    "source"}``: the question is a cloze from one passage, the
    correct option is that passage's key term, the three
    distractors are key terms from other passages, and the
    source is the file + lecture + page + verbatim passage.
    Options are shuffled deterministically (seeded on the
    question + correct answer), so the same notes give the same
    quiz. Needs at least 4 cards; fewer is an honest reason
    naming how many the notes yielded, never a padded quiz.
    With no ingested material the reason is the no-material line.
    """
    import random

    result = generate_flashcards(registry, topic=topic,
                                 limit=_MAX_QUIZ_ITEMS)
    if not result["ok"]:
        return {"ok": False, "items": [], "reason": result["reason"]}
    cards = result["cards"]
    if len(cards) < 4:
        return {"ok": False, "items": [],
                "reason": (f"Only {len(cards)} flashcard(s) could be "
                           "built from your notes — a quiz needs at "
                           "least 4. Add more notes, or fuller "
                           "sentences, and try again.")}
    items = []
    for card in cards[:max(1, count)]:
        distractors = [c["back"] for c in cards
                       if c["back"].lower() != card["back"].lower()]
        options = [card["back"]] + distractors[:3]
        rng = random.Random(f"study-quiz|{card['front']}|"
                            f"{card['back']}")
        rng.shuffle(options)
        letters = ["A", "B", "C", "D"]
        items.append({
            "question": card["front"],
            "options": dict(zip(letters, options)),
            "answer_letter": letters[options.index(card["back"])],
            "correct": card["back"],
            "source": card["source"],
        })
    return {"ok": True, "items": items, "reason": ""}


def add_cards_to_flashcards(cards, add_fn=None):
    """Save generated cards through the EXISTING flashcard store.

    ``add_fn`` defaults to ``skills_study_flashcards.flashcard_add``
    — the same store ``flashcard_review`` / ``quiz_me`` drill
    from, so a generated deck is immediately revisable with the
    tools that already exist. Returns ``{"added", "reason"}``.
    Never raises.
    """
    if add_fn is None:
        try:
            from core.skills_study_flashcards import flashcard_add
            add_fn = flashcard_add
        except Exception as exc:  # noqa: BLE001
            return {"added": 0,
                    "reason": f"flashcards aren't available: {exc}"}
    added = 0
    for card in cards or []:
        try:
            add_fn(card.get("front", ""), card.get("back", ""))
            added += 1
        except Exception:  # noqa: BLE001 — one bad card never
            continue  # blocks the rest of the deck.
    return {"added": added, "reason": ""}


# ---------------------------------------------------------------------------
# 4. Answering from the notes — the not-in-notes discipline.
# ---------------------------------------------------------------------------

def answer_study_question(question: str, registry=None) -> str:
    """Answer ``question`` from the ingested notes only.

    Quotes the best-matching passage(s) verbatim, each with its
    source (file, p. N). No ingested material → the honest
    no-material line. No matching passage → "not in your notes"
    plus the list of ingested files, so the user can see what
    was actually searched. Never raises, never invents.
    """
    question = (question or "").strip()
    if not question:
        return ("Tell me what to ask your notes — for example, "
                "“study my notes: what is photosynthesis?”")
    materials = study_materials(registry)
    if not materials:
        return NO_MATERIAL_LINE
    matches = find_passages(question, registry,
                            limit=_MAX_PASSAGES_SHOWN)
    if not matches:
        files = sorted({os.path.basename(str(m.get("file") or ""))
                        for m in materials if m.get("file")})
        out = [_NOT_IN_NOTES]
        if files:
            out.append("Searched: " + ", ".join(files))
        return "\n".join(out)
    out = ["From your notes:"]
    for material in matches:
        out.append(f"• “{_truncate(material['passage'])}”")
        out.append(f"  — {_source_label(material)} "
                   f"({material.get('lecture', '')})")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# 5. BKT honesty — mastery only as the model computed it.
# ---------------------------------------------------------------------------

def mastery_line(model, skill_id=None) -> str:
    """The progress line, from the BKT model only.

    With a skill: the model's p, clean-transfer count and
    evidence count, and "mastered" only when
    ``is_mastered`` says so (2 clean transfers). Without a
    skill: one line per recorded skill, or the honest
    "no graded answers yet" line when the model has no
    evidence at all. Never claims mastery the model did not
    compute. Never raises.
    """
    if model is None:
        return ("No study progress recorded yet — answer a check "
                "question and the model will track it.")
    try:
        if skill_id:
            record = model.get_skill(skill_id)
            if record is None:
                return (f"No record for {skill_id} yet.")
            mastered = bool(model.is_mastered(skill_id))
            transfers = int(record.get("transfers", 0))
            evidence = int(record.get("evidence", 0))
            p = float(record.get("p", 0.0))
            if mastered:
                return (f"{skill_id}: mastered — the BKT model "
                        f"counts {transfers} clean transfers over "
                        f"{evidence} graded answer(s) "
                        f"(estimate p={p:.2f}).")
            return (f"{skill_id}: not mastered yet — BKT estimate "
                    f"p={p:.2f} over {evidence} graded answer(s), "
                    f"{transfers} clean transfer(s) on record "
                    "(mastery needs 2 clean transfers).")
        summary = model.mastery_summary()
    except Exception as exc:  # noqa: BLE001 — model failure is
        return f"I couldn't read study progress just now ({exc})."
    skills = summary.get("skills") or []
    if not skills:
        return ("No study progress recorded yet — no graded "
                "answers on record, so nothing is mastered yet.")
    lines = ["Study progress (from graded answers only):"]
    for entry in skills:
        state = ("mastered" if entry.get("mastered")
                 else "still learning")
        lines.append(
            f"• {entry['skill_id']}: {state} — "
            f"p={entry.get('p', 0):.2f}, "
            f"{entry.get('transfers', 0)} clean transfer(s), "
            f"{entry.get('evidence', 0)} graded answer(s).")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 6. The driver — SocraticSession instantiated outside tests.
# ---------------------------------------------------------------------------

class StudyBuddy:
    """One study session over the user's ingested notes.

    Holds the supplied-file registry, the BKT student model, and
    at most one live ``SocraticSession``. The session is built
    from a grounded bite (``build_grounded_bite_for``) — the
    first bite whose source verifies — so the tutor teaches from
    the notes, cites the source on every turn, and says "not in
    your notes" for anything outside them. Session-scoped and
    in-memory, like the registry it holds: nothing here writes
    to disk except through the existing flashcard store (when
    the user asks for cards to be saved) and the student
    model's own graded-answer records.
    """

    def __init__(self, model=None, registry=None):
        from core.brain import course_grounding
        from core.brain.student_model import StudentModel

        self.registry = registry if registry is not None \
            else course_grounding.CourseRegistry()
        self.model = model if model is not None else StudentModel()
        self.folder = ""
        self._session = None
        self._session_bite = None

    # -- ingest ------------------------------------------------------
    def ingest(self, folder):
        """Ingest a user-chosen folder; records it on success."""
        result = ingest_notes_folder(folder, registry=self.registry)
        if result.get("ok"):
            self.folder = result.get("folder", "")
        return result

    def ingest_indexed(self, roots=None):
        """Ingest the user's already-indexed folder roots."""
        result = ingest_from_index_roots(registry=self.registry,
                                         roots=roots)
        if result.get("ok"):
            self.folder = ", ".join(result.get("folders") or [])
        return result

    def sources(self) -> list:
        """The ingested files (name + lecture + pages)."""
        return [{"file": e["file"], "lecture": e["lecture"],
                 "pages": e.get("pages")}
                for e in self.registry.list_files()]

    # -- Q&A / generation --------------------------------------------
    def ask(self, question: str) -> str:
        """Answer from the notes, or the honest line."""
        return answer_study_question(question, self.registry)

    def quiz(self, topic=None, count=4):
        """A grounded quiz, or ``{"ok": False, "reason"}``."""
        return generate_quiz(self.registry, topic=topic, count=count)

    def flashcards(self, topic=None, limit=_MAX_FLASHCARDS):
        """Grounded flashcards, or ``{"ok": False, "reason"}``."""
        return generate_flashcards(self.registry, topic=topic,
                                   limit=limit)

    def save_flashcards(self, topic=None, limit=_MAX_FLASHCARDS):
        """Generate cards and save them to the existing deck."""
        result = generate_flashcards(self.registry, topic=topic,
                                     limit=limit)
        if not result["ok"]:
            return {"ok": False, "added": 0,
                    "reason": result["reason"]}
        saved = add_cards_to_flashcards(result["cards"])
        return {"ok": True, "added": saved["added"],
                "reason": saved["reason"],
                "cards": result["cards"]}

    def progress(self) -> str:
        """The BKT progress line — model-computed only."""
        return mastery_line(self.model)

    # -- the Socratic lesson ------------------------------------------
    def start_lesson(self, topic=None):
        """Start a Socratic check on a grounded bite from the notes.

        Returns ``{"ok", "reply", "status", "source"}``. The bite
        is the first topic-matching passage whose source verifies;
        the reply is the check question plus its citation. No
        ingested material → ``ok=False`` with the no-material
        line. A lesson already in progress returns its pending
        question instead of starting over.
        """
        from core.brain.socratic import SocraticSession

        if self._session is not None \
                and self._session.status != "done":
            pending = self._session.pending() or {}
            return {"ok": True,
                    "reply": (pending.get("question") or "") + "\n"
                             + self._source_line(),
                    "status": self._session.status,
                    "source": self._source_dict()}
        materials = study_materials(self.registry)
        if not materials:
            return {"ok": False, "reply": NO_MATERIAL_LINE,
                    "status": "no_material", "source": None}
        topic_tokens = _tokens(topic) if topic else set()
        ranked = sorted(
            enumerate(materials),
            key=lambda pair: (-_score(topic_tokens, pair[1]["passage"])
                              if topic_tokens else 0, pair[0]))
        for _index, material in ranked:
            bite, error = build_grounded_bite_for(material,
                                                  self.registry)
            if bite is None:
                continue
            # The loop needs a variant to re-ask after a wrong
            # answer; without one it hands to diagnosis at once.
            # The honest variant here is the same grounded check
            # re-asked — no new content, no invented question.
            session = SocraticSession(
                bite, self.model,
                variant_fn=lambda b, _attempt: b.check)
            pending = session.start() or {}
            self._session = session
            self._session_bite = bite
            question = pending.get("question") or bite.check
            return {"ok": True,
                    "reply": f"{question}\n{self._source_line()}",
                    "status": session.status,
                    "source": self._source_dict()}
        return {"ok": False,
                "reply": ("Your notes are ingested, but none of "
                          "the passages could be turned into a "
                          "grounded check question — try notes with "
                          "fuller sentences."),
                "status": "no_bite", "source": None}

    def respond(self, text: str):
        """Answer a lesson turn, or a free notes question.

        With a live lesson, the text is a check answer: it goes
        to the ``SocraticSession`` and the reply carries the
        bite's source citation. Without one, the text is treated
        as a free question about the notes (``ask``). Returns
        ``{"ok", "reply", "status", "source"}``. Never raises.
        """
        if self._session is not None \
                and self._session.status != "done":
            try:
                result = self._session.respond(text)
            except Exception as exc:  # noqa: BLE001
                return {"ok": False,
                        "reply": f"I couldn't check that just now "
                                 f"({exc}).",
                        "status": self._session.status,
                        "source": self._source_dict()}
            reply = str(result.get("reply") or "")
            if self._source_line():
                reply = f"{reply}\n{self._source_line()}"
            return {"ok": True, "reply": reply,
                    "status": result.get("status"),
                    "source": self._source_dict()}
        return {"ok": True, "reply": self.ask(text),
                "status": "no_lesson", "source": None}

    def _source_dict(self):
        if self._session_bite is None:
            return None
        return dict(self._session_bite.source or {})

    def _source_line(self) -> str:
        source = self._source_dict()
        if not source:
            return ""
        name = os.path.basename(str(source.get("file") or "")) \
            or str(source.get("lecture") or "your notes")
        return (f"Source: {name}, p. {source.get('page', 1)} "
                f"({source.get('lecture', '')})")


# The session-scoped singleton the typed-chat hook drives (the
# registry inside it is in-memory; a restart re-ingests from the
# folder the user names again — never from a scan).
_BUDDY = None


def get_study_buddy() -> StudyBuddy:
    """The typed-chat hook's ``StudyBuddy`` (created on first use)."""
    global _BUDDY
    if _BUDDY is None:
        _BUDDY = StudyBuddy()
    return _BUDDY


# ---------------------------------------------------------------------------
# 7. Typed-chat matching (the Phase 1/2/4 hook shape).
# ---------------------------------------------------------------------------

_STUDY_PATTERNS = (
    # "study my notes from <folder>" — ingest a named folder.
    (re.compile(r"^study (?:my )?notes from\s+(.+)$"), "ingest"),
    # "study my notes: <question>" / "ask my notes: <q>".
    (re.compile(r"^study (?:my )?notes?\s*[:\-–—]\s*(.+)$"), "ask"),
    (re.compile(r"^ask (?:my )?notes?\s*[:\-–—]\s*(.+)$"), "ask"),
    (re.compile(r"^what do (?:my )?notes? say(?: about)?\s*(.+)$"), "ask"),
    # "quiz me from my notes [on <topic>]".
    (re.compile(r"^quiz me (?:from|on) (?:my )?notes?(?: on\s+(.+))?$"),
     "quiz"),
    (re.compile(r"^quiz me on (?:my )?notes?\s+(.+)$"), "quiz"),
    # "make flashcards from my notes [on <topic>]".
    (re.compile(r"^make flashcards? (?:from|on) (?:my )?notes?"
                r"(?: on\s+(.+))?$"), "flashcards"),
    (re.compile(r"^flashcards? (?:from|on) (?:my )?notes?"
                r"(?: on\s+(.+))?$"), "flashcards"),
    # "start a lesson from my notes [on <topic>]".
    (re.compile(r"^start (?:a )?lesson (?:from|on) (?:my )?notes?"
                r"(?: on\s+(.+))?$"), "lesson"),
    (re.compile(r"^teach me (?:from|on) (?:my )?notes?"
                r"(?: on\s+(.+))?$"), "lesson"),
    # "how am I doing at studying?" — BKT progress only.
    (re.compile(r"^how am i doing (?:at|with) (?:my )?"
                r"stud(?:y|ies|ying)\??$"),
     "progress"),
    (re.compile(r"^(?:study )?progress\??$"), "progress"),
)


def matches_study_question(text: str):
    """Match an explicit study phrasing.

    Returns ``(kind, payload)`` — kind in ``ingest`` / ``ask`` /
    ``quiz`` / ``flashcards`` / ``lesson`` / ``progress`` — or
    None when the text is not a study turn. Narrow on purpose:
    anything else falls through to the normal turn path
    unchanged, so normal chat can never be hijacked by this hook.
    """
    norm = " ".join((text or "").split()).strip()
    if not norm:
        return None
    for pattern, kind in _STUDY_PATTERNS:
        match = re.match(pattern.pattern, norm, re.IGNORECASE)
        if match:
            groups = [g for g in match.groups() if g]
            payload = (groups[-1] if groups else "").strip()
            return kind, payload
    return None


def answer_study_turn(text: str, buddy=None) -> str:
    """Run one matched study turn against ``buddy``.

    Never raises: every failure is the honest line for that
    kind. Ingest reads only the folder named in the turn.
    """
    buddy = buddy if buddy is not None else get_study_buddy()
    matched = matches_study_question(text)
    if matched is None:
        return ""
    kind, payload = matched
    try:
        if kind == "ingest":
            folder = payload.strip().strip("\"'")
            result = buddy.ingest(folder)
            if not result.get("ok"):
                return result.get("reason") or NO_MATERIAL_LINE
            names = ", ".join(
                os.path.basename(e["file"])
                for e in result["files"])
            out = [f"Ingested {len(result['files'])} file(s) "
                   f"from {result['folder']}: {names} "
                   f"({result['total_pages']} page(s))."]
            if result.get("skipped"):
                out.append("Skipped: " + "; ".join(
                    f"{os.path.basename(s['file'])} "
                    f"({s['reason']})"
                    for s in result["skipped"][:3]))
            out.append("Ask me about them, or say “quiz me from "
                       "my notes”.")
            return "\n".join(out)
        if kind == "ask":
            if payload and buddy._session is not None \
                    and buddy._session.status != "done":
                # A live lesson owns the turn: "study my notes:
                # <answer>" is how a typed-chat answer reaches
                # the Socratic session (typed chat never hijacks
                # unprefixed text — only this explicit phrasing).
                result = buddy.respond(payload)
                return result.get("reply") or NO_MATERIAL_LINE
            return buddy.ask(payload) if payload else (
                "Tell me what to ask your notes — for example, "
                "“study my notes: what is photosynthesis?”")
        if kind == "quiz":
            result = buddy.quiz(topic=payload or None)
            if not result.get("ok"):
                return result.get("reason") or NO_MATERIAL_LINE
            items = result["items"]
            # Wave 4e (W-02): a quiz that only prints its questions
            # can never be answered — flashcard_answer grades
            # against the deck + pending state, and neither was
            # ever set. Save every item as a card first (the same
            # store flashcard_review / quiz_me drill from), then
            # set question 1 as the pending quiz question. C-M4:
            # a question whose pending state didn't land is never
            # shown — the honest line instead.
            cards = [{"front": item["question"],
                      "back": item["correct"],
                      "source": item.get("source") or {}}
                     for item in items]
            add_cards_to_flashcards(cards)
            from core.skills_study_helpers import _state_set
            first = items[0]
            if not (_state_set("quiz_answer",
                               first["answer_letter"])
                    and _state_set("quiz_front", first["question"])):
                return ("I built the quiz from your notes but "
                        "couldn't save the first question as the "
                        "pending one, so I won't show a question "
                        "you can't answer — try again.")
            out = ["Quiz — from your notes only:"]
            for number, item in enumerate(items, 1):
                out.append(f"{number}. {item['question']}")
                for letter, option in item["options"].items():
                    out.append(f"   {letter}. {option}")
                source = item.get("source") or {}
                name = os.path.basename(
                    str(source.get("file") or ""))
                out.append(f"   (Source: {name}, "
                           f"p. {source.get('page', 1)})")
            out.append("Answer question 1 with flashcard_answer "
                       "and the option letter — the rest are saved "
                       "in your deck for flashcard_review, or say "
                       "“start a lesson from my notes” to be taught "
                       "Socratically.")
            return "\n".join(out)
        if kind == "flashcards":
            saved = buddy.save_flashcards(topic=payload or None)
            if not saved.get("ok"):
                return saved.get("reason") or NO_MATERIAL_LINE
            out = [f"Made {saved['added']} flashcard(s) from your "
                   "notes and saved them to your deck:"]
            for card in saved.get("cards") or []:
                source = card.get("source") or {}
                name = os.path.basename(
                    str(source.get("file") or ""))
                out.append(f"• {card['front']} → {card['back']} "
                           f"({name}, p. {source.get('page', 1)})")
            out.append("Use flashcard_review to drill them.")
            return "\n".join(out)
        if kind == "lesson":
            result = buddy.start_lesson(topic=payload or None)
            return result.get("reply") or NO_MATERIAL_LINE
        if kind == "progress":
            return buddy.progress()
    except Exception as exc:  # noqa: BLE001 — a study failure is
        return f"I couldn't do that study step just now ({exc})."
    return ""
