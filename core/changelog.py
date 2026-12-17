"""Wave 10 (v5.65) Leaf 2 — PF-6 in-app changelog (STAGED, unwired).

Data: one plain-language line per shipped version from 5.54
through 1.0.0. Versions 5.54–5.64.1 are each taken from that
version's ship-gate record in ``code-lab/polish_notes.md``
(which no longer exists in this checkout — the lines are kept
as written, not re-derived). Versions 6.1.0–6.3.0 are taken
from the release records at the repo root
(``RELEASE_v6.1.0.md``, ``RELEASE_v6.2.0.md``,
``RELEASE_v6.3.0.md``). The 6.3.0 entry is keyed 1.0.0 after
the v1 rename (2026-12-07) — the 6.3.0 number never shipped.
Version 6.0.0 (shipped 2026-11-01, per the v6.1.0 record) is
OMITTED: no record of what it contained survives in this
checkout, and the rule is headline only or omit — never
fabricate. No 5.65–5.99 version is
evidenced anywhere in the repo; the version went 5.64.1 →
6.0.0. (If a future version's record is ever thin, the rule
is: headline only, or omit with a note in the record — never
fabricate.)

Logic: given a last-seen-version record, ``pending_entries``
returns exactly the entries newer than it, in ship order, none
skipped. Recording a new last-seen version is explicit — the
caller persists the dict ``mark_seen`` returns; this module
writes no files and never updates anything silently.

Version comparison is numeric-tuple based (5.10 > 5.9), the same
rule as ``core/version.py``; version strings are never compared
lexically. Product VERSION is now 1.0.0 (renamed from 6.3.0
at the v1 rename, 2026-12-07); this module carries no
product-version constant of its own.
"""

from __future__ import annotations

# version -> one honest plain-language line, from the ship records.
ENTRIES: tuple[tuple[str, str], ...] = (
    ("5.54", "Field Truth: a microphone doctor, a typing fallback, "
             "sharper display scaling, and the move to the new Gemini model."),
    ("5.54.1", "Field-fix patch: small fixes only — no new features, "
               "no tools gained or lost."),
    ("5.55", "Spine: safer tool handling, with stricter confirmations "
             "before anything irreversible."),
    ("5.56", "Trust & Truth: an audit trail for what VYUK did, a kill "
             "switch, and trust cards in Settings."),
    ("5.57", "A premium redo of the Settings, Skills and Home screens — "
             "and the core design is now frozen."),
    ("5.57.1", "Field fix: the Doctor can run again, Settings gains a "
               "Back button, and YouTube Music is now the default music choice."),
    ("5.58", "Voice work: a proper testing harness for wake words, and "
             "more natural pauses in speech."),
    ("5.59", "Hands & Web: browser and desktop control pilots, staged "
             "for testing — not yet live."),
    ("5.60", "Senses: vision and capture pieces that honestly report "
             "when a backend is unavailable, instead of guessing."),
    ("5.61", "Memory you can read: your facts are now stored as plain "
             "Markdown files, alongside the existing database."),
    ("5.62", "World & Reach: open world feeds and reach features, "
             "staged behind their licence gates."),
    ("5.63", "Brain: checkpoints, reflection and teaching tools, "
             "staged and unwired — nothing you see changes yet."),
    ("5.64", "Premium Surface: a summon window, theme sync with Windows, "
             "and new widgets and icons."),
    ("5.64.1", "Wired: everything built across the last waves that could "
               "be wired is now live, plus the latest field fixes."),
    ("6.1.0", "Refactor release: the code reorganised into one "
              "coherent tree, permissions with a fail-closed "
              "choke point, a control-existence check before "
              "every click, and a second opinion on risky steps."),
    ("6.2.0", "God's Eye removed, and the mic asks before it stays "
              "silent: a first-use ask on Connect, so a fresh "
              "install can hear you."),
    ("1.0.0", "Gaps arc finished, retention built in, click "
              "anywhere on screen, careful WhatsApp sending, "
              "and a full debug pass."),
)

VERSIONS: tuple[str, ...] = tuple(v for v, _ in ENTRIES)
LATEST_VERSION: str = ENTRIES[-1][0]

# Run #29: the 5.x/6.x entries are internal builds, never public.
# The public What's New list starts at the first public version.
PUBLIC_FIRST_VERSION: str = "1.0.0"


def public_entries() -> list[dict]:
    """Entries from the first public version onward, in ship order.

    The internal 5.x/6.x history stays out of the public list —
    1.0.0 is the first version anyone outside the project saw.
    Later public versions append after it and are included.
    """
    versions = [v for v, _ in ENTRIES]
    if PUBLIC_FIRST_VERSION in versions:
        idx = versions.index(PUBLIC_FIRST_VERSION)
        return [{"version": v, "text": t} for v, t in ENTRIES[idx:]]
    return [{"version": v, "text": t} for v, t in ENTRIES]


def parse_version(text: object) -> tuple[int, ...] | None:
    """Dotted-numeric version -> comparable tuple, or None if unparseable."""
    if not isinstance(text, str):
        return None
    parts = text.strip().split(".")
    if not parts or any(not p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def _pad(a: tuple[int, ...], b: tuple[int, ...]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    width = max(len(a), len(b))
    return (a + (0,) * (width - len(a)), b + (0,) * (width - len(b)))


def is_newer(candidate: str, current: str) -> bool:
    """True when ``candidate`` is strictly newer than ``current``."""
    cand, cur = parse_version(candidate), parse_version(current)
    if cand is None or cur is None:
        return False
    cand, cur = _pad(cand, cur)
    return cand > cur


def pending_entries(last_seen_version) -> list[dict]:
    """Entries newer than ``last_seen_version``, in ship order.

    ``None`` means first launch (nothing seen yet) -> the public
    entries only; the internal 5.x/6.x history is never owed to a
    public install.
    An unparseable non-None value raises ValueError: silently
    treating a garbled record as "seen nothing" or "seen
    everything" would skip entries or spam them, and neither is
    acceptable for a changelog. A last-seen version newer than
    the latest entry yields an empty list (nothing is owed).

    Ship order, not numeric order (v1 rename, 2026-12-07): the
    version went 6.3.0 -> 1.0.0, so a numeric "newer" check
    thinks every old 5.x/6.x entry is newer than a 1.0.0
    install and the Home line shows "New in VYUK 6.2.0" on a
    fresh 1.0.0 install. Entries ship in ENTRIES order, so
    "newer" means "after last_seen in that order". A last-seen
    version that is not in ENTRIES (e.g. the never-shipped
    6.3.0, or the omitted 6.0.0) slots in at the first entry
    numerically newer than it — everything from there on.
    """
    if last_seen_version is None:
        return public_entries()
    seen = parse_version(last_seen_version)
    if seen is None:
        raise ValueError(
            f"unparseable last-seen version: {last_seen_version!r}")
    versions = [v for v, _ in ENTRIES]
    if last_seen_version in versions:
        idx = versions.index(last_seen_version)
        return [{"version": v, "text": t}
                for v, t in ENTRIES[idx + 1:]]
    out = []
    for version, text in ENTRIES:
        if is_newer(version, str(last_seen_version)):
            out.append({"version": version, "text": text})
    # Ship order for the tail: once the first numerically-newer
    # entry appears, everything after it in ENTRIES is owed too
    # (the 1.0.0 entry sits after 6.2.0 in ship order but is
    # numerically smaller than 6.0.0 — a pure numeric filter
    # would drop it from a 6.0.0 record and skip a version).
    if out:
        first = out[0]["version"]
        idx = versions.index(first)
        out = [{"version": v, "text": t}
               for v, t in ENTRIES[idx:]]
    return out


def mark_seen(record: dict | None = None) -> dict:
    """Build the record marking everything up to LATEST as seen.

    Returns a NEW dict; the caller persists it (e.g. beside the
    settings). Nothing is written here, so an update can never
    happen silently as a side effect of merely reading the list.
    """
    new = dict(record or {})
    new["last_seen_version"] = LATEST_VERSION
    return new


def last_seen_of(record: dict | None):
    """Extract the last-seen version from a record dict, or None."""
    if not isinstance(record, dict):
        return None
    value = record.get("last_seen_version")
    return value if isinstance(value, str) and value else None


def check_no_skip() -> dict:
    """Self-check: entries strictly increasing, no duplicates, none missing.

    Returns {"ok": bool, "versions": [...], "problems": [...]}.
    """
    problems = []
    seen: set[str] = set()
    prev = None
    for version, _text in ENTRIES:
        parsed = parse_version(version)
        if parsed is None:
            problems.append(f"{version}: unparseable")
            continue
        if version in seen:
            problems.append(f"{version}: duplicate")
        seen.add(version)
        if version == PUBLIC_FIRST_VERSION:
            prev = parsed
            continue
        if prev is not None and not _pad(parsed, prev)[0] > _pad(parsed, prev)[1]:
            problems.append(f"{version}: not after {prev}")
        prev = parsed
    return {"ok": not problems, "versions": list(VERSIONS),
            "problems": problems}
