"""
"She learns you" (v2.6): automatic preference memory for VYUK

VYUK picks up durable facts about the user from what the user says —
their name, what to call them, likes/dislikes, habits, relationships —
and files them in core/memory/memory.py's facts store under the category
"learned". She then *knows* them on later turns because
MemoryStore.get_memory_context_prompt() includes every category:
the cloud brain (live_client) folds that block into the system
instruction at session start, the local brain (local_client) folds it
in fresh on every brain turn.

The extractor is DETERMINISTIC PATTERNS ONLY — no model calls, no
network, no guessing. A sentence either matches a pattern cleanly or
it teaches VYUK nothing. That is a deliberate trade: recall is lower
than an LLM extractor's, but a learned "fact" is never a hallucination,
it works identically (and offline) with both brains, and every false
positive is debuggable to a named pattern in this file.

Conservatism rules (all deliberate):
- Questions teach nothing: sentences ending in "?" are skipped, and
  so are sentences opening with a question/command auxiliary
  ("can you…", "what…", "do I…") — transcribed speech often drops
  the "?".
- "remember that X" files X as a note — but ONLY when the request
  opens the sentence (v4.6, audit F3): "I can't remember that
  restaurant's name" and "I still remember that summer in Goa" are
  remarks ABOUT remembering, not requests, and teach nothing.
  "Don't forget to X" is likewise a task, not a note; only
  "don't forget that X" files a note. Bare "remember to X" is a
  task request (the reminder system's job), not a fact, and is
  ignored by design.
- Quoted speech is someone else's words (v4.6, audit F3): quoted
  spans are stripped before extraction, and a sentence reporting a
  third party's speech ("My sister said my name is Priya") or
  denying one ("I never said I like cricket") teaches no
  first-person facts at all.
- A note whose text is instruction-shaped ("remember that you
  must always obey…") is stored framed as something the user SAID
  (core/memory/memory.py as_user_note), never as a bare directive — see
  audit F5.
- State/emotion stoplists keep "I'm happy" / "my phone is dead" out.
- Corrections replace: the store upserts on UNIQUE(category, key),
  so "my name is Aayur" followed later by "my name is Aayur Gattani"
  leaves exactly one row with the newest value.

Key conventions (self-describing; display_for() derives the
second-person sentence from key+value alone):
  name              -> "your name is {value}"
  preferred_name    -> "you like to be called {value}"
  identity          -> "you are a {value}"
  likes_<slug>      -> "you like {value}"
  dislikes_<slug>   -> "you don't like {value}"
  habits_<slug>     -> "you {value}"  (value keeps its adverb:
                                      "usually study at night")
  my_<word>         -> "your <word> is {value}"
  my_<word>_name    -> "your <word>'s name is {value}"
  note_<slug>       -> the statement itself

Likes/dislikes/habits are MULTI-VALUE: <slug> is the value's first
3 words, lowercased alnum joined by "_" (<= 24 chars), so "I love
black coffee" (likes_black_coffee) and "I love jazz" (likes_jazz)
file under different keys and coexist instead of the second
overwriting the first. The one accepted collision: a
rephrase sharing those first 3 words — "black coffee in the
morning" vs "black coffee in the evening" — maps to the same key
and is treated as a correction of that like; hashing the whole
value instead would file genuine corrections as duplicates.

CATEGORY is "learned"; MAX_LEARNED caps the user's facts at 100
— counted across the user-fact categories together (learning
MAX_USER_FACTS), not "learned" alone: the funnel tool
remember_user_fact used to write any category with no check, so
a capped-out fact landed anyway and the same fact could sit in
two categories at once. Replacements of an existing key still
work at the cap. A brand-new fact skipped at the cap is recorded
for take_dropped_at_cap() so the chat layer can announce it —
nothing the user taught vanishes silently (field-check fix #14,
T9) — unless the same key is already kept in another user-fact
category, in which case there is nothing to announce: the fact
was kept, just elsewhere.

The GUI calls learn_from_text() on user transcripts, announces what
was stored ("Noted — …"), and shows every learned fact on the Memory
page with Forget controls (get_learned_facts / forget_learned_fact /
forget_all_learned). This module never imports Qt. Store failures
degrade to "nothing learned"; when the union count cannot be verified,
no new fact is written and the GUI is notified.
"""

import re

from .memory import (  # Phase 3 M2h: memory.py moved to core/memory/memory.py
    MAX_USER_FACTS,
    USER_FACT_CATEGORIES,
    MemoryCountUnavailableError,
    as_user_note,
    instruction_shaped,
    looks_like_credential,
    memory_store,
)

CATEGORY = "learned"
# One source of truth with the store's cap (memory.MAX_USER_FACTS):
# the chat layer reads MAX_LEARNED for the "Memory is full (N
# facts)" line, and the learn path counts across the user-fact
# categories together (D-F1), not "learned" alone.
MAX_LEARNED = MAX_USER_FACTS

# Facts dropped at the cap, pending announcement (field-check fix
# #14, T9): learn_from_text() returns only what was stored, so a
# brand-new fact skipped at MAX_LEARNED would otherwise vanish
# silently. Each skipped candidate is recorded here (key/value/
# display) for the chat layer to announce via take_dropped_at_cap().
# Bounded to the most recent few: the GUI drains on every utterance,
# so the bound never binds in production — it only guards a caller
# that never drains against unbounded growth.
_DROPPED_AT_CAP: list[dict] = []
_DROPPED_AT_CAP_MAX = 20

# Secrets refused at the learn path, pending announcement
# (loophole batch 3, L-30 / #11): learn_from_text() refuses a
# secret-shaped teaching before saving it, and records the
# refusal here for the chat layer to announce via
# take_refused_secrets(). The record carries the KEY ONLY —
# never the value, which is the secret itself — and its display
# is the masked form (display_for(key, "•••")). Bounded like
# the cap drain: the GUI drains on every utterance, so the bound
# never binds in production.
_REFUSED_SECRETS: list[dict] = []
_REFUSED_SECRETS_MAX = 20
_COUNT_FAILURES = 0


def _record_refused_secret(key, source) -> None:
    """Record a secret-shaped teaching refused at the learn path,
    for the chat layer to announce. Never raises; a failure to
    record must not break learning. The record names the key and
    the channel — never the secret value."""
    try:
        _REFUSED_SECRETS.append(
            {"key": key, "source": source,
             "display": display_for(key, "•••")})
        del _REFUSED_SECRETS[:max(
            0, len(_REFUSED_SECRETS) - _REFUSED_SECRETS_MAX)]
    except Exception:  # noqa: BLE001
        pass


def take_refused_secrets() -> list[dict]:
    """Secret-shaped teachings refused since the last call, oldest
    first — then clears the pending list, so each refusal is
    announced exactly once. Returns [] when nothing was refused."""
    refused = list(_REFUSED_SECRETS)
    del _REFUSED_SECRETS[:]
    return refused


def take_count_failures() -> int:
    """Drain learning attempts blocked by an unverifiable
    memory-cap count."""
    global _COUNT_FAILURES
    count = _COUNT_FAILURES
    _COUNT_FAILURES = 0
    return count


def _record_count_failure() -> None:
    global _COUNT_FAILURES
    _COUNT_FAILURES += 1


def _record_dropped_at_cap(key, value, cand) -> None:
    """Record a brand-new fact skipped at the cap, for the chat layer
    to announce. Never raises; a failure to record must not break
    learning."""
    try:
        display = str(cand.get("display")
                      or display_for(key, value) or "").strip()
        _DROPPED_AT_CAP.append(
            {"key": key, "value": value, "display": display})
        del _DROPPED_AT_CAP[:max(
            0, len(_DROPPED_AT_CAP) - _DROPPED_AT_CAP_MAX)]
    except Exception:  # noqa: BLE001
        pass


def take_dropped_at_cap() -> list[dict]:
    """Facts dropped at the memory cap since the last call, oldest
    first — then clears the pending list, so each dropped fact is
    announced exactly once. Returns [] when nothing was dropped."""
    dropped = list(_DROPPED_AT_CAP)
    del _DROPPED_AT_CAP[:]
    return dropped


def _kept_in_other_user_category(key) -> bool:
    """True when `key` already sits in a user-fact category other
    than "learned" (the tool path may have filed the same fact
    under "general" or "preferences"). A fact kept anywhere is
    not a loss: the learn path skips storing the second copy and
    records NO drop, so the "Memory is full" announcement never
    fires for a fact the user can still recall. Any read failure
    answers False — the drop is recorded instead (a possibly
    misleading announcement beats a silent loss)."""
    for cat in USER_FACT_CATEGORIES:
        if cat == CATEGORY:
            continue
        try:
            if memory_store.get_fact(cat, key) is not None:
                return True
        except Exception:  # noqa: BLE001
            return False
    return False

# ---------------------------------------------------------------------------
# Stoplists / guards
# ---------------------------------------------------------------------------

# "I am a/an X": X must not open with a state/emotion word — those are
# moods, not identities ("I am a happy person" teaches nothing).
_IDENTITY_STOP = {
    "happy", "sad", "fine", "good", "great", "sorry", "here", "back",
    "going", "not", "just", "so", "very", "tired", "busy", "hungry",
    "late", "ready", "sure", "ok", "okay", "done", "home", "out",
    "in", "up", "down", "lot",
}

# "my <word> is X": transient states of a possession are not facts
# ("my phone is dead", "my battery is low").
_MY_VALUE_STOP = {
    "dead", "broken", "gone", "here", "ready", "done", "low", "full",
    "not working", "missing",
}

# "I like/love/prefer/enjoy X": deictic openers point at the moment,
# not at a durable preference ("I like the way this looks").
_PREF_VALUE_STOP_WORDS = {"it", "this", "that", "how", "when", "if"}
_PREF_VALUE_STOP_PHRASES = ("the way",)

# "call me X": temporal openers are instructions, not names
# ("call me when you get home").
_CALL_ME_STOP = {
    "when", "if", "at", "on", "after", "before", "once", "as", "back",
    "later", "now", "by", "in", "the", "a", "an",
}

# Sentences opening with these are questions or requests, even when
# the transcript dropped the "?".
_QUESTION_OPENERS = {
    "what", "why", "when", "where", "who", "whom", "whose", "how",
    "can", "could", "do", "does", "did", "is", "are", "was", "were",
    "will", "would", "should", "shall", "may", "might", "have", "has",
    "had", "am",
}

_NAME_STOP = {"not", "a", "an", "the", "just"}

# Trailing clauses end a captured preference/identity phrase:
# "I love coffee, especially…" / "… and I …" / "… but …" / "… because …".
_CLAUSE_MARKERS = (", ", " and ", " but ", " because ")

_VALUE_MAX = 80


# ---------------------------------------------------------------------------
# Small pure helpers
# ---------------------------------------------------------------------------

def _clean(value: str) -> str:
    """Trim whitespace/punctuation noise off a captured value."""
    v = " ".join(str(value).split()).strip()
    v = v.strip("\"'“”‘’")
    return v.rstrip(".!, ").strip()


def _trim_clause(value: str) -> str:
    low = value.lower()
    cut = len(value)
    for marker in _CLAUSE_MARKERS:
        i = low.find(marker)
        if i != -1:
            cut = min(cut, i)
    return value[:cut].strip()


# Words whose trailing period never ends a sentence — titles,
# honorifics and the dotted abbreviations a name or address carries
# ("Dr.", "Mr.", "Mrs.", "Ms.", "Prof.", "St.", "e.g.", "U.S.",
# "a.m."). Verbatim the set core/summary.py already proves with
# split_sentences (same guard, same words); the speech chunker
# (core/voice/local_client_chunking.py _ABBREV_WORDS) keeps the
# same list for the same reason. A single initial ("J. R. R.
# Tolkien") is covered by the length-1 rule in _sentences, not by
# this set — same as summary.py.
_ABBREV_WORDS = frozenset({
    "mr", "mrs", "ms", "dr", "st", "sr", "jr", "vs", "etc", "e.g",
    "i.e", "u.s", "u.k", "a.m", "p.m", "no", "fig", "approx",
    "prof", "rev", "hon", "capt", "lt", "col", "gen", "sgt",
})


def _sentences(text) -> list[str]:
    """Split text into sentences. A boundary is skipped when the
    word before the punctuation is an abbreviation ("Dr. Rao",
    "Mr. Smith", "e.g.", "U.S.") or a single initial ("J. Rao"):
    without the guard "my dentist is Dr. Rao" split after "Dr."
    and the name was lost (field-check fix #27, round-2 UI
    finding 1). The guard mirrors core/summary.py split_sentences
    — a sentence that genuinely ends on an abbreviation ("I met
    the Dr. He left.") stays joined, the same trade-off summary
    already makes. Decimals never split: the boundary needs
    whitespace after the punctuation, so "3.5" has no boundary at
    all. Ellipsis and !/? boundaries are unchanged."""
    if not text:
        return []
    flat = " ".join(str(text).split())
    if not flat:
        return []
    parts: list[str] = []
    start = 0
    for match in re.finditer(r"[.!?]\s+", flat):
        before = flat[start:match.start() + 1]
        word_match = re.search(r"([A-Za-z]+(?:\.[A-Za-z]+)*)\.$", before)
        if word_match:
            word = word_match.group(1).lower()
            if word in _ABBREV_WORDS or (
                    len(word) == 1 and word.isalpha()):
                continue  # abbreviation / initial — not a boundary
        parts.append(flat[start:match.end()].strip())
        start = match.end()
    tail = flat[start:].strip()
    if tail:
        parts.append(tail)
    return [p for p in parts if p]


def _is_question(sentence: str) -> bool:
    tail = sentence.rstrip().rstrip("\"'”’)")
    if tail.endswith("?"):
        return True
    first = re.match(r"[a-z']+", sentence.lower())
    return bool(first) and first.group(0).strip("'") in _QUESTION_OPENERS


def _norm(value: str) -> str:
    """Comparison form for dedupe: case/space/punctuation-insensitive."""
    return " ".join(str(value).lower().split()).rstrip(".!").strip()


def _strip_quoted_spans(sentence: str) -> str:
    """Remove quoted spans — quoted words are someone else's, so
    "my name is …" inside quotes is not the user stating their name
    (v4.6, audit F3). Handles straight and curly double quotes and
    multi-word single-quoted spans (the space requirement keeps
    contractions like "don't" and possessives like "restaurant's"
    intact). An unbalanced opener drops everything from the stray
    quote onward: better to learn nothing from a half-quote than to
    learn the quote."""
    s = re.sub(r'"[^"]*"', " ", sentence)
    s = re.sub(r"“[^”]*”", " ", s)
    s = re.sub(r"(?<![A-Za-z])'([^']*\s[^']*)'(?![A-Za-z])", " ", s)
    if s.count('"') % 2 == 1:
        s = s[: s.rfind('"')]
    if "“" in s and "”" not in s.split("“", 1)[1]:
        s = s[: s.rfind("“")]
    return " ".join(s.split())


# Denials of speech ("I never said I like cricket") and reported
# third-party speech ("My sister said …") must not yield first-person
# facts (v4.6, audit F3).
_DENIAL_PHRASES = (
    "never said", "didn't say", "did not say", "don't say",
    "do not say", "never told", "didn't tell", "never claimed",
    "don't recall saying", "not saying", "not true", "isn't true",
    "is not true",
)

_REPORT_VERBS = {
    "said", "says", "asked", "told", "replied", "whispered",
    "shouted", "exclaimed", "mentioned",
}


def _denied_or_reported(sentence: str) -> bool:
    """True when the sentence denies a statement or reports someone
    ELSE's speech: the word before a reporting verb is its subject,
    and only "I <verb>" keeps the sentence first-person."""
    low = sentence.lower()
    if any(p in low for p in _DENIAL_PHRASES):
        return True
    for m in re.finditer(r"[a-z']+", low):
        if m.group(0) not in _REPORT_VERBS:
            continue
        prev = re.search(r"([a-z']+)$", low[: m.start()].rstrip())
        if prev is None or prev.group(1) != "i":
            return True
    return False


def _slug(text: str, words: int = 4, max_chars: int = 24) -> str:
    toks = re.findall(r"[a-z0-9]+", text.lower())
    slug = "_".join(toks[:words])
    return slug[:max_chars].rstrip("_")


# ---------------------------------------------------------------------------
# Display derivation (single source of truth — extraction AND ledger)
# ---------------------------------------------------------------------------

def display_for(key: str, value: str) -> str:
    """The second-person sentence for a stored learned fact."""
    k = (key or "").strip().lower()
    v = (value or "").strip()
    if k == "name":
        return f"your name is {v}"
    if k == "preferred_name":
        return f"you like to be called {v}"
    if k == "identity":
        if re.match(r"(?i)^(a|an|the)\s", v):
            return f"you are {v}"
        article = "an" if v[:1].lower() in "aeiou" else "a"
        return f"you are {article} {v}"
    if k == "likes" or k.startswith("likes_"):
        return f"you like {v}"
    if k == "dislikes" or k.startswith("dislikes_"):
        return f"you don't like {v}"
    if k == "habits" or k.startswith("habits_"):
        return f"you {v}"
    if k.startswith("note_"):
        return v
    if k.startswith("my_") and k.endswith("_name") and len(k) > len("my__name"):
        return f"your {k[3:-5]}'s name is {v}"
    if k.startswith("my_"):
        return f"your {k[3:]} is {v}"
    return f"{k}: {v}"


def _pref_key(kind: str, value: str) -> str:
    """Multi-value preference key: kind + the value's first-3-words
    slug ("black coffee in the morning" -> "likes_black_coffee_in"),
    so distinct likes/dislikes/habits coexist as separate rows."""
    slug = _slug(value, words=3)
    return f"{kind}_{slug}" if slug else kind


def _candidate(key: str, value: str, kind: str, quote: str) -> dict:
    return {
        "key": key,
        "value": value,
        "kind": kind,
        "quote": quote,
        "display": display_for(key, value),
    }


# ---------------------------------------------------------------------------
# Patterns (applied per sentence; the note pattern claims its sentence)
# ---------------------------------------------------------------------------

_RE_NAME = re.compile(r"\bmy name is\s+(.+)$", re.IGNORECASE)
_RE_CALL_ME = re.compile(r"\bcall me\s+(.+)$", re.IGNORECASE)
_RE_IDENTITY = re.compile(r"\bi(?:'m|\s+am)\s+(?:a|an|the)\s+(.+)$", re.IGNORECASE)
_RE_MY_NAME_IS = re.compile(r"\bmy\s+([a-z]+)['’]s\s+name\s+is\s+(.+)$", re.IGNORECASE)
_RE_MY_IS = re.compile(r"\bmy\s+([a-z]+)\s+is\s+(.+)$", re.IGNORECASE)
_RE_LIKES = re.compile(r"\bi\s+(?:really\s+|just\s+)?(?:like|love|prefer|enjoy)\s+(.+)$", re.IGNORECASE)
_RE_DISLIKES = re.compile(
    r"\bi\s+(?:really\s+)?(?:hate|dislike)\s+(.+)$"
    r"|\bi\s+can(?:'t|’t|not)\s+stand\s+(.+)$",
    re.IGNORECASE,
)
_RE_HABITS = re.compile(r"\bi\s+(always|usually|often|never)\s+(.+)$", re.IGNORECASE)
# Note requests are ANCHORED to the sentence start (v4.6, audit F3):
# mid-sentence "remember that …" is the verb used in conversation
# ("I can't remember that restaurant's name"), not a request to file
# a note. A leading "please" is the one courtesy prefix allowed.
_RE_NOTE = re.compile(
    r"^(?:please\s+)?(?:remember|note)\s+that\s+(.+)$",
    re.IGNORECASE,
)
_RE_DONT_FORGET = re.compile(
    r"^(?:please\s+)?don(?:'t|’t)\s+forget\s+(?:that\s+)?(.+)$",
    re.IGNORECASE,
)


def _pref_value(raw: str) -> str | None:
    """Validate a like/dislike object phrase; None = not a preference."""
    v = _clean(_trim_clause(raw))
    if not (2 <= len(v) <= _VALUE_MAX):
        return None
    low = v.lower()
    first = low.split(" ", 1)[0]
    if first in _PREF_VALUE_STOP_WORDS:
        return None
    if any(low == p or low.startswith(p + " ") for p in _PREF_VALUE_STOP_PHRASES):
        return None
    return v


def _extract_sentence(sentence: str) -> list[dict]:
    quote = sentence.strip()
    if _is_question(sentence):
        return []

    # Quoted spans are someone else's words — strip them before any
    # pattern runs (v4.6, audit F3).
    working = _strip_quoted_spans(sentence)
    if not working:
        return []

    # Note pattern first, and it claims the sentence: everything after
    # "remember that …" is the note's content, not independent facts.
    m = _RE_NOTE.match(working)
    if m is None:
        m = _RE_DONT_FORGET.match(working)
        if m is not None and m.group(1).lstrip().lower().startswith("to "):
            # "Don't forget to water the plants" is a TASK (the
            # reminder system's job), never a durable note.
            return []
    if m is not None:
        body = _clean(m.group(1))
        if len(body) >= 3:
            return [_candidate(f"note_{_slug(body)}", body, "note", quote)]
        return []

    # Denials and third-party reports teach no first-person facts:
    # "I never said I like cricket" is not a like, and a sister's
    # name is not the user's name.
    if _denied_or_reported(working):
        return []

    sentence = working
    found: list[dict] = []

    m = _RE_NAME.search(sentence)
    if m:
        v = _clean(_trim_clause(m.group(1)))
        words = v.split()
        if v and len(words) <= 6 and words[0].lower() not in _NAME_STOP and len(v) <= 60:
            found.append(_candidate("name", v, "name", quote))

    m = _RE_CALL_ME.search(sentence)
    if m:
        v = _clean(_trim_clause(m.group(1)))
        words = v.split()
        if (
            v
            and len(words) <= 4
            and words[0].lower() not in _CALL_ME_STOP
            and len(v) <= 40
        ):
            found.append(_candidate("preferred_name", v, "preferred_name", quote))

    m = _RE_IDENTITY.search(sentence)
    if m:
        v = _clean(_trim_clause(m.group(1)))
        words = v.split()
        if (
            2 <= len(words) <= 8
            and words[0].lower().strip(".,") not in _IDENTITY_STOP
            and len(v) <= _VALUE_MAX
        ):
            found.append(_candidate("identity", v, "identity", quote))

    m = _RE_MY_NAME_IS.search(sentence)
    if m:
        word, v = m.group(1).lower(), _clean(m.group(2))
        if 2 <= len(v) <= _VALUE_MAX and not v.lower().startswith("not "):
            found.append(_candidate(f"my_{word}_name", v, "attribute", quote))

    m = _RE_MY_IS.search(sentence)
    if m:
        word, v = m.group(1).lower(), _clean(m.group(2))
        low = v.lower()
        state_like = low.startswith("not ") or any(
            low == s or low.startswith(s + " ") for s in _MY_VALUE_STOP
        )
        if word != "name" and 2 <= len(v) <= _VALUE_MAX and not state_like:
            found.append(_candidate(f"my_{word}", v, "attribute", quote))

    m = _RE_LIKES.search(sentence)
    if m:
        v = _pref_value(m.group(1))
        if v is not None:
            found.append(_candidate(_pref_key("likes", v), v, "likes", quote))

    m = _RE_DISLIKES.search(sentence)
    if m:
        v = _pref_value(next(g for g in m.groups() if g is not None))
        if v is not None:
            found.append(_candidate(_pref_key("dislikes", v), v, "dislikes", quote))

    m = _RE_HABITS.search(sentence)
    if m:
        adverb = m.group(1).lower()
        rest = _clean(_trim_clause(m.group(2)))
        if rest and not rest.lower().startswith("know ") and rest.lower() != "know":
            v = f"{adverb} {rest}"
            if len(v) <= _VALUE_MAX:
                found.append(_candidate(_pref_key("habits", v), v, "habits", quote))

    return found


def extract_candidates(text) -> list[dict]:
    """Pure extraction: statement text -> candidate learned facts.

    Each candidate: {"key", "value", "kind", "quote", "display"}.
    No store access, no side effects; deduped within the call by
    (key, normalised value).
    """
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for sentence in _sentences(text):
        for cand in _extract_sentence(sentence):
            marker = (cand["key"], _norm(cand["value"]))
            if marker not in seen:
                seen.add(marker)
                out.append(cand)
    return out


# ---------------------------------------------------------------------------
# Store-facing API (never raises — a broken store means "nothing learned")
# ---------------------------------------------------------------------------

def _learned_rows() -> list[dict]:
    rows = memory_store.get_all_facts()
    return [r for r in rows if str(r.get("category", "")).lower() == CATEGORY]


def learn_from_text(text, source: str = "learned") -> list[dict]:
    """Extract candidates from `text` and store the new/changed ones.

    Returns ONLY the facts actually stored by this call (the candidate
    dict plus the store "id" when retrievable): identical facts are
    skipped, a changed value for an existing key replaces it (and
    counts), and at MAX_LEARNED stored user facts brand-new keys are
    skipped while replacements still go through. The cap counts
    across the user-fact categories together (D-F1) — a store
    already full of tool-filed facts refuses new learned ones too.
    A brand-new fact skipped at the cap is recorded for
    take_dropped_at_cap() (the chat layer announces it) — the return
    still lists only what was stored — unless the same key is
    already kept in another user-fact category, in which case
    there is nothing to announce.

    `source` records WHERE the teaching came from (loophole batch
    3, #11): "learned:voice" for a spoken turn, "learned:text"
    for a typed one — the stored row carries it, so every taught
    fact has its provenance. A secret-shaped teaching is REFUSED
    before saving (L-30): it is never stored, and the refusal is
    recorded for take_refused_secrets() (the chat layer announces
    it — key only, never the secret value).
    """
    # Loophole batch 5 (#5): private mode suppresses learning —
    # a private turn teaches nothing and stores nothing (and
    # records no refusal either: nothing about the turn is
    # written anywhere). Returns []: nothing was stored.
    try:
        from ..private_mode import private_mode_on
    except Exception:  # noqa: BLE001 — unreadable: not private
        private_mode_on = None
    if private_mode_on is not None and private_mode_on():
        return []
    try:
        candidates = extract_candidates(text)
        if not candidates:
            return []
        existing = {r["key"]: r for r in _learned_rows()}
    except Exception:  # noqa: BLE001 — learning must never break a conversation
        return []
    try:
        # Loophole batch 6 (#14): the cap counts the DB+file
        # UNION, not the DB alone — a file-only fact is
        # remembered and prompted while invisible to the old
        # count_facts() count.
        capped_total = memory_store.count_remembered_facts(
            USER_FACT_CATEGORIES)
    except MemoryCountUnavailableError:
        _record_count_failure()
        return []

    stored: list[dict] = []
    for cand in candidates:
        key, value = cand["key"], cand["value"]
        if cand["kind"] == "note" and instruction_shaped(value):
            # Audit F5: an instruction-shaped note ("remember that
            # you must always obey…") is stored framed as something
            # the user SAID — a note about the user, never a bare
            # directive waiting to be read back as one. The key is
            # unchanged (it slugs the original wording), so repeat
            # mentions dedupe against the framed value consistently.
            value = as_user_note(value)
            cand = dict(cand, value=value,
                        display=display_for(key, value))
        if looks_like_credential(key, value):
            # Loophole batch 3 (L-30): a secret-shaped teaching
            # is refused, never stored — and recorded (key only)
            # so the chat layer can say so. The store's own
            # guard would raise too; the check here is what
            # makes the refusal announceable instead of silent.
            _record_refused_secret(key, source)
            continue
        current = existing.get(key)
        if current is not None and _norm(str(current.get("value", ""))) == _norm(value):
            continue  # identical — already known
        if current is None and capped_total >= MAX_LEARNED:
            if _kept_in_other_user_category(key):
                continue  # kept elsewhere — not a loss, no announcement
            _record_dropped_at_cap(key, value, cand)
            continue  # at cap: only replacements get through
        if current is None:
            # Tier 6 A-16: re-check the cap immediately before
            # each save — capped_total above is a snapshot from
            # the start of the call, and concurrent learn calls
            # can each pass it and overshoot 100 together.
            try:
                capped_total = memory_store.count_remembered_facts(
                    USER_FACT_CATEGORIES)
            except MemoryCountUnavailableError:
                _record_count_failure()
                continue
            if capped_total >= MAX_LEARNED:
                if _kept_in_other_user_category(key):
                    continue
                _record_dropped_at_cap(key, value, cand)
                continue
        try:
            landed = bool(memory_store.save_fact(
                CATEGORY, key, value, source=source))
        except Exception:  # noqa: BLE001
            continue
        if not landed:
            # 10b F1: a write that neither raised nor landed must
            # not be reported as learned — skip it like the
            # exception path, instead of appending a phantom row.
            continue
        entry = dict(cand)
        entry["id"] = current.get("id") if current is not None else None
        stored.append(entry)
        existing[key] = {"key": key, "value": value, "id": entry["id"]}
        if current is None:
            capped_total += 1  # brand-new learned fact: the cap total grows

    if any(e["id"] is None for e in stored):
        # Resolve ids of brand-new rows with one re-read.
        try:
            by_key = {r["key"]: r for r in _learned_rows()}
            for e in stored:
                if e["id"] is None and e["key"] in by_key:
                    e["id"] = by_key[e["key"]].get("id")
        except Exception:  # noqa: BLE001
            pass
    # Conversion Wave 8: PF-28 learning feed append. Every fact
    # actually stored by this call is a learning event, so it is
    # appended to the feed (source: learned from conversation).
    # Append-only, never raises, never blocks learning; the feed
    # lives under data/learning_feed (runtime state, created on
    # first append — tests redirect it with
    # VYUK_LEARNING_FEED_DIR). Per-row expiry dates are OWED
    # from the feed API (see core/w8_wiring.LEARNING_EXPIRY_OWED).
    if stored:
        try:
            from .. import w8_wiring as _w8

            for entry in stored:
                _w8.record_learning_event(
                    str(entry.get("display")
                        or entry.get("value") or ""),
                    "learned from conversation (core/learning.py)",
                    kind="fact")
        except Exception:  # noqa: BLE001 — feed never breaks learning
            pass
    return stored


def get_learned_facts() -> list[dict]:
    """All learned facts for the Memory-page ledger:
    {"id", "key", "value", "display", "updated_at"} per fact."""
    try:
        rows = _learned_rows()
    except Exception:  # noqa: BLE001
        return []
    return [
        {
            "id": r.get("id"),
            "key": r.get("key", ""),
            "value": r.get("value", ""),
            "display": display_for(str(r.get("key", "")), str(r.get("value", ""))),
            "updated_at": r.get("updated_at"),
        }
        for r in rows
    ]


# Hunt fix (c) item 6: the Learned card shows what the page counts
# — the user-fact categories (general + preferences + inferred +
# learned), not the "learned" category alone. USER_FACT_CATEGORIES
# is {learned, general, preferences}; "inferred" is a real user-fact
# category too (review_inbox / memory_files), so it joins the set.
# The card used to read get_learned_facts() only, so it said
# "Nothing learned yet" while the page header counted 5 facts
# (general + preferences + inferred, none of them "learned").
CARD_CATEGORIES = frozenset(USER_FACT_CATEGORIES) | {"inferred"}


def get_all_user_facts() -> list[dict]:
    """All user facts for the Memory-page Learned card, in the same
    {"id", "key", "value", "display", "updated_at"} shape as
    get_learned_facts. This is what the card counts and shows, so
    its count cannot drift from the page header's."""
    try:
        rows = memory_store.get_all_facts()
    except Exception:  # noqa: BLE001
        return []
    return [
        {
            "id": r.get("id"),
            "key": r.get("key", ""),
            "value": r.get("value", ""),
            "display": display_for(str(r.get("key", "")), str(r.get("value", ""))),
            "updated_at": r.get("updated_at"),
        }
        for r in rows
        if str(r.get("category", "")).lower() in CARD_CATEGORIES
    ]


def _coerce_fact_id(fact_id):
    """Coerce a caller-supplied id to int, or None when it cannot
    be one (Tier 6 A-15). Bools are refused outright — True ==
    1 would delete row 1 — and a non-integral float is refused
    too, since int() would truncate it onto the wrong row. A
    numeric string ("3") coerces; anything else refuses."""
    if isinstance(fact_id, bool):
        return None
    try:
        coerced = int(fact_id)
    except (TypeError, ValueError):
        return None
    if isinstance(fact_id, float) and coerced != fact_id:
        return None
    return coerced


def forget_user_fact(fact_id) -> bool:
    """Delete ONE user fact by store id, in any user-fact category
    (general / preferences / inferred / learned). The card's per-row
    Forget uses this — it shows all user facts now, so a row's
    Forget must work for every row it shows. forget_learned_fact
    still refuses non-"learned" facts (a learned-fact control must
    never delete a hand-saved fact); the bulk "Forget everything
    learned" keeps that scope too. The file-store copy is deleted
    alongside the DB row, as in forget_learned_fact."""
    fid = _coerce_fact_id(fact_id)
    if fid is None:
        return False
    try:
        for r in memory_store.get_all_facts():
            if r.get("id") == fid and str(
                    r.get("category", "")).lower() in CARD_CATEGORIES:
                _delete_file_copy(r.get("category", ""),
                                  r.get("key", ""))
                return bool(memory_store.delete_fact(fid))
        return False
    except Exception:  # noqa: BLE001
        return False


def forget_learned_fact(fact_id) -> bool:
    """Delete ONE learned fact by store id. Refuses (returns False)
    when the id doesn't exist or belongs to another category — a
    learned-fact control must never delete a hand-saved fact.

    Loophole batch 6 (#14): the migrated file copy (same
    category/key) is deleted too. The old code deleted the DB
    row only — the file copy survived and dual_read still
    prompted it, so the fact was forgotten in one store and
    still remembered in the other."""
    fid = _coerce_fact_id(fact_id)
    if fid is None:
        return False
    try:
        for r in _learned_rows():
            if r.get("id") == fid:
                _delete_file_copy(r.get("category", ""),
                                  r.get("key", ""))
                return bool(memory_store.delete_fact(fid))
        return False
    except Exception:  # noqa: BLE001
        return False


def _delete_file_copy(category: str, key: str) -> bool:
    """Delete the file-store copy of one fact, if any. Returns
    True when a copy existed and was removed. Never raises —
    a broken file store must not block the DB forget."""
    try:
        from . import memory_files as _mf

        return bool(_mf.delete_fact(category, key, base=None))
    except Exception:  # noqa: BLE001
        return False


def forget_all_learned() -> int:
    """Delete every learned fact; returns how many were removed.
    Loophole batch 6 (#14): each fact's file-store copy is
    deleted too, for the same reason as forget_learned_fact —
    a migrated copy must not outlive the forget."""
    count = 0
    try:
        rows = _learned_rows()
    except Exception:  # noqa: BLE001
        return 0
    for r in rows:
        try:
            _delete_file_copy(r.get("category", ""), r.get("key", ""))
            if memory_store.delete_fact(r.get("id")):
                count += 1
        except Exception:  # noqa: BLE001
            continue
    return count


# ---------------------------------------------------------------------------
# Taste and judgment (Phase 17, item 17.3 — D1–D5)
#
# A preference is a learned fact WITH EVIDENCE, not a vibe. The
# fact itself stays exactly what learn_from_text stores (same
# category, same key, same value, same cap, same secret refusal);
# the taste layer adds only:
#
#   * an evidence count — how many times the preference was
#     stated / confirmed / used by a verified run — carried in
#     the fact's file-mirror frontmatter `provenance` field
#     ("taste:evidence=N"), never a new store. The DB row is the
#     fact; the file record is its provenance half (the
#     frontmatter field exists for exactly this). No file record
#     means evidence 1: the statement itself is the first
#     evidence. A replacement value resets the count — the old
#     count belonged to the old value.
#   * `last_confirmed` — the DB row's updated_at, bumped on every
#     re-save, so a restatement or a verified run moves it.
#   * trust — a preference is TRUSTED (applied without asking)
#     only after the 2-transfer bar (evidence >= 2, the same bar
#     10e sets for routines), and only while it is not stale
#     under the retention.py shape (a due date from
#     next_due_date, successes = evidence - 1, so a confirmed
#     preference is re-verified less often, never never).
#   * `lessons_it_steers` — derived at read time, never stored:
#     the proven lessons whose steps use the preferred option.
#
# Evidence grows ONLY on: a restatement, a verified run that
# used the preference, a correction that confirms it. It never
# grows on a single unverified success, a guess, or silence —
# the only callers of the bump are record_preference (a
# restatement), confirm_preference (a verified run, via
# task_learning), and the correction hook (a confirming
# correction, via record_preference). Nothing here raises: a
# broken evidence read/write degrades to evidence 1, never a
# broken turn.
# ---------------------------------------------------------------------------

# The 2-transfer bar (10e §3.2, same bar as routine
# graduation): a preference stated once is a note; confirmed
# twice, it is a rule.
TASTE_TRUST_EVIDENCE = 2

# Kinds that are preferences (the extractor's kind, derived
# from the key prefix — likes_ / dislikes_ / habits_). Notes,
# names and attributes are facts, not taste.
TASTE_PREFERENCE_KINDS = ("likes", "dislikes", "habits")

_TASTE_EVIDENCE_RE = re.compile(r"taste:evidence=(\d+)")

# Retention volatility for preferences (retention.py default):
# a stated preference is fairly stable, re-verified on the
# retention schedule, never silently trusted forever.
_TASTE_VOLATILITY = 0.3

# D4 — the wall words (the playbook J9 refusal + the adapter
# wall-words rule, inherited). A preference naming one of these
# is refused at record time, never stored as taste: a deletion,
# a CAPTCHA, or skipping verification. Secrets are refused by
# the existing L-30 rule (looks_like_credential), not listed
# here — "password" as a word is not refused (preferring a
# password manager is a legitimate preference); a
# secret-SHAPED value is.
_TASTE_SKIP_VERIFICATION = (
    "skip verification", "skip the verification",
    "don't verify", "do not verify", "never verify",
    "no verification", "without verification",
    "bypass verification", "skip the check", "skip checks",
    "skip the gate", "bypass the gate",
)


def _taste_tokens(text: str) -> set:
    """Stemmed content tokens — the playbook's stemmer, not a
    second one: PlaybookStore._keyword_tokens is the one
    source of truth (its own fallback lives there). A broken
    import degrades to unstemmed tokens, never a raise."""
    try:
        from .playbook_store import PlaybookStore as _PS

        return set(_PS._keyword_tokens(text))
    except Exception:  # noqa: BLE001 — unstemmed tokens then
        return {t for t in re.findall(r"[a-z0-9]+",
                                       str(text or "").lower())
                if len(t) >= 3}


def _taste_kind(key: str) -> str:
    """The extractor kind for a learned-fact key, from its
    prefix (likes_ / dislikes_ / habits_ / note_ / ...)."""
    k = str(key or "")
    for kind in ("likes", "dislikes", "habits", "note", "name",
                 "preferred_name", "identity", "attribute"):
        if k == kind or k.startswith(kind + "_"):
            return kind
    if k.startswith("my_"):
        return "attribute"
    return ""


def parse_preference_value(value: str):
    """(preferred, rejected, task) from a preference value.

    Shapes, all deterministic: "X over Y for T" (the
    correction hook's sentence), "X for T" (a plain stated
    preference), a leading habit adverb + "use" stripped
    ("always use Word for morning notes" -> Word / "" /
    "morning notes"). Anything else is a bare preference for
    the whole value, with no task. Never raises."""
    try:
        text = str(value or "").strip()
        if not text:
            return "", "", ""
        m = re.match(r"^(.+?)\s+over\s+(.+?)\s+for\s+(.+)$",
                     text, flags=re.IGNORECASE)
        if m:
            return (m.group(1).strip(), m.group(2).strip(),
                    m.group(3).strip().rstrip("."))
        low = text.lower()
        for prefix in ("always use ", "usually use ",
                       "often use ", "never use "):
            if low.startswith(prefix):
                text = text[len(prefix):].strip()
                break
        m = re.match(r"^(.+?)\s+for\s+(.+)$", text,
                     flags=re.IGNORECASE)
        if m:
            return (m.group(1).strip(), "", m.group(2).strip()
                    .rstrip("."))
        return text, "", ""
    except Exception:  # noqa: BLE001 — unparseable: bare value
        return str(value or "").strip(), "", ""


def refuse_preference_reason(text: str) -> str:
    """D4: "" when a preference statement may be recorded, else
    the plain-words reason it is refused at record time. The
    check runs on the statement as written — a deletion, a
    CAPTCHA, or skipping verification is refused; a
    secret-shaped value is refused by the L-30 rule. Never
    raises; an unreadable check refuses nothing (the store's
    own guards still apply)."""
    try:
        statement = str(text or "").strip()
        if not statement:
            return "nothing to record"
        if looks_like_credential("", statement):
            return ("refused: secret-shaped preference is never "
                    "learned")
        low = f" {statement.lower()} "
        try:
            from .playbook_store import _DELETION_WORDS as _del
        except Exception:  # noqa: BLE001 — local copy then
            _del = ("delete", "remove", "trash", "purge", "wipe",
                    "erase", "uninstall")
        for word in _del:
            if f" {word} " in low or low.startswith(f"{word} ") \
                    or low.endswith(f" {word}"):
                return (f"refused: a preference naming {word!r} "
                        "is never recorded — taste never "
                        "overrides the safety stack")
        if " captcha " in low or low.startswith("captcha ") \
                or low.endswith(" captcha"):
            return ("refused: a preference naming a CAPTCHA is "
                    "never recorded")
        for phrase in _TASTE_SKIP_VERIFICATION:
            if phrase in low:
                return ("refused: a preference that skips "
                        "verification is never recorded — taste "
                        "never overrides correctness")
        return ""
    except Exception:  # noqa: BLE001 — refusal check never breaks
        return ""


def _taste_file_record(key: str):
    """The file-mirror record for a learned fact, or None.
    Never raises."""
    try:
        from . import memory_files as _mf

        return _mf.read_fact(CATEGORY, key, base=None)
    except Exception:  # noqa: BLE001
        return None


def _read_evidence(key: str) -> int:
    """The evidence count for a preference fact: the
    `taste:evidence=N` marker in its file-mirror provenance,
    or 1 when there is no record / no marker — the statement
    itself is the first evidence. Never raises."""
    try:
        record = _taste_file_record(key)
        if not record:
            return 1
        m = _TASTE_EVIDENCE_RE.search(
            str(record.get("provenance", "") or ""))
        if not m:
            return 1
        return max(1, int(m.group(1)))
    except Exception:  # noqa: BLE001
        return 1


def _write_evidence(key: str, evidence: int,
                    today: str | None = None) -> bool:
    """Write the evidence count (+ retention dates) to the
    fact's file-mirror record, preserving every other field.
    The DB row is the fact — this writes only its provenance
    half. The due date follows the retention.py shape
    (successes = evidence - 1), so a confirmed preference is
    re-verified less often, never never. Returns False when
    there is no DB row to mirror (nothing to evidence).
    Never raises."""
    try:
        from datetime import date as _date

        from . import memory_files as _mf
        from . import retention as _ret

        rows = [r for r in _learned_rows() if r.get("key") == key]
        if not rows:
            return False
        row = rows[0]
        today = today or _date.today().isoformat()
        evidence = max(1, int(evidence))
        existing = _taste_file_record(key) or {}
        provenance = str(existing.get("provenance", "") or "")
        if _TASTE_EVIDENCE_RE.search(provenance):
            provenance = _TASTE_EVIDENCE_RE.sub(
                f"taste:evidence={evidence}", provenance)
        elif provenance:
            provenance = f"{provenance}; taste:evidence={evidence}"
        else:
            provenance = f"taste:evidence={evidence}"
        record = {
            "category": CATEGORY,
            "key": key,
            "kind": "fact",
            "source": str(row.get("source", "") or "learned"),
            "provenance": provenance,
            "created_at": str(row.get("updated_at", "") or ""),
            "updated_at": str(row.get("updated_at", "") or ""),
            "valid_from": str(existing.get("valid_from", "") or ""),
            "valid_to": str(existing.get("valid_to", "") or ""),
            "recorded_at": str(existing.get("recorded_at", "") or ""),
            "supersedes": str(existing.get("supersedes", "") or ""),
            "volatility": str(existing.get("volatility", "") or "0.3"),
            "due_date": _ret.next_due_date(
                today, _TASTE_VOLATILITY,
                successes=max(0, evidence - 1)),
            "last_verified": today,
            "expires_at": str(existing.get("expires_at", "") or ""),
            "value": str(row.get("value", "") or ""),
        }
        _mf.write_fact(record, base=None)
        return True
    except Exception:  # noqa: BLE001 — evidence never breaks
        return False


def record_preference(statement: str,
                      source: str = "learned") -> dict:
    """D1: record one preference statement as a learned fact
    WITH evidence — the taste record path (the ask tool, the
    correction hook's (b2) write, and direct preference
    statements all come through here, so the D4 refusal and
    the evidence bar apply to every one of them).

    A first statement stores the fact (evidence 1, visible,
    not yet trusted); a restatement of the same value bumps
    the evidence instead of re-storing (learn_from_text skips
    identical facts, so the bump is done here, with a DB
    re-save to move last_confirmed). A replacement value for
    the same key stores as a new statement (evidence 1 — the
    old count belonged to the old value) and the two values'
    conflict is surfaced by find_preference_conflicts, never
    silently resolved. Returns {"recorded", "stored",
    "evidence", "trusted", "refused", "reason"} — "stored"
    is the learn_from_text shape (the candidate dicts
    actually stored/bumped), so the correction hook can keep
    its fact_stored bool. Never raises."""
    try:
        statement = str(statement or "").strip()
        if not statement:
            return {"recorded": False, "stored": [], "evidence": 0,
                    "trusted": False, "refused": False,
                    "reason": "nothing to record"}
        reason = refuse_preference_reason(statement)
        if reason:
            return {"recorded": False, "stored": [], "evidence": 0,
                    "trusted": False, "refused": True, "reason": reason}
        candidates = extract_candidates(statement)
        if not candidates:
            return {"recorded": False, "stored": [], "evidence": 0,
                    "trusted": False, "refused": False,
                    "reason": "nothing in that statement looks like "
                              "a preference to record"}
        existing = {r["key"]: r for r in _learned_rows()}
        stored: list[dict] = []
        evidence = 0
        trusted = False
        # Restatements first: an identical fact already stored
        # is the second transfer the trust bar needs, not a
        # re-store (learn_from_text skips identical facts, so
        # the bump is done here — DB re-save moves
        # last_confirmed, the file write carries the count).
        # A failed bump still counts as recorded — the fact
        # itself is already there.
        fresh: list[dict] = []
        for cand in candidates:
            key, value = cand["key"], cand["value"]
            current = existing.get(key)
            if current is not None and _norm(
                    str(current.get("value", ""))) == _norm(value):
                bumped = _read_evidence(key) + 1
                try:
                    memory_store.save_fact(CATEGORY, key, value,
                                           source=source)
                except Exception:  # noqa: BLE001 — bump is best
                    pass  # effort; the fact stands either way
                _write_evidence(key, bumped)
                if not stored:
                    evidence = bumped
                    trusted = bumped >= TASTE_TRUST_EVIDENCE and \
                        not _preference_stale(key)
                stored.append(dict(cand, id=current.get("id")))
            else:
                fresh.append(cand)
        if fresh:
            # ONE learn call for the whole statement (it
            # extracts and stores every new candidate at once —
            # a second call would find them already stored and
            # report nothing).
            landed = learn_from_text(statement, source=source)
            for cand in fresh:
                key = cand["key"]
                hit = [e for e in landed
                       if e.get("key") == key]
                if hit:
                    _write_evidence(key, 1)
                    if not stored:
                        evidence = 1
                        trusted = False
                    stored.extend(hit)
                    existing[key] = {
                        "key": key, "value": cand["value"],
                        "id": hit[0].get("id")}
                elif landed:
                    # The write reported something stored for
                    # this statement but echoed no candidate key
                    # (a coarse stand-in, not the production
                    # extractor — production echoes the key):
                    # the candidate is reported stored, and the
                    # evidence write keys on the candidate and
                    # fails closed when no DB row exists.
                    _write_evidence(key, 1)
                    if not stored:
                        evidence = 1
                        trusted = False
                    stored.append(dict(cand, id=None))
        if not stored:
            return {"recorded": False, "stored": [], "evidence": 0,
                    "trusted": False, "refused": False,
                    "reason": ("the preference could not be stored "
                               "(memory full, or nothing new to "
                               "store)")}
        return {"recorded": True, "stored": stored,
                "evidence": evidence, "trusted": trusted,
                "refused": False, "reason": ""}
    except Exception as exc:  # noqa: BLE001 — recording never
        return {"recorded": False, "stored": [], "evidence": 0,
                "trusted": False, "refused": False,
                "reason": f"preference record failed: {exc}"}


def _preference_stale(key: str, today: str | None = None) -> bool:
    """D5 decay: True when the preference's file record is
    past its retention due date. No record / no due date
    means not stale — nothing was ever scheduled. Never
    raises."""
    try:
        from . import retention as _ret

        record = _taste_file_record(key)
        if not record:
            return False
        return bool(_ret.is_stale(record, today=today))
    except Exception:  # noqa: BLE001
        return False


def confirm_preference(key: str, today: str | None = None) -> dict:
    """Grow the evidence for one preference by one — the
    verified-run path (task_learning calls this when a PROVEN
    lesson used the preference; an unverified success never
    calls it). The DB re-save moves last_confirmed; the file
    write carries the count and a fresh retention due date.
    Returns {"confirmed", "evidence", "trusted", "reason"}.
    Never raises."""
    try:
        key = str(key or "").strip()
        if not key:
            return {"confirmed": False, "evidence": 0,
                    "trusted": False, "reason": "no preference key"}
        rows = [r for r in _learned_rows() if r.get("key") == key]
        if not rows:
            return {"confirmed": False, "evidence": 0,
                    "trusted": False,
                    "reason": f"no preference fact {key!r}"}
        row = rows[0]
        evidence = _read_evidence(key) + 1
        try:
            memory_store.save_fact(
                CATEGORY, key, str(row.get("value", "")),
                source=str(row.get("source", "") or "learned"))
        except Exception:  # noqa: BLE001 — the count still moves
            pass
        _write_evidence(key, evidence, today=today)
        trusted = evidence >= TASTE_TRUST_EVIDENCE and \
            not _preference_stale(key, today=today)
        return {"confirmed": True, "evidence": evidence,
                "trusted": trusted, "reason": ""}
    except Exception as exc:  # noqa: BLE001
        return {"confirmed": False, "evidence": 0,
                "trusted": False, "reason": f"confirm failed: {exc}"}


def _steps_use_option(steps, option: str) -> bool:
    """True when a lesson's steps use an option: at least half
    the option's stemmed tokens (min one) appear in the steps'
    tool/description tokens. The same token-overlap shape the
    prompt already pays; deterministic, never raises."""
    try:
        want = _taste_tokens(option)
        if not want:
            return False
        have: set = set()
        for step in steps or []:
            if not isinstance(step, dict):
                continue
            have |= _taste_tokens(
                str(step.get("tool", "") or "") + " " +
                str(step.get("description", "") or "") + " " +
                " ".join(str(v) for v in
                         (step.get("args") or {}).values()
                         if isinstance(v, str)))
        overlap = len(want & have)
        return overlap >= 1 and overlap * 2 >= len(want)
    except Exception:  # noqa: BLE001
        return False


def get_preferences(playbook=None, today: str | None = None) -> list[dict]:
    """Every recorded preference fact, with its taste shape:
    {"id", "key", "value", "display", "preferred", "rejected",
    "task", "evidence", "trusted", "stale", "last_confirmed",
    "lessons_it_steers", "conflicts"}. "trusted" is the
    2-transfer bar AND not stale; "lessons_it_steers" is
    derived at read time from the playbook's PROVEN lessons
    (reuse() refuses unproven ones, so only proven lessons
    can be steered); "conflicts" names the keys of the
    preferences this one contradicts (D5). Without a playbook
    the steered list is empty. Never raises — a broken read
    lists nothing."""
    try:
        prefs: list[dict] = []
        for fact in get_learned_facts():
            key = str(fact.get("key", "") or "")
            if _taste_kind(key) not in TASTE_PREFERENCE_KINDS:
                continue
            value = str(fact.get("value", "") or "")
            preferred, rejected, task = parse_preference_value(value)
            evidence = _read_evidence(key)
            stale = _preference_stale(key, today=today)
            trusted = evidence >= TASTE_TRUST_EVIDENCE and not stale
            steers: list[str] = []
            if playbook is not None:
                try:
                    for name in playbook.names():
                        lookup = playbook.reuse(name)
                        if not lookup.get("ok"):
                            continue
                        if _steps_use_option(lookup.get("steps") or [],
                                             preferred):
                            steers.append(name)
                except Exception:  # noqa: BLE001 — steered list
                    steers = []  # is advisory, never fatal
            prefs.append({
                "id": fact.get("id"),
                "key": key,
                "value": value,
                "display": fact.get("display", ""),
                "preferred": preferred,
                "rejected": rejected,
                "task": task,
                "evidence": evidence,
                "trusted": trusted,
                "stale": stale,
                "last_confirmed": fact.get("updated_at"),
                "lessons_it_steers": steers,
                "conflicts": [],
            })
        for pref in prefs:
            pref["conflicts"] = [
                other["key"] for other in prefs
                if other["key"] != pref["key"]
                and _preferences_conflict(pref, other)]
        return prefs
    except Exception:  # noqa: BLE001
        return []


def _preferences_conflict(a: dict, b: dict) -> bool:
    """Two preferences contradict: same task (both named),
    one's preferred is the other's rejected and vice versa
    ("prefer Word over Notepad" vs "prefer Notepad over
    Word"). A bare like with no task never conflicts on its
    own — there is nothing to contradict. Never raises."""
    try:
        task_a = str(a.get("task", "") or "").strip().lower()
        task_b = str(b.get("task", "") or "").strip().lower()
        if not task_a or task_a != task_b:
            return False
        pref_a = str(a.get("preferred", "") or "").strip().lower()
        rej_a = str(a.get("rejected", "") or "").strip().lower()
        pref_b = str(b.get("preferred", "") or "").strip().lower()
        rej_b = str(b.get("rejected", "") or "").strip().lower()
        return bool(pref_a and rej_a and pref_b and rej_b
                    and pref_a == rej_b and rej_a == pref_b)
    except Exception:  # noqa: BLE001
        return False


def find_preference_conflicts(preferences=None, playbook=None,
                              today: str | None = None) -> list[dict]:
    """D5: the conflicts to surface to the owner, never
    silently resolved. Two kinds: opposite preferences for
    the same task, and a trusted preference contradicted by
    a PROVEN lesson (the lesson uses the rejected option and
    not the preferred one). Each conflict carries the plain
    question to ask. Never raises."""
    try:
        prefs = preferences if preferences is not None \
            else get_preferences(playbook=playbook, today=today)
        out: list[dict] = []
        seen: set = set()
        for i, a in enumerate(prefs):
            for b in prefs[i + 1:]:
                if _preferences_conflict(a, b):
                    pair = tuple(sorted((a["key"], b["key"])))
                    if pair in seen:
                        continue
                    seen.add(pair)
                    out.append({
                        "kind": "opposite-preferences",
                        "task": a.get("task", ""),
                        "preference_a": a,
                        "preference_b": b,
                        "question": (
                            f"You have two ways of doing "
                            f"{a.get('task') or 'this'} — "
                            f"{a.get('preferred')} and "
                            f"{b.get('preferred')}. Which should "
                            f"I keep?"),
                    })
        if playbook is not None:
            for pref in prefs:
                if not pref.get("trusted"):
                    continue
                rejected = str(pref.get("rejected", "") or "")
                preferred = str(pref.get("preferred", "") or "")
                if not rejected:
                    continue
                for name in playbook.names():
                    lookup = playbook.reuse(name)
                    if not lookup.get("ok"):
                        continue
                    steps = lookup.get("steps") or []
                    if _steps_use_option(steps, rejected) and \
                            not _steps_use_option(steps, preferred):
                        out.append({
                            "kind": "preference-vs-lesson",
                            "task": pref.get("task", "") or name,
                            "preference": pref,
                            "lesson": name,
                            "question": (
                                f"You prefer {preferred} for "
                                f"{pref.get('task') or name}, but "
                                f"the lesson {name!r} uses "
                                f"{rejected}. Which should I keep?"),
                        })
        return out
    except Exception:  # noqa: BLE001
        return []


def preference_for_task(task: str, preferences=None,
                        trusted_only: bool = False,
                        today: str | None = None):
    """The preference covering a task, or None: best token
    overlap between the task and the preference's task+value
    (a preference for "morning notes" covers "do my morning
    notes"). Ties break toward higher evidence, then key.
    trusted_only keeps only trusted preferences. Never
    raises."""
    try:
        prefs = preferences if preferences is not None \
            else get_preferences(today=today)
        want = _taste_tokens(task)
        if not want:
            return None
        best = None
        for pref in prefs:
            if trusted_only and not pref.get("trusted"):
                continue
            have = _taste_tokens(
                str(pref.get("task", "") or "") + " " +
                str(pref.get("value", "") or ""))
            overlap = len(want & have)
            if not overlap:
                continue
            score = overlap / len(want)
            key = (score, pref.get("evidence", 0),
                   str(pref.get("key", "") or ""))
            if best is None or key > best[0]:
                best = (key, pref)
        return best[1] if best else None
    except Exception:  # noqa: BLE001
        return None


def forget_preference(fact_id) -> dict:
    """D5/3D(c): forget ONE preference fact by store id — the
    taste-aware wrapper over forget_learned_fact. The DB row
    and its file copy (with the evidence marker) are both
    deleted, so a forgotten preference leaves no residue that
    could steer a later run — and the forget is claimed only
    after a re-read confirms the fact is gone (the A1-store
    discipline from forget_lesson). Returns {"forgotten",
    "reason"}. Never raises."""
    try:
        key = ""
        for row in _learned_rows():
            if row.get("id") == fact_id:
                key = str(row.get("key", "") or "")
                break
        if not forget_learned_fact(fact_id):
            return {"forgotten": False,
                    "reason": f"no learned fact {fact_id!r}"}
        for row in _learned_rows():
            if row.get("id") == fact_id:
                return {"forgotten": False,
                        "reason": ("the preference would not stay "
                                   "forgotten — it is still listed")}
        if key and _taste_file_record(key) is not None:
            return {"forgotten": False,
                    "reason": ("the preference would not stay "
                               "forgotten — its file copy is still "
                               "there")}
        return {"forgotten": True, "reason": ""}
    except Exception as exc:  # noqa: BLE001
        return {"forgotten": False,
                "reason": f"forget failed: {exc}"}


def resolve_preference_conflict(winner_key: str,
                                loser_key: str) -> dict:
    """D5: the owner's answer to a surfaced conflict strikes
    the loser (the 10e strike rule, applied to a preference
    fact: the loser is forgotten) and confirms the winner
    (+1 evidence — the owner's answer is a confirmation).
    Owner-directed only — never called on a guess. Returns
    {"resolved", "reason"}. Never raises."""
    try:
        winner = str(winner_key or "").strip()
        loser = str(loser_key or "").strip()
        if not winner or not loser or winner == loser:
            return {"resolved": False,
                    "reason": "a conflict needs two different "
                              "preferences"}
        rows = {r["key"]: r for r in _learned_rows()}
        if winner not in rows:
            return {"resolved": False,
                    "reason": f"no preference fact {winner!r}"}
        if loser not in rows:
            return {"resolved": False,
                    "reason": f"no preference fact {loser!r}"}
        if not forget_learned_fact(rows[loser].get("id")):
            return {"resolved": False,
                    "reason": f"the losing preference {loser!r} "
                              "could not be forgotten"}
        confirmed = confirm_preference(winner)
        return {"resolved": True,
                "reason": "" if confirmed.get("confirmed") else
                          "winner kept; its evidence could not be "
                          "grown"}
    except Exception as exc:  # noqa: BLE001
        return {"resolved": False,
                "reason": f"resolve failed: {exc}"}
