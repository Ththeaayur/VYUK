"""Notes, wishlist, watchlist and goal tracker — the owner's own
lists (Stage 0 features batch 4, Group G, 2026-11-22).

Four action-dispatched tools over memory facts (the reading_list
precedent: one fact per item, JSON value, `_load_*` with a broken
count, every write re-read before the claim — A1-store). All four
are effectful, FREE by design (app-state): their only writes are
the owner's own list facts, local and reversible, nothing leaves
the machine. Their list/read actions are owner-only (L-24): a
note, a wishlist, a watchlist or a goal is the owner's private
material, so list/read refuses in an unproven live-origin
session, the subscription_audit precedent.

- `notes`: take a note, list them (newest first, numbered),
  read one back by its number, remove one by its number.
- `wishlist`: things the user wants, with an optional price and
  note; add / list / remove by name.
- `watchlist`: films and shows to watch, with an optional kind
  (movie/show); add / list / mark_watched / remove by title.
- `goal_tracker`: the user's own goals with a target and
  progress (not the product's goal system — read a book, run a
  distance, save an amount); add / list / update / remove by
  name. Update SETS the current progress (absolute, idempotent
  — a repeated call cannot double-count); the list shows
  progress vs target with % and names a goal complete at or
  over its target.

Numbers are plain numbers, no currency assumed (the expense_log
precedent): a wishlist price or a goal target is the number the
user gave, with an optional unit word for goals.
"""

from __future__ import annotations

import datetime
import json
import math
import re
import unicodedata

# INTENTIONAL: cross-part names — list functions resolve these bare
# names in their defining module's globals, so they are imported here,
# not relied on from the facade (bare-name rule, plan §2 P3).
from .skills_money_helpers import (
    _coerce_float,
    _facts,
    _store,
)

_MAX_TITLE_CHARS = 100
_MAX_TEXT_CHARS = 2000
_MAX_ITEM_CHARS = 200
_MAX_NOTE_CHARS = 500

_LIST_CAP = 50
_NOTES_CATEGORY = "notes"
_WISHLIST_CATEGORY = "wishlist"
_WATCHLIST_CATEGORY = "watchlist"
_GOALS_CATEGORY = "goals"


def _today_iso() -> str:
    return datetime.date.today().isoformat()


def _identity_key(name) -> str:
    text = unicodedata.normalize("NFC", str(name or ""))
    return " ".join(text.casefold().split())


def _known_names(entries: list, field: str) -> str:
    names = [str(e[field]) for e in entries]
    shown = ", ".join(names[:20])
    if len(names) > 20:
        shown += f", and {len(names) - 20} more"
    return shown


def _new_note_key(existing_keys) -> str:
    """A unique key for a new note: the timestamp, bumped with a
    counter while it collides with an existing key."""
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    key = stamp
    n = 2
    while key in existing_keys:
        key = f"{stamp}-{n}"
        n += 1
    return key


def _clean_note_text(text: str) -> str:
    """Collapse runs of whitespace WITHIN each line, keep line
    breaks. Tier 7 A-L7: the old `" ".join(text.split())` turned
    every line break into a space, flattening multi-paragraph
    notes (and making the title fallback `splitlines()[0]` dead
    code — the whole note was one line). Leading/trailing blank
    lines are dropped; inner blank lines stay."""
    lines = [" ".join(line.split())
             for line in str(text or "").splitlines()]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def _by_index(entries: list, index, what: str):
    """The entry at 1-based `index`, or (None, error-line). The
    list order is the store order, so an index from the last
    list is valid until the store changes."""
    if isinstance(index, bool):
        return None, (f"That needs the {what}'s number from the "
                      f"list, e.g. 1.")
    try:
        value = float(index)
    except (TypeError, ValueError):
        return None, (f"That needs the {what}'s number from the "
                      f"list, e.g. 1.")
    if not math.isfinite(value) or value != int(value):
        return None, (f"That needs the {what}'s whole number "
                      f"from the list, e.g. 1.")
    n = int(value)
    if n < 1 or n > len(entries):
        if not entries:
            return None, f"There is nothing on the {what} list yet."
        return None, (f"That number is out of range — the list "
                      f"has {len(entries)} entr"
                      f"{'y' if len(entries) == 1 else 'ies'}, "
                      f"numbered 1 to {len(entries)}.")
    return entries[n - 1], ""


# ---------------------------------------------------------------------------
# NOTES — take a note, list, read one back, remove one
# ---------------------------------------------------------------------------


def _load_notes() -> tuple[list, int]:
    """(entries, broken_count): {id, key, title, text, added,
    pinned, edited} dicts parsed from the notes facts;
    unparseable ones counted. Newest first (the key is the
    timestamp). `pinned` / `edited` are optional JSON fields
    (UI Phase 5, D-P5-04): an old-shape note without them loads
    with pinned False and edited "" — back-compat, never a
    broken count for a missing field."""
    entries = []
    broken = 0
    for fact in _facts(_NOTES_CATEGORY):
        try:
            stored = json.loads(fact.get("value") or "")
            if not isinstance(stored, dict):
                raise ValueError("not a note")
            text = stored["text"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("empty note")
            for field in ("title", "added", "edited", "context"):
                value = stored.get(field)
                if value is not None and not isinstance(value, str):
                    raise ValueError(f"note {field} is not text")
            pinned = stored.get("pinned")
            if pinned is not None and not isinstance(pinned, bool):
                raise ValueError("note pinned is not a boolean")
            entries.append({
                "id": fact.get("id"),
                "key": str(fact.get("key") or ""),
                "title": str(stored.get("title") or ""),
                "text": text,
                "added": str(stored.get("added") or ""),
                "pinned": bool(pinned),
                "edited": str(stored.get("edited") or ""),
                # Phase 21 §4: the foreground app/window the note
                # was taken in — one field, back-compat "" for
                # old-shape notes (same precedent as pinned/edited).
                "context": str(stored.get("context") or ""),
            })
        except Exception:  # noqa: BLE001
            broken += 1
    entries.sort(key=lambda e: e["key"], reverse=True)
    return entries, broken


def _clean_line_text(value) -> str:
    text = "".join(
        ch for ch in str(value or "")
        if ch not in "\u200b\u200c\u200d\u200e\u200f\ufeff"
        and not "\u202a" <= ch <= "\u202e"
        and not "\u2066" <= ch <= "\u2069"
        and (ch >= " " or ch in "\t\n\r")
        and not "\x7f" <= ch <= "\x9f")
    return " ".join(text.split())


def _note_line(entry: dict, n: int, duplicate_title: bool = False) -> str:
    head = _clean_line_text(
        entry.get("title")) or _clean_line_text(
        entry.get("text"))[:60]
    head = head[:120]
    added = _clean_line_text(entry.get("added"))[:40]
    line = f"{n}. {head} ({added})"
    if duplicate_title:
        excerpt = _clean_line_text(entry.get("text"))[:60]
        if excerpt and excerpt != head:
            line += f" - {excerpt}"
    # Phase 21 §4: the capture context rides the list line, so a
    # note is findable by what was on screen when it was taken.
    if entry.get("context"):
        context = _clean_line_text(entry.get("context"))[:120]
        line += f" — {context}"
    return line


def _duplicate_title_keys(entries: list) -> set:
    counts: dict[str, int] = {}
    for entry in entries:
        key = _identity_key(entry.get("title") or "")
        if key:
            counts[key] = counts.get(key, 0) + 1
    return {key for key, count in counts.items() if count > 1}


def _foreground_context() -> str:
    """The foreground window/app name for a capture, or "".

    Phase 21 §4: one field, best-effort — a capture must never
    fail because the window could not be read, so every failure
    here is swallowed and the note is stored without context.
    The platform's no-window sentinel ("No foreground window
    found.") is not a window name and is filtered to ""."""
    try:
        from .screen_qa import _default_window
    except Exception:  # noqa: BLE001 — no screen seam, no context
        return ""
    try:
        window = str(_default_window() or "").strip()
    except Exception:  # noqa: BLE001 — headless / no window
        return ""
    if not window or window == "No foreground window found.":
        return ""
    return window


def _search_notes(entries: list, query: str) -> list:
    """Keyword search over note title, text and capture
    context. Query words are tokenised (punctuation never
    blocks a match), stopwords dropped, and a word matches
    its morphological family as a whole token, so cat does
    not match category and invoices finds invoice. Every
    content word must match; ranking is title hits first,
    then total hits, then newest."""
    from .memory.knowledge import _query_terms, _stem_word

    tags = {tag.casefold() for tag in re.findall(
        r"#([A-Za-z0-9][A-Za-z0-9_-]*)", str(query or ""))}
    plain_query = re.sub(
        r"#[A-Za-z0-9][A-Za-z0-9_-]*", " ", str(query or ""))
    terms = _query_terms(plain_query)
    if not terms and not tags:
        return []
    stem_cache: dict[str, str] = {}

    def stemmed(text):
        out = set()
        for token in _query_terms(text):
            stem = stem_cache.get(token)
            if stem is None:
                stem = _stem_word(token)
                stem_cache[token] = stem
            out.add(stem)
        return out

    stems = [_stem_word(term) for term in terms]
    scored = []
    if not isinstance(entries, (list, tuple)):
        return []
    for position, entry in enumerate(entries):
        if not isinstance(entry, dict):
            continue
        title_tokens = stemmed(str(entry.get("title", "") or ""))
        body_tokens = stemmed(str(entry.get("text", "") or ""))
        context_tokens = stemmed(
            str(entry.get("context", "") or ""))
        field_sets = (title_tokens, body_tokens, context_tokens)
        if tags:
            found = {tag.casefold() for tag in re.findall(
                r"#([A-Za-z0-9][A-Za-z0-9_-]*)",
                " ".join(str(entry.get(field, "") or "")
                         for field in ("title", "text", "context")))}
            if not tags <= found:
                continue
        if not all(any(stem in field for field in field_sets)
                   for stem in stems):
            continue
        title_hits = sum(
            1 for stem in stems if stem in title_tokens)
        total_hits = sum(
            1 for stem in stems for field in field_sets
            if stem in field)
        scored.append((-title_hits, -total_hits, position, entry))
    scored.sort(key=lambda item: item[:3])
    return [entry for _t, _h, _p, entry in scored]


def notes(action: str = "", text: str = "", title: str = "",
          index=0, query: str = "", context: str = "") -> str:
    """Take a note, list your notes, read one back, remove one,
    or search them. 'add' stores the text (title optional —
    without one the first line is the title) and records the
    foreground app as context when one is available; 'list'
    shows them newest first, numbered; 'read' reads one back by
    its number from the list; 'remove' drops one by its number;
    'search' finds notes whose title, text or capture context
    contains every word of the query, best match first."""
    action = str(action or "").strip().lower()
    if action not in ("add", "list", "read", "remove", "search"):
        return ("Note actions are 'add', 'list', 'read', 'remove' "
                "and 'search' — e.g. notes with action 'add' and "
                "the text of the note.")
    try:
        entries, broken = _load_notes()
    except Exception as e:  # noqa: BLE001
        return f"Couldn't read the notes: {e}"
    broken_note = ""
    if broken:
        broken_note = (f" ({broken} stored note"
                       f"{'s' if broken != 1 else ''} couldn't "
                       "be read and were skipped.)")
    if action == "list":
        if not entries:
            return ("No notes yet. Take one with notes, action "
                    f"'add' and the text.{broken_note}")
        lines = [f"Notes ({len(entries)}):"]
        dupes = _duplicate_title_keys(entries)
        lines += [_note_line(
                      e, n + 1,
                      _identity_key(e.get("title") or "") in dupes)
                  for n, e in enumerate(entries[:_LIST_CAP])]
        if len(entries) > _LIST_CAP:
            lines.append(
                f"...and {len(entries) - _LIST_CAP} more notes "
                "not shown - search notes by word to find "
                "older ones.")
        if broken:
            lines.append(broken_note.strip())
        return "\n".join(lines)
    if action == "search":
        # Phase 21 §4: "What did I note about X?" — keyword
        # search over title + text + context, ranked, top 5 spoken.
        hits = _search_notes(entries, query)
        shown_query = " ".join(str(query or "").split())[:120]
        if not hits:
            return (f"No notes mention '{shown_query}'."
                    f"{broken_note}")
        lines = [f"Notes about '{shown_query}' "
                 f"({len(hits)}):"]
        dupes = _duplicate_title_keys(hits)
        lines += [_note_line(
                      e, n + 1,
                      _identity_key(e.get("title") or "") in dupes)
                  for n, e in enumerate(hits[:5])]
        if len(hits) > 5:
            lines.append(
                f"Showing the first 5 of {len(hits)} matches - "
                "add a word to narrow the search.")
        if broken:
            lines.append(broken_note.strip())
        return "\n".join(lines)
    if action in ("read", "remove"):
        entry, err = _by_index(entries, index, "note")
        if entry is None:
            return err
        number = entries.index(entry) + 1
        if action == "read":
            head = entry["title"]
            out = f"Note {number} ({entry['added']}):\n"
            if head:
                out += f"{head}\n"
            if entry.get("context"):
                out += f"[{entry['context']}]\n"
            return out + entry["text"]
        try:
            _store().delete_fact(entry["id"])
        except Exception as e:  # noqa: BLE001
            return f"Couldn't remove the note: {e}"
        try:
            after, _b = _load_notes()
            gone = all(e["key"] != entry["key"] for e in after)
        except Exception:  # noqa: BLE001
            gone = False
        if not gone:
            return ("I tried to remove that note but it's still "
                    "there — nothing was claimed.")
        return (f"Removed note {number}"
                f" ('{entry['title'] or entry['text'][:40]}').")
    # action == "add"
    clean = _clean_note_text(text)
    if not clean:
        return "That needs the note's text."
    if len(clean) > _MAX_TEXT_CHARS:
        return (f"That note is {len(clean)} characters — notes "
                f"are capped at {_MAX_TEXT_CHARS}.")
    head = " ".join(str(title or "").split())[:_MAX_TITLE_CHARS]
    if not head:
        head = clean.splitlines()[0][:60]
    try:
        key = _new_note_key({e["key"] for e in entries})
        # Phase 21 §4: capture context — the caller's explicit
        # value wins, else the foreground window, else "". The
        # foreground read is guarded twice (here and inside the
        # helper): a capture never fails on a context read.
        ctx = " ".join(str(context or "").split())
        if not ctx:
            try:
                ctx = _foreground_context()
            except Exception:  # noqa: BLE001 — no context, still save
                ctx = ""
        _store().save_fact(
            _NOTES_CATEGORY, key,
            json.dumps({"title": head, "text": clean,
                        "added": _today_iso(),
                        "context": ctx}))
    except Exception as e:  # noqa: BLE001
        return f"Couldn't save the note: {e}"
    # A1-store: re-read before claiming the add.
    try:
        after, _b = _load_notes()
        saved = any(e["key"] == key for e in after)
    except Exception:  # noqa: BLE001
        saved = False
    if not saved:
        return ("I tried to take that note but couldn't confirm "
                "it stuck — nothing was claimed.")
    same_title = sum(
        1 for e in after
        if _identity_key(e.get("title") or "") == _identity_key(head))
    if same_title > 1:
        return (f"Noted: '{head}'. {same_title} notes now share "
                "that title; the list shows an excerpt to tell "
                "them apart.")
    return f"Noted: '{head}'."


# ---------------------------------------------------------------------------
# NOTES — key-based operations for the GUI (UI Phase 5)
#
# The funnel above works by displayed NUMBER; the GUI works by KEY
# (D-P5-02/03): the drawer holds the key, so a list change between
# open and confirm cannot remove or edit the wrong note. Every
# helper re-reads before claiming (A1-store), and every save
# carries ALL stored fields (S-P5-02: an edit or a pin toggle can
# never drop the pin).
# ---------------------------------------------------------------------------


def _note_stored_json(entry: dict) -> str:
    """The stored JSON for one note entry — every field, in the
    loader's shape. Old-shape notes gain the two new fields with
    their defaults when they are next saved."""
    return json.dumps({
        "title": entry.get("title", ""),
        "text": entry.get("text", ""),
        "added": entry.get("added", ""),
        "pinned": bool(entry.get("pinned")),
        "edited": entry.get("edited", ""),
        "context": entry.get("context", ""),
    })


def _save_note_entry(entry: dict) -> bool:
    """Persist one note entry under its own key. The store upserts
    by (category, key) and save_fact's read-back proves it landed;
    False when the save neither raised nor landed."""
    try:
        return bool(_store().save_fact(
            _NOTES_CATEGORY, entry["key"],
            _note_stored_json(entry)))
    except Exception:  # noqa: BLE001 — a failed save reads as False
        return False


def _find_note_by_key(entries: list, key: str):
    for entry in entries:
        if entry["key"] == key:
            return entry
    return None


def _remove_note_by_key(key: str) -> tuple[bool, str]:
    """Remove the note with this key (D-P5-03). (ok, message):
    the re-read proves the key is gone before anything is
    claimed; a missing key reads as already gone, never an
    error that invites a retry on the wrong note."""
    try:
        entries, _b = _load_notes()
    except Exception as e:  # noqa: BLE001
        return False, f"Couldn't read the notes: {e}"
    entry = _find_note_by_key(entries, key)
    if entry is None:
        return False, "That note is already gone."
    try:
        _store().delete_fact(entry["id"])
    except Exception as e:  # noqa: BLE001
        return False, f"Couldn't remove the note: {e}"
    try:
        after, _b = _load_notes()
        gone = _find_note_by_key(after, key) is None
    except Exception:  # noqa: BLE001
        gone = False
    if not gone:
        return False, ("I tried to remove that note but it's still "
                       "there — nothing was claimed.")
    return True, (f"Removed "
                   f"'{entry['title'] or entry['text'][:40]}'.")


def _edit_note_by_key(key: str, title: str,
                      text: str) -> tuple[bool, str]:
    """Edit the note with this key (D-P5-04/08, S-P5-02):
    save-new-then-delete-old with the key preserved and `edited`
    stamped with today's date. The store upserts by (category,
    key), so the save-new step replaces the old JSON atomically —
    the old content is gone exactly when the new one lands — and
    the re-read below proves the new version (pin copied over,
    edited stamped) before anything is claimed. A failed save
    leaves the old note untouched. Caps mirror the funnel's add
    (title 100, text 2000, whitespace collapsed the same way)."""
    try:
        entries, _b = _load_notes()
    except Exception as e:  # noqa: BLE001
        return False, f"Couldn't read the notes: {e}"
    entry = _find_note_by_key(entries, key)
    if entry is None:
        return False, "That note is already gone."
    clean = _clean_note_text(text)
    if not clean:
        return False, "That needs the note's text."
    if len(clean) > _MAX_TEXT_CHARS:
        return False, (f"That note is {len(clean)} characters — "
                       f"notes are capped at {_MAX_TEXT_CHARS}.")
    head = " ".join(str(title or "").split())[:_MAX_TITLE_CHARS]
    if not head:
        head = clean.splitlines()[0][:60]
    payload = dict(entry)
    payload["title"] = head
    payload["text"] = clean
    payload["edited"] = _today_iso()
    if not _save_note_entry(payload):
        return False, ("I tried to save that edit but couldn't "
                       "confirm it stuck — the old note is untouched.")
    try:
        after, _b = _load_notes()
        saved = _find_note_by_key(after, key)
    except Exception:  # noqa: BLE001
        saved = None
    if (saved is None or saved["text"] != clean
            or saved["edited"] != payload["edited"]
            or saved["pinned"] != bool(entry.get("pinned"))
            or saved.get("context", "") != entry.get("context", "")):
        return False, ("I tried to save that edit but couldn't "
                       "confirm it stuck — the old note is untouched.")
    same_title = sum(
        1 for e in after
        if _identity_key(e.get("title") or "") == _identity_key(head))
    if same_title > 1:
        return True, (f"Saved '{head}'. {same_title} notes now "
                      "share that title; the list shows an excerpt "
                      "to tell them apart.")
    return True, f"Saved '{head}'."


def _set_note_pinned(key: str, pinned: bool) -> tuple[bool, str]:
    """Pin or unpin the note with this key. Copies every stored
    field (the pin toggle never drops the edited stamp, S-P5-02)
    and re-reads before claiming. Pinning is not an edit: the
    `edited` stamp is left exactly as it was."""
    try:
        entries, _b = _load_notes()
    except Exception as e:  # noqa: BLE001
        return False, f"Couldn't read the notes: {e}"
    entry = _find_note_by_key(entries, key)
    if entry is None:
        return False, "That note is already gone."
    payload = dict(entry)
    payload["pinned"] = bool(pinned)
    if not _save_note_entry(payload):
        return False, ("I tried to change that pin but couldn't "
                       "confirm it stuck.")
    try:
        after, _b = _load_notes()
        saved = _find_note_by_key(after, key)
    except Exception:  # noqa: BLE001
        saved = None
    if saved is None or saved["pinned"] != bool(pinned):
        return False, ("I tried to change that pin but couldn't "
                       "confirm it stuck.")
    return True, ("Pinned." if pinned else "Unpinned.")


# ---------------------------------------------------------------------------
# WISHLIST — things the user wants, with an optional price
# ---------------------------------------------------------------------------


def _load_wishlist() -> tuple[list, int]:
    """(entries, broken_count): {id, key, item, price, note,
    added} dicts parsed from the wishlist facts; unparseable
    ones counted. Alphabetical by item."""
    entries = []
    broken = 0
    for fact in _facts(_WISHLIST_CATEGORY):
        try:
            stored = json.loads(fact.get("value") or "")
            if not isinstance(stored, dict):
                raise ValueError("not a wishlist item")
            item = stored["item"]
            if not isinstance(item, str) or not item.strip():
                raise ValueError("empty item")
            price = stored.get("price")
            if isinstance(price, bool):
                price = None
            else:
                price = float(price) if price is not None else None
            if price is not None and (
                    not math.isfinite(price) or price <= 0):
                price = None
            entries.append({
                "id": fact.get("id"),
                "key": str(fact.get("key") or ""),
                "item": item,
                "price": price,
                "note": str(stored.get("note") or ""),
                "added": str(stored.get("added") or ""),
            })
        except Exception:  # noqa: BLE001
            broken += 1
    entries.sort(key=lambda e: e["item"].lower())
    return entries, broken


def _find_wishlist(entries: list, item: str):
    wanted = _identity_key(item)
    for entry in entries:
        if _identity_key(entry["item"]) == wanted:
            return entry
    return None


def _wishlist_line(entry: dict) -> str:
    line = f"• {entry['item']}"
    if entry.get("price") is not None:
        line += f" — {entry['price']:g}"
    if entry.get("note"):
        line += f" ({entry['note']})"
    return line


def wishlist(action: str = "", item: str = "", price=0,
             note: str = "") -> str:
    """Keep a wishlist: 'add' records something you want (price
    and a note are optional), 'list' shows it, 'remove' drops
    one by name. Prices are plain numbers, no currency assumed."""
    action = str(action or "").strip().lower()
    if action not in ("add", "list", "remove"):
        return ("Wishlist actions are 'add', 'list' and "
                "'remove' — e.g. wishlist with action 'add' and "
                "the thing you want.")
    try:
        entries, broken = _load_wishlist()
    except Exception as e:  # noqa: BLE001
        return f"Couldn't read the wishlist: {e}"
    broken_note = ""
    if broken:
        broken_note = (f" ({broken} stored entr"
                       f"{'ies' if broken != 1 else 'y'} couldn't "
                       "be read and were skipped.)")
    if action == "list":
        if not entries:
            return ("Your wishlist is empty. Add something with "
                    f"wishlist, action 'add' and the item."
                    f"{broken_note}")
        lines = [f"Wishlist ({len(entries)}):"]
        lines += [_wishlist_line(e) for e in entries[:_LIST_CAP]]
        if len(entries) > _LIST_CAP:
            lines.append(
                f"...and {len(entries) - _LIST_CAP} more items "
                "not shown.")
        if broken:
            lines.append(broken_note.strip())
        return "\n".join(lines)
    clean = " ".join(str(item or "").split())
    if not clean:
        return "That needs the thing you want."
    if len(clean) > _MAX_ITEM_CHARS:
        return (f"That item is {len(clean)} characters — items "
                f"are capped at {_MAX_ITEM_CHARS}.")
    existing = _find_wishlist(entries, clean)
    if action == "add":
        if existing is not None:
            return (f"'{existing['item']}' is already on your "
                    "wishlist.")
        value = _coerce_float(price)
        price_note = ""
        if value is None and price not in (0, "", None):
            price_note = (" The price could not be read as a "
                          "number, so it wasn't saved.")
        if value is not None and value <= 0:
            # Tier 7 A-L10: a negative price used to vanish
            # silently from the stored item and the "Price noted"
            # line. A price of 0 is the tool's "no price" default
            # and stays silent; a negative one is a mistake worth
            # naming.
            if value < 0:
                price_note = (f" The price ({value:g}) wasn't above "
                              "zero, so it wasn't saved.")
            value = None
        try:
            _store().save_fact(
                _WISHLIST_CATEGORY, _identity_key(clean),
                json.dumps({"item": clean, "price": value,
                            "note": " ".join(
                                str(note or "").split())
                            [:_MAX_NOTE_CHARS],
                            "added": _today_iso()}))
        except Exception as e:  # noqa: BLE001
            return f"Couldn't save the wishlist item: {e}"
        try:
            after, _b = _load_wishlist()
            saved = _find_wishlist(after, clean) is not None
        except Exception:  # noqa: BLE001
            saved = False
        if not saved:
            return ("I tried to add that to your wishlist but "
                    "couldn't confirm it stuck — nothing was "
                    "claimed.")
        result = f"Added '{clean}' to your wishlist."
        if value is not None:
            result += f" Price noted: {value:g}."
        result += price_note
        return result
    # action == "remove"
    if existing is None:
        known = (_known_names(entries, "item")
                 if entries else "")
        extra = (f" On the list: {known}." if known else
                 " The list is empty.")
        return (f"'{clean}' isn't on your wishlist.{extra}")
    try:
        _store().delete_fact(existing["id"])
    except Exception as e:  # noqa: BLE001
        return f"Couldn't remove the wishlist item: {e}"
    try:
        after, _b = _load_wishlist()
        gone = _find_wishlist(after, clean) is None
    except Exception:  # noqa: BLE001
        gone = False
    if not gone:
        return ("I tried to remove that from your wishlist but "
                "it's still there — nothing was claimed.")
    return f"Removed '{existing['item']}' from your wishlist."


# ---------------------------------------------------------------------------
# WATCHLIST — films and shows to watch
# ---------------------------------------------------------------------------


def _load_watchlist() -> tuple[list, int]:
    """(entries, broken_count): {id, key, title, kind, status,
    note, added, watched} dicts parsed from the watchlist facts;
    unparseable ones counted. To-watch first, then watched,
    each alphabetical."""
    entries = []
    broken = 0
    for fact in _facts(_WATCHLIST_CATEGORY):
        try:
            stored = json.loads(fact.get("value") or "")
            if not isinstance(stored, dict):
                raise ValueError("not a watchlist title")
            title = stored["title"]
            if not isinstance(title, str) or not title.strip():
                raise ValueError("empty title")
            status = str(stored.get("status") or "to_watch")
            if status not in ("to_watch", "watched"):
                status = "to_watch"
            kind = str(stored.get("kind") or "")
            if kind not in ("movie", "show", ""):
                kind = ""
            entries.append({
                "id": fact.get("id"),
                "key": str(fact.get("key") or ""),
                "title": title,
                "kind": kind,
                "status": status,
                "note": str(stored.get("note") or ""),
                "added": str(stored.get("added") or ""),
                "watched": str(stored.get("watched") or ""),
            })
        except Exception:  # noqa: BLE001
            broken += 1
    entries.sort(key=lambda e: (e["status"] != "to_watch",
                                e["title"].lower()))
    return entries, broken


def _find_watch(entries: list, title: str):
    wanted = _identity_key(title)
    for entry in entries:
        if _identity_key(entry["title"]) == wanted:
            return entry
    return None


def _watch_line(entry: dict) -> str:
    line = f"• {entry['title']}"
    if entry.get("kind"):
        line += f" ({entry['kind']})"
    if entry.get("note"):
        line += f" — {entry['note']}"
    return line


def _save_watch(entry: dict) -> bool:
    """Persist one watchlist entry (the stored shape). Returns
    save_fact's landed bool — Tier 7: the callers re-read before
    claiming, but a save that neither raised nor landed should
    fail here, not ride on to the re-read as if it might have
    worked."""
    try:
        return bool(_store().save_fact(
            _WATCHLIST_CATEGORY,
            entry.get("key") or _identity_key(entry["title"]),
            json.dumps({"title": entry["title"],
                        "kind": entry["kind"],
                        "status": entry["status"],
                        "note": entry["note"],
                        "added": entry["added"],
                        "watched": entry["watched"]})))
    except Exception:  # noqa: BLE001 — a failed save reads as False
        return False


def watchlist(action: str = "", title: str = "", kind: str = "",
              note: str = "") -> str:
    """Keep a watchlist of films and shows: 'add' queues a title
    (kind 'movie' or 'show', optional), 'list' shows the
    to-watch shelf and the watched shelf separately,
    'mark_watched' moves a title to watched, 'remove' drops one
    by title."""
    action = str(action or "").strip().lower()
    if action not in ("add", "list", "mark_watched", "remove"):
        return ("Watchlist actions are 'add', 'list', "
                "'mark_watched' and 'remove' — e.g. watchlist "
                "with action 'add' and the title.")
    try:
        entries, broken = _load_watchlist()
    except Exception as e:  # noqa: BLE001
        return f"Couldn't read the watchlist: {e}"
    broken_note = ""
    if broken:
        broken_note = (f" ({broken} stored entr"
                       f"{'ies' if broken != 1 else 'y'} couldn't "
                       "be read and were skipped.)")
    if action == "list":
        if not entries:
            return ("Your watchlist is empty. Add a film or a "
                    f"show with watchlist, action 'add' and the "
                    f"title.{broken_note}")
        queued = [e for e in entries if e["status"] == "to_watch"]
        watched = [e for e in entries if e["status"] == "watched"]
        lines = [f"Watchlist ({len(entries)}):"]
        shown = 0
        if queued:
            lines.append("To watch:")
            lines += [_watch_line(e)
                      for e in queued[:_LIST_CAP]]
            shown += min(len(queued), _LIST_CAP)
        if watched and shown < _LIST_CAP:
            lines.append("Watched:")
            for entry in watched[:_LIST_CAP - shown]:
                line = _watch_line(entry)
                if entry["watched"]:
                    line += f" (watched {entry['watched']})"
                lines.append(line)
                shown += 1
        if len(entries) > shown:
            lines.append(
                f"...and {len(entries) - shown} more titles "
                "not shown.")
        if broken:
            lines.append(broken_note.strip())
        return "\n".join(lines)
    clean = " ".join(str(title or "").split())
    if not clean:
        return "That needs the title."
    if len(clean) > _MAX_TITLE_CHARS:
        return (f"That title is {len(clean)} characters — "
                f"titles are capped at {_MAX_TITLE_CHARS}.")
    existing = _find_watch(entries, clean)
    if action == "mark_watched":
        if existing is None:
            known = (_known_names(entries, "title")
                     if entries else "")
            extra = (f" On the list: {known}." if known else
                     " The list is empty.")
            return (f"'{clean}' isn't on your watchlist.{extra}")
        if existing["status"] == "watched":
            return (f"'{existing['title']}' is already marked "
                    "as watched.")
        payload = dict(existing)
        payload["status"] = "watched"
        payload["watched"] = _today_iso()
        if not _save_watch(payload):
            return ("I tried to mark that as watched but couldn't "
                    "confirm it stuck — nothing was claimed.")
        try:
            after, _b = _load_watchlist()
            saved = _find_watch(after, clean)
            ok = saved is not None and saved["status"] == "watched"
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            return ("I tried to mark that as watched but "
                    "couldn't confirm it stuck — nothing was "
                    "claimed.")
        return f"Marked '{existing['title']}' as watched."
    if action == "add":
        if existing is not None:
            if existing["status"] == "watched":
                return (f"'{existing['title']}' is already on "
                        "the list — and already marked watched.")
            return (f"'{existing['title']}' is already on your "
                    "watchlist.")
        key = (kind or "").strip().lower()
        if key not in ("movie", "show", ""):
            return ("The kind is 'movie' or 'show' — or leave "
                    "it out.")
        try:
            _store().save_fact(
                _WATCHLIST_CATEGORY, _identity_key(clean),
                json.dumps({"title": clean, "kind": key,
                            "status": "to_watch",
                            "note": " ".join(
                                str(note or "").split())
                            [:_MAX_NOTE_CHARS],
                            "added": _today_iso(),
                            "watched": ""}))
        except Exception as e:  # noqa: BLE001
            return f"Couldn't save the watchlist title: {e}"
        try:
            after, _b = _load_watchlist()
            saved = _find_watch(after, clean) is not None
        except Exception:  # noqa: BLE001
            saved = False
        if not saved:
            return ("I tried to add that to your watchlist but "
                    "couldn't confirm it stuck — nothing was "
                    "claimed.")
        by = f" ({key})" if key else ""
        return f"Added '{clean}'{by} to your watchlist."
    # action == "remove"
    if existing is None:
        known = (_known_names(entries, "title")
                 if entries else "")
        extra = (f" On the list: {known}." if known else
                 " The list is empty.")
        return (f"'{clean}' isn't on your watchlist.{extra}")
    try:
        _store().delete_fact(existing["id"])
    except Exception as e:  # noqa: BLE001
        return f"Couldn't remove the watchlist title: {e}"
    try:
        after, _b = _load_watchlist()
        gone = _find_watch(after, clean) is None
    except Exception:  # noqa: BLE001
        gone = False
    if not gone:
        return ("I tried to remove that from your watchlist but "
                "it's still there — nothing was claimed.")
    return f"Removed '{existing['title']}' from your watchlist."


# ---------------------------------------------------------------------------
# GOAL TRACKER — the user's own goals, with a target and progress
# ---------------------------------------------------------------------------


def _load_goals() -> tuple[list, int]:
    """(entries, broken_count): {id, key, name, target, unit,
    progress, added} dicts parsed from the goals facts;
    unparseable ones counted. Alphabetical by name."""
    entries = []
    broken = 0
    for fact in _facts(_GOALS_CATEGORY):
        try:
            stored = json.loads(fact.get("value") or "")
            if not isinstance(stored, dict):
                raise ValueError("not a goal")
            name = stored["name"]
            if not isinstance(name, str) or not name.strip():
                raise ValueError("empty name")
            if isinstance(stored["target"], bool):
                raise ValueError("target must be a number")
            target = float(stored["target"])
            if not math.isfinite(target) or target <= 0:
                raise ValueError("target must be positive")
            progress = stored.get("progress")
            if isinstance(progress, bool):
                raise ValueError("progress must be a number")
            progress = float(progress) if progress is not None else 0.0
            if not math.isfinite(progress):
                raise ValueError("progress must be finite")
            if progress < 0:
                progress = 0.0
            entries.append({
                "id": fact.get("id"),
                "key": str(fact.get("key") or ""),
                "name": name,
                "target": target,
                "unit": str(stored.get("unit") or ""),
                "progress": progress,
                "added": str(stored.get("added") or ""),
            })
        except Exception:  # noqa: BLE001
            broken += 1
    entries.sort(key=lambda e: e["name"].lower())
    return entries, broken


def _find_goal(entries: list, name: str):
    wanted = _identity_key(name)
    for entry in entries:
        if _identity_key(entry["name"]) == wanted:
            return entry
    return None


def _goal_line(entry: dict) -> str:
    target = entry["target"]
    progress = entry["progress"]
    unit = f" {entry['unit']}" if entry["unit"] else ""
    pct = (progress / target * 100.0) if target > 0 else 0.0
    line = (f"• {entry['name']} — {progress:g}{unit} of "
            f"{target:g}{unit} ({pct:.0f}%)")
    if progress >= target:
        line += " — complete."
    return line


def _save_goal(entry: dict) -> bool:
    """Persist one goal (the stored shape). Returns save_fact's
    landed bool — Tier 7, same reason as _save_watch."""
    try:
        return bool(_store().save_fact(
            _GOALS_CATEGORY,
            entry.get("key") or _identity_key(entry["name"]),
            json.dumps({"name": entry["name"],
                        "target": entry["target"],
                        "unit": entry["unit"],
                        "progress": entry["progress"],
                        "added": entry["added"]})))
    except Exception:  # noqa: BLE001 — a failed save reads as False
        return False


def goal_tracker(action: str = "", name: str = "", target=0,
                 unit: str = "", progress=0) -> str:
    """Track your own goals: 'add' records one with a target
    (unit optional, e.g. 'pages', 'km'), 'list' shows each with
    its progress against the target, 'update' sets the current
    progress, 'remove' drops one by name. Targets and progress
    are plain numbers, no currency assumed."""
    action = str(action or "").strip().lower()
    if action not in ("add", "list", "update", "remove"):
        return ("Goal actions are 'add', 'list', 'update' and "
                "'remove' — e.g. goal_tracker with action 'add', "
                "a name and a target.")
    try:
        entries, broken = _load_goals()
    except Exception as e:  # noqa: BLE001
        return f"Couldn't read the goals: {e}"
    broken_note = ""
    if broken:
        broken_note = (f" ({broken} stored goal"
                       f"{'s' if broken != 1 else ''} couldn't "
                       "be read and were skipped.)")
    if action == "list":
        if not entries:
            return ("No goals yet. Add one with goal_tracker, "
                    f"action 'add', a name and a target."
                    f"{broken_note}")
        lines = [f"Goals ({len(entries)}):"]
        lines += [_goal_line(e) for e in entries[:_LIST_CAP]]
        if len(entries) > _LIST_CAP:
            lines.append(
                f"...and {len(entries) - _LIST_CAP} more goals "
                "not shown.")
        if broken:
            lines.append(broken_note.strip())
        return "\n".join(lines)
    clean = " ".join(str(name or "").split())
    if not clean:
        return "That needs the goal's name."
    if len(clean) > _MAX_ITEM_CHARS:
        return (f"That name is {len(clean)} characters — names "
                f"are capped at {_MAX_ITEM_CHARS}.")
    existing = _find_goal(entries, clean)
    if action == "add":
        if existing is not None:
            return (f"'{existing['name']}' is already a goal — "
                    "update its progress with action 'update'.")
        value = _coerce_float(target)
        if value is None or value <= 0:
            return ("Adding a goal needs a target more than "
                    "zero.")
        payload = {"name": clean, "target": value,
                   "unit": " ".join(str(unit or "").split())
                   [:_MAX_TITLE_CHARS],
                   "progress": 0.0, "added": _today_iso()}
        if not _save_goal(payload):
            return ("I tried to add that goal but couldn't confirm "
                    "it stuck — nothing was claimed.")
        try:
            after, _b = _load_goals()
            saved = _find_goal(after, clean) is not None
        except Exception:  # noqa: BLE001
            saved = False
        if not saved:
            return ("I tried to add that goal but couldn't "
                    "confirm it stuck — nothing was claimed.")
        unit_text = f" {payload['unit']}" if payload["unit"] else ""
        return (f"Added the goal '{clean}': target "
                f"{value:g}{unit_text}.")
    # action == "update" / "remove"
    if existing is None:
        known = (_known_names(entries, "name")
                 if entries else "")
        extra = (f" Your goals: {known}." if known else
                 " You have no goals yet.")
        return (f"There's no goal called '{clean}'.{extra}")
    if action == "remove":
        try:
            _store().delete_fact(existing["id"])
        except Exception as e:  # noqa: BLE001
            return f"Couldn't remove the goal: {e}"
        try:
            after, _b = _load_goals()
            gone = _find_goal(after, clean) is None
        except Exception:  # noqa: BLE001
            gone = False
        if not gone:
            return ("I tried to remove that goal but it's still "
                    "there — nothing was claimed.")
        return f"Removed the goal '{existing['name']}'."
    # action == "update"
    value = _coerce_float(progress)
    if value is None or value < 0:
        return ("Updating a goal needs its current progress, a "
                "number zero or more.")
    payload = dict(existing)
    payload["progress"] = value
    if not _save_goal(payload):
        return ("I tried to update that goal but couldn't confirm "
                "it stuck — nothing was claimed.")
    try:
        after, _b = _load_goals()
        saved = _find_goal(after, clean)
        ok = saved is not None and saved["progress"] == value
    except Exception:  # noqa: BLE001
        ok = False
    if not ok:
        return ("I tried to update that goal but couldn't "
                "confirm it stuck — nothing was claimed.")
    unit_text = f" {existing['unit']}" if existing["unit"] else ""
    pct = (value / existing["target"] * 100.0
           if existing["target"] > 0 else 0.0)
    result = (f"'{existing['name']}': {value:g}{unit_text} of "
              f"{existing['target']:g}{unit_text} ({pct:.0f}%)")
    if value >= existing["target"]:
        result += " — complete. Well done."
    return result + "."
