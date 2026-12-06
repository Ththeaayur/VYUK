"""§7 item 9 — application-adapter FRAMEWORK ONLY (parent draft).

An adapter is a control profile for one application: its identity
signatures, its vocabulary, its quirks, its safe/confirm action
lists, and its terms status::

    {app_id, identity_signatures, vocabulary, quirks, safe_actions,
     confirm_actions, terms_status, adapter_version,
     verified_app_versions}

This module is the FRAMEWORK — registry, signature matching,
vocabulary resolution, quirk-failure refusal, safe/confirm
enforcement, generic fallback, and receipt naming. It ships ZERO
app adapters: the owner has not yet picked the first three (open
D6 question), and no adapter is guessed into existence here.

Rules (from the §7 item-9 definition, which extends — never
weakens — the existing refusal semantics):

* Adapters are data + small resolvers on top of items 1–4. They
  never fork the funnel, the gate stack, or the receipt store:
  this module RESOLVES a goal to a menu path, a dialog spec, or
  a declared action — it never invokes, clicks, types, or
  dispatches anything. Execution stays with the funnel and the
  item-3 / item-4 engines, under C-14 approve-first.
* G2 LICENCE GATE IS ABSOLUTE. Every adapter record starts with
  ``terms_status`` UNREAD, and registration refuses any other
  starting value. The framework refuses to mark an adapter
  shippable until its vendor SDK/API licence (where depended on)
  and app automation terms (where restricted) are read and
  recorded via :func:`record_terms` (or explicitly ruled not
  applicable, with a reason, via :func:`mark_terms_not_applicable`).
  An adapter with unread terms ships nothing.
* Signature matching is positive evidence or nothing. A
  foreground identity matches a signature only when every field
  the signature names matches (process name compared
  case-insensitively; window class exact; title substring
  containment). No match → generic UIA fallback + honest note,
  never a guessed profile. A signature mismatch disables the
  adapter for that resolution (generic fallback + note), never a
  forced fit. Two adapters matching one foreground identity is
  ambiguous → generic fallback + note naming both, never a pick.
* Vocabulary is exact, never nearest. A spoken goal is
  normalised (stripped, lowercased, whitespace collapsed) and
  looked up verbatim in the adapter's vocabulary. An unknown
  phrase refuses, naming the phrase — it never resolves to a
  similar-sounding entry.
* Quirk failure refuses with the quirk named, never a pixel
  workaround. A vocabulary entry that depends on a quirk whose
  ``working`` flag is False refuses; a quirk that stops working
  is removed from the adapter, not worked around.
* Safe/confirm lists are enforced through this resolution, on
  top of (never instead of) the gate stack: an action in neither
  list refuses as undeclared; an action in ``confirm_actions``
  stops with ``needs_confirmation=True`` and resolves nothing
  until the caller re-resolves with ``confirmed=True``.
* Adapter versions are pinned to the app versions they were
  verified against. A supplied app version outside
  ``verified_app_versions`` disables the adapter for that
  resolution (generic fallback + note). A resolution with no
  app version supplied is honest about it (``version_pinned``
  False; the receipt says the version was not supplied).
* By-design walls are never adapter scope: registration refuses
  any vocabulary entry naming a password field, a CAPTCHA, or a
  secure-desktop target, and adapters never bundle vendor code
  or credentials.

The module never touches the screen, the funnel, or the gate
stack: resolution takes an explicit foreground identity, so
every rule is drivable headless. Real app behaviour — real
signatures, real vocabularies, real terms reads — stays field
work per adapter and is not claimed here.
"""

from __future__ import annotations

import copy

GENERIC_NOTE = "no profile for this app — using generic controls"

# Phase 17.2 — the explored-adapter version. An adapter built by
# exploration (register_explored) starts here; it never claims a
# hand-written version number.
EXPLORED_VERSION = "explored-1"

# Phase 17.2 — graduation bar, the 10e bar (2 verified replays
# to trust). An explored adapter is UNPROVEN until this many
# verified sessions use it successfully.
GRADUATION_SESSIONS = 2

# Phase 17.2 — explored-adapter persistence (the playbook_store
# pattern: one JSON file under DATA_DIR, load never raises, a
# corrupt file degrades to empty with a note and is left
# untouched). The registry is still the one store (D-NEWAPP-5);
# this file is its disk backing for explored records only —
# hand-written adapters stay code, registered at import.
EXPLORED_ADAPTERS_FILENAME = "explored_adapters.json"
EXPLORED_ADAPTERS_FORMAT_VERSION = 1

# Phase 17.2 — names a probe NEVER clicks during exploration.
# Destructive / irreversible actions are not probed (the confirm
# gate asks first, or the probe refuses). Substring match on the
# cleaned control name; "close" is in the list deliberately —
# closing things during exploration destroys the user's session.
_PROBE_NEVER_NAMES = (
    "delete", "remove", "uninstall", "format", "shutdown",
    "restart", "quit", "erase", "wipe", "discard", "close",
    "exit", "sign out", "log out", "reset", "clear all",
)

TERMS_UNREAD = "unread"
TERMS_READ = "read"
TERMS_NOT_APPLICABLE = "not_applicable"
_TERMS_STATUSES = (TERMS_UNREAD, TERMS_READ, TERMS_NOT_APPLICABLE)

_DIALOG_ACTIONS = ("open", "save", "folder")

_WALL_WORDS = ("password", "captcha", "secure desktop", "uac prompt")


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------

_REGISTRY: dict = {}

# Phase 17.2 — struck (app, version) pairs: {app_id: {"versions":
# [...], "reason": str}}. A struck pair never re-proves on the
# same evidence (register_explored refuses it); a new app version
# may be explored again (new evidence). Persisted with the
# explored records (see load/save_explored_adapters).
_STRUCK: dict = {}

# Phase 17.2 — where explored records persist (set by
# load_explored_adapters; None until then means "session only",
# and mutations save nothing).
_EXPLORED_PATH = None


def reset_registry() -> None:
    """Empty the adapter registry (tests; never a product path).
    Also clears strikes and the configured persistence path, so a
    test starts from a clean explored state."""
    global _EXPLORED_PATH
    _REGISTRY.clear()
    _STRUCK.clear()
    _EXPLORED_PATH = None


def list_adapters() -> list:
    """Registered app ids, sorted — never adapter records themselves."""
    return sorted(_REGISTRY)


def get_adapter(app_id):
    """A COPY of the registered record, or None. Callers never get
    the live record, so a caller cannot mutate the registry.
    The copy is deep: the nested vocabulary / quirks / signature
    dicts are copied too (a shallow copy would share them)."""
    record = _REGISTRY.get(str(app_id or ""))
    return copy.deepcopy(record) if record is not None else None


def shortcut_for(app_id, action):
    """Phase 17.2 (D-SPEED-4) — the keyboard shortcut for one
    declared adapter action, or None. ``action`` is the gate-stack
    action string (``menu:...`` / ``dialog:...`` / ``action:...``,
    as :func:`_entry_action` builds it); the value is a list of
    ``press_hotkey``-format combos, one press per element (a chord
    is several elements, pressed in order). A shortcut is only
    ever returned for an action the adapter declares — a shortcut
    for an undeclared action cannot exist, because registration
    refuses it. Never raises."""
    try:
        record = _REGISTRY.get(str(app_id or ""))
        if record is None:
            return None
        shortcuts = record.get("shortcuts") or {}
        found = shortcuts.get(str(action or ""))
        if not found:
            return None
        return [str(combo) for combo in found]
    except Exception:  # noqa: BLE001 — a shortcut lookup never breaks a turn
        return None


def struck_adapters() -> list:
    """Phase 17.2 — app ids with a live strike (app, version)
    record, sorted. A struck adapter never re-proves on the same
    evidence (see :func:`strike_adapter`)."""
    return sorted(_STRUCK)


def struck_reason(app_id):
    """Phase 17.2 — the strike record for an app id, or None:
    {"versions": [...], "reason": str}."""
    record = _STRUCK.get(str(app_id or ""))
    return dict(record) if record is not None else None


def remove_adapter(app_id) -> bool:
    """Remove a registration. Returns True when one existed."""
    return _REGISTRY.pop(str(app_id or ""), None) is not None


# ---------------------------------------------------------------------------
# Validation (registration refuses, never repairs)
# ---------------------------------------------------------------------------

def _refusal(code, reason) -> dict:
    return {"code": code, "reason": reason}


def _fail(code, reason, **extra) -> dict:
    result = {"ok": False, "mode": None, "adapter_id": None,
              "adapter_version": None, "app_version": None,
              "version_pinned": False, "action": None, "kind": None,
              "target": None, "needs_confirmation": False,
              "note": None, "refusal": _refusal(code, reason)}
    result.update(extra)
    return result


def _clean_phrase(phrase) -> str:
    return " ".join(str(phrase or "").split()).lower()


def _validate_signature(signature, index) -> str | None:
    if not isinstance(signature, dict) or not signature:
        return "identity signature %d is empty or not an object" % index
    allowed = {"proc", "window_class", "title_substring"}
    unknown = sorted(set(signature) - allowed)
    if unknown:
        return ("identity signature %d names unknown fields: %s "
                "(proc, window_class, title_substring only)"
                % (index, ", ".join(unknown)))
    for field in ("proc", "window_class", "title_substring"):
        value = signature.get(field)
        if value is not None and not str(value).strip():
            return "identity signature %d has an empty %s" % (index, field)
    return None


def _validate_vocabulary_entry(phrase, entry, quirks) -> str | None:
    if not isinstance(entry, dict):
        return "vocabulary entry '%s' is not an object" % phrase
    kind = entry.get("kind")
    if kind == "menu":
        from . import menu_paths as _mp  # Phase 3 S7a-2: menu_paths already in core/desktop/  # Phase 3 S7a: menu_paths moved to core/desktop/
        segments = _mp.parse_path(entry.get("path"))
        if not segments:
            return ("vocabulary entry '%s' names a menu with an "
                    "empty path" % phrase)
    elif kind == "dialog":
        error = _validate_dialog_spec(entry)
        if error is not None:
            return "vocabulary entry '%s': %s" % (phrase, error)
    elif kind == "action":
        pass
    else:
        return ("vocabulary entry '%s' has unknown kind '%s' "
                "(menu, dialog, action only)" % (phrase, kind))
    quirk = entry.get("quirk")
    if quirk is not None and quirk not in quirks:
        return ("vocabulary entry '%s' depends on undeclared quirk "
                "'%s'" % (phrase, quirk))
    haystack = " ".join(str(value) for value in entry.values()
                        if not isinstance(value, (dict, list))).lower()
    for word in _WALL_WORDS:
        if word in haystack or word in phrase:
            return ("vocabulary entry '%s' touches a by-design wall "
                    "(%s) — adapters never do" % (phrase, word))
    return None


def _validate_dialog_spec(entry) -> str | None:
    action = entry.get("action")
    if action not in _DIALOG_ACTIONS:
        return "unknown dialog action '%s' (open, save, folder)" % action
    if action == "folder" and entry.get("filename"):
        return "a folder pick takes no filename"
    if action in ("open", "save") and not str(entry.get("filename") or "").strip():
        return "a file %s needs a filename" % action
    return None


def _validate_adapter(record) -> str | None:
    """None when valid, else the refusal reason. Never repairs."""
    if not isinstance(record, dict):
        return "an adapter record must be an object"
    app_id = str(record.get("app_id") or "").strip()
    if not app_id:
        return "an adapter needs an app_id"
    signatures = record.get("identity_signatures")
    if not isinstance(signatures, list) or not signatures:
        return "adapter '%s' needs at least one identity signature" % app_id
    for index, signature in enumerate(signatures):
        error = _validate_signature(signature, index)
        if error is not None:
            return "adapter '%s': %s" % (app_id, error)
    vocabulary = record.get("vocabulary")
    if not isinstance(vocabulary, dict) or not vocabulary:
        return "adapter '%s' needs a non-empty vocabulary" % app_id
    quirks = record.get("quirks") or {}
    if not isinstance(quirks, dict):
        return "adapter '%s' quirks must be an object" % app_id
    for name, quirk in quirks.items():
        if not isinstance(quirk, dict) or not str(quirk.get("description") or "").strip():
            return ("adapter '%s' quirk '%s' needs a description"
                    % (app_id, name))
        if "working" in quirk and not isinstance(quirk["working"], bool):
            return ("adapter '%s' quirk '%s' working flag must be "
                    "true/false" % (app_id, name))
    for phrase, entry in vocabulary.items():
        if not _clean_phrase(phrase):
            return "adapter '%s' has an empty vocabulary phrase" % app_id
        error = _validate_vocabulary_entry(_clean_phrase(phrase), entry, quirks)
        if error is not None:
            return "adapter '%s': %s" % (app_id, error)
    safe = record.get("safe_actions") or []
    confirm = record.get("confirm_actions") or []
    if not isinstance(safe, (list, tuple)) or not isinstance(confirm, (list, tuple)):
        return "adapter '%s' safe/confirm actions must be lists" % app_id
    overlap = sorted(set(safe) & set(confirm))
    if overlap:
        return ("adapter '%s' lists actions as both safe and confirm: %s"
                % (app_id, ", ".join(overlap)))
    # Phase 17.2 (D-SPEED-4) — shortcuts: an optional mapping from
    # a declared action string to the keyboard combos that do the
    # same job (press_hotkey format, one press per list element).
    # A shortcut for an undeclared action is a lie the ladder
    # would act on, so registration refuses it — exactly like an
    # undeclared vocabulary action. Each combo must be a non-empty
    # string; the input ladder validates the actual keys at press
    # time (10d), so this check stays structural.
    shortcuts = record.get("shortcuts") or {}
    if not isinstance(shortcuts, dict):
        return "adapter '%s' shortcuts must be an object" % app_id
    declared = set(safe) | set(confirm)
    for action, combos in shortcuts.items():
        if action not in declared:
            return ("adapter '%s' shortcut names undeclared action "
                    "'%s' — declare it safe or confirm first"
                    % (app_id, action))
        if (not isinstance(combos, (list, tuple)) or not combos
                or any(not str(combo or "").strip()
                       for combo in combos)):
            return ("adapter '%s' shortcut for '%s' must be a "
                    "non-empty list of key combos" % (app_id, action))
    # Every vocabulary action must be declared safe or confirm;
    # an undeclared action is never run through the adapter.
    declared = set(safe) | set(confirm)
    for phrase, entry in vocabulary.items():
        action = _entry_action(entry)
        if action not in declared:
            return ("adapter '%s' vocabulary '%s' names undeclared "
                    "action '%s' — declare it safe or confirm first"
                    % (app_id, _clean_phrase(phrase), action))
    if record.get("terms_status", TERMS_UNREAD) != TERMS_UNREAD:
        return ("adapter '%s' must start with terms_status '%s' — "
                "terms are recorded after registration, never "
                "asserted at it" % (app_id, TERMS_UNREAD))
    version = str(record.get("adapter_version") or "").strip()
    if not version:
        return "adapter '%s' needs an adapter_version" % app_id
    verified = record.get("verified_app_versions") or []
    if not isinstance(verified, list):
        return "adapter '%s' verified_app_versions must be a list" % app_id
    return None


def _entry_action(entry) -> str:
    """The gate-stack action name a vocabulary entry resolves to."""
    if entry.get("kind") == "menu":
        from . import menu_paths as _mp  # Phase 3 S7a-2: menu_paths already in core/desktop/  # Phase 3 S7a: menu_paths moved to core/desktop/
        segments = _mp.parse_path(entry.get("path"))
        return "menu:" + " → ".join(segments) if segments else "menu:"
    if entry.get("kind") == "dialog":
        return "dialog:" + str(entry.get("action"))
    return "action:" + str(entry.get("name") or entry.get("action") or "")


def _store(record, *, explored: bool) -> dict:
    """Validate + store one adapter record (the shared step of
    register() and register_explored()). Returns {ok, adapter_id}
    or {ok: False, refusal}. A failed registration stores
    nothing. Explored records carry the UNPROVEN markers
    (explored True, 0 verified sessions, not graduated); the
    caller supplies the version + verified versions."""
    error = _validate_adapter(record)
    if error is not None:
        return {"ok": False, "adapter_id": None,
                "refusal": _refusal("invalid-adapter", error)}
    app_id = str(record["app_id"]).strip()
    if app_id in _REGISTRY:
        return {"ok": False, "adapter_id": None,
                "refusal": _refusal(
                    "duplicate-adapter",
                    "adapter '%s' is already registered" % app_id)}
    stored = copy.deepcopy({
        "app_id": app_id,
        "identity_signatures": [dict(sig) for sig in record["identity_signatures"]],
        "vocabulary": {_clean_phrase(p): dict(e)
                       for p, e in record["vocabulary"].items()},
        "quirks": {name: dict(quirk)
                   for name, quirk in (record.get("quirks") or {}).items()},
        "safe_actions": list(record.get("safe_actions") or []),
        "confirm_actions": list(record.get("confirm_actions") or []),
        "shortcuts": {str(action): [str(combo) for combo in combos]
                      for action, combos
                      in (record.get("shortcuts") or {}).items()},
        "terms_status": TERMS_UNREAD,
        "terms_evidence": None,
        "adapter_version": str(record["adapter_version"]).strip(),
        "verified_app_versions": list(record.get("verified_app_versions") or []),
        # Phase 17.2 — explored markers. Hand-written adapters are
        # explored False with no session count; explored adapters
        # start UNPROVEN (0 sessions, not graduated) and graduate
        # through note_adapter_session.
        "explored": bool(explored),
        "verified_sessions": 0,
        "graduated": False,
    })
    _REGISTRY[app_id] = stored
    return {"ok": True, "adapter_id": app_id}


def register(record) -> dict:
    """Register one adapter record. Returns {ok, adapter_id} or
    {ok: False, refusal}. A failed registration stores nothing."""
    return _store(record, explored=False)


def register_explored(*, app_id, identity_signatures, vocabulary,
                      safe_actions, confirm_actions, quirks=None,
                      shortcuts=None, app_version=None) -> dict:
    """Phase 17.2 (D5) — register an adapter built by exploration.

    Takes exploration EVIDENCE (foreground identity, verified
    control names, verified actions, quirks found, app version)
    and builds a validated adapter record through the existing
    :func:`_validate_adapter` — then registers it as UNPROVEN:
    ``adapter_version`` is "explored-1", ``terms_status`` UNREAD
    (the G2 gate, inherited — explored adapters ship nothing
    until their terms are read or ruled not applicable),
    ``verified_app_versions`` is [the observed version] (or []
    when none was observed), 0 verified sessions, not graduated.

    Refuses (storing nothing): a duplicate app id, an invalid
    record, and a STRUCK (app, version) pair — a struck adapter
    never re-proves on the same evidence. A new app version may
    be explored again (new evidence). Persists when an explored
    path is configured (see load_explored_adapters). Never
    raises."""
    try:
        app_id = str(app_id or "").strip()
        if not app_id:
            return {"ok": False, "adapter_id": None,
                    "refusal": _refusal(
                        "invalid-adapter", "an explored adapter needs "
                        "an app_id")}
        struck = _STRUCK.get(app_id)
        if struck is not None:
            versions = struck.get("versions") or []
            version = (str(app_version).strip()
                       if app_version is not None else "")
            if not version or version in versions:
                return {"ok": False, "adapter_id": None,
                        "refusal": _refusal(
                            "struck-adapter",
                            "adapter '%s' was struck (%s) and never "
                            "re-proves on the same evidence"
                            % (app_id,
                               struck.get("reason") or "no reason given"))}
        record = {
            "app_id": app_id,
            "identity_signatures": identity_signatures,
            "vocabulary": vocabulary,
            "quirks": quirks or {},
            "safe_actions": safe_actions,
            "confirm_actions": confirm_actions,
            "shortcuts": shortcuts or {},
            "adapter_version": EXPLORED_VERSION,
            "verified_app_versions": (
                [str(app_version).strip()]
                if app_version is not None
                and str(app_version).strip() else []),
        }
        result = _store(record, explored=True)
        if result.get("ok"):
            _save_explored_quietly()
        return result
    except Exception as exc:  # noqa: BLE001 — exploration never breaks a turn
        return {"ok": False, "adapter_id": None,
                "refusal": _refusal("invalid-adapter", str(exc))}


def note_adapter_session(app_id, verified, reason="") -> dict:
    """Phase 17.2 (D-NEWAPP-6) — count one session in an explored
    app toward graduation. ``verified`` True means the session
    used the adapter successfully (its entries verified by
    effect); at GRADUATION_SESSIONS verified sessions the adapter
    graduates to proven. ``verified`` False means a definitive
    failure: the adapter drops back to unproven (graduated False,
    count reset to 0) — it must re-prove. A strike (permanent) is
    :func:`strike_adapter`, not this. Hand-written adapters have
    no session count; noting one for them is a refusal, not a
    silent no-op. Returns {ok, adapter_id, verified_sessions,
    graduated} or {ok: False, refusal}. Persists when configured.
    Never raises."""
    try:
        record = _REGISTRY.get(str(app_id or ""))
        if record is None:
            return {"ok": False, "adapter_id": None,
                    "refusal": _refusal(
                        "unknown-adapter",
                        "no adapter '%s' is registered" % app_id)}
        if not record.get("explored"):
            return {"ok": False, "adapter_id": None,
                    "refusal": _refusal(
                        "not-explored",
                        "adapter '%s' is hand-written — explored "
                        "session counting does not apply" % app_id)}
        if verified:
            record["verified_sessions"] = (
                int(record.get("verified_sessions") or 0) + 1)
            if record["verified_sessions"] >= GRADUATION_SESSIONS:
                record["graduated"] = True
        else:
            # A definitive failure strikes the adapter back to
            # unproven: the count restarts, graduation is lost.
            record["verified_sessions"] = 0
            record["graduated"] = False
        _save_explored_quietly()
        return {"ok": True, "adapter_id": record["app_id"],
                "verified_sessions": record["verified_sessions"],
                "graduated": bool(record["graduated"])}
    except Exception as exc:  # noqa: BLE001 — session counting never breaks a turn
        return {"ok": False, "adapter_id": None,
                "refusal": _refusal("session-noted-failed", str(exc))}


def note_adapter_quirk(app_id, name, description) -> dict:
    """Phase 17.5 (P3) — record a quirk on an adapter: something
    about this app does not work as the adapter says (a shortcut
    that failed to press, a control that never responds). The
    quirk is stored as {description, working: False} under
    ``name`` (a slug, e.g. "shortcut-ctrl-s-failed"); a vocabulary
    entry naming that quirk refuses through ``resolve()`` rather
    than falling back to a pixel workaround. An empty name or
    description refuses. Explored adapters persist the quirk
    (the explored-adapters snapshot carries quirks); a shipped
    adapter's quirk lasts the session only — the snapshot holds
    explored records, and persisting shipped-adapter quirks is a
    follow-up, not a silent second store. Returns {ok,
    adapter_id, quirk, persisted} or {ok: False, refusal}.
    Never raises."""
    try:
        record = _REGISTRY.get(str(app_id or ""))
        if record is None:
            return {"ok": False, "adapter_id": None,
                    "refusal": _refusal(
                        "unknown-adapter",
                        "no adapter '%s' is registered" % app_id)}
        slug = str(name or "").strip()
        detail = str(description or "").strip()
        if not slug or not detail:
            return {"ok": False, "adapter_id": None,
                    "refusal": _refusal(
                        "quirk-needs-detail",
                        "a quirk needs a name and a description — "
                        "neither may be empty")}
        quirks = record.get("quirks")
        if not isinstance(quirks, dict):
            quirks = record["quirks"] = {}
        quirks[slug] = {"description": detail, "working": False}
        persisted = False
        if record.get("explored"):
            _save_explored_quietly()
            persisted = True
        return {"ok": True, "adapter_id": record["app_id"],
                "quirk": slug, "persisted": persisted}
    except Exception as exc:  # noqa: BLE001 — quirk notes never
        return {"ok": False, "adapter_id": None,  # break a turn
                "refusal": _refusal("quirk-noted-failed", str(exc))}


def strike_adapter(app_id, reason) -> dict:
    """Phase 17.2 (D-NEWAPP-6) — strike an explored adapter,
    permanently, for its observed versions. The registration is
    removed (identify() no longer matches it) and the (app,
    version) pair is recorded in _STRUCK, so register_explored
    refuses it on the same evidence forever; a new app version
    may be explored again. A strike needs a reason — an empty
    reason refuses. Returns {ok, adapter_id, struck} or
    {ok: False, refusal}. Persists when configured. Never
    raises."""
    try:
        app_id = str(app_id or "").strip()
        if not str(reason or "").strip():
            return {"ok": False, "adapter_id": None,
                    "refusal": _refusal(
                        "strike-reason-required",
                        "a strike needs a reason — an empty reason "
                        "keeps the adapter registered")}
        record = _REGISTRY.pop(app_id, None)
        versions = []
        if record is not None:
            versions = list(record.get("verified_app_versions") or [])
        previous = _STRUCK.get(app_id) or {}
        merged = sorted(set(list(previous.get("versions") or [])
                            + versions))
        _STRUCK[app_id] = {"versions": merged,
                           "reason": str(reason).strip()}
        _save_explored_quietly()
        return {"ok": True, "adapter_id": app_id, "struck": True,
                "was_registered": record is not None}
    except Exception as exc:  # noqa: BLE001 — a strike never breaks a turn
        return {"ok": False, "adapter_id": None,
                "refusal": _refusal("strike-failed", str(exc))}


# ---------------------------------------------------------------------------
# Explored-adapter persistence (the playbook_store pattern)
# ---------------------------------------------------------------------------

def default_explored_adapters_path():
    """The explored-adapters file under DATA_DIR (or None when the
    config cannot be read — session-only mode). Never raises."""
    try:
        from ..config import DATA_DIR as _DATA_DIR

        from pathlib import Path as _Path

        return _Path(_DATA_DIR) / EXPLORED_ADAPTERS_FILENAME
    except Exception:  # noqa: BLE001 — no config: no persistence
        return None


def load_explored_adapters(path=None) -> tuple[list, int]:
    """Load explored adapters + strikes from disk into the
    registry. Returns (notes, count). Never raises: a missing
    file is an empty store with a note; a corrupt file is an
    empty store with a note and the file is left untouched;
    records that fail _validate_adapter are dropped with a note
    each. Hand-written adapters already registered are never
    overwritten (a stored record for an existing app id is
    skipped with a note). Sets the persistence path, so later
    mutations save. Idempotent for a second load of the same
    file (duplicates are skipped, not doubled)."""
    global _EXPLORED_PATH
    import json as _json

    from pathlib import Path as _Path

    notes: list = []
    target = _Path(path) if path is not None \
        else default_explored_adapters_path()
    _EXPLORED_PATH = target
    if target is None:
        return (["no explored-adapters path configured; "
                 "explored adapters are session-only"], 0)
    if not target.exists():
        return ([f"no persisted explored adapters at {target}; "
                 "starting empty"], 0)
    try:
        raw = _json.loads(target.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — corrupt file degrades, never crashes
        return ([f"persisted explored adapters are unreadable ({exc}); "
                 f"starting empty; file left untouched at {target}"], 0)
    if not isinstance(raw, dict) \
            or raw.get("version") != EXPLORED_ADAPTERS_FORMAT_VERSION:
        return (["persisted explored adapters have an unsupported "
                 "format; starting empty; file left untouched"], 0)
    loaded = 0
    struck = raw.get("struck")
    if isinstance(struck, dict):
        for app_id, entry in struck.items():
            if isinstance(entry, dict) and str(app_id or "").strip():
                _STRUCK[str(app_id).strip()] = {
                    "versions": [str(v) for v in
                                 (entry.get("versions") or [])],
                    "reason": str(entry.get("reason") or "")}
    adapters = raw.get("adapters")
    if not isinstance(adapters, dict):
        notes.append("persisted explored adapters have no adapters "
                     "mapping; starting empty")
        return (notes, 0)
    for app_id, record in adapters.items():
        if not isinstance(record, dict):
            notes.append(f"dropped an explored record with no object "
                         f"for '{app_id}'")
            continue
        if str(app_id or "").strip() in _REGISTRY:
            notes.append(f"explored adapter '{app_id}' is already "
                         "registered — stored copy skipped")
            continue
        error = _validate_adapter(record)
        if error is not None:
            notes.append(f"dropped explored adapter '{app_id}': {error}")
            continue
        stored = dict(record)
        stored["explored"] = True
        stored["verified_sessions"] = int(
            record.get("verified_sessions") or 0)
        stored["graduated"] = bool(record.get("graduated"))
        # A recorded terms read survives reload (the G2 evidence
        # is the point); an absent or invalid status starts UNREAD.
        if record.get("terms_status") not in _TERMS_STATUSES:
            stored["terms_status"] = TERMS_UNREAD
            stored["terms_evidence"] = None
        _REGISTRY[str(app_id).strip()] = stored
        loaded += 1
    return (notes, loaded)


def _explored_snapshot() -> dict:
    """The persistable explored state: explored records + strikes,
    in file format. Hand-written adapters are never written."""
    return {
        "version": EXPLORED_ADAPTERS_FORMAT_VERSION,
        "adapters": {
            app_id: {key: value for key, value in record.items()}
            for app_id, record in _REGISTRY.items()
            if record.get("explored")},
        "struck": {app_id: dict(entry)
                   for app_id, entry in _STRUCK.items()},
    }


def save_explored_adapters(path=None) -> dict:
    """Write the explored state to disk (atomic-ish: temp file +
    replace). Returns {ok, path} or {ok: False, reason}. Never
    raises. A None path (and no configured path) means
    session-only mode — nothing is written, and that is ok."""
    import json as _json

    from pathlib import Path as _Path

    target = _Path(path) if path is not None else _EXPLORED_PATH
    if target is None:
        return {"ok": False, "reason": "no explored-adapters path "
                                       "configured (session-only)"}
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".tmp")
        tmp.write_text(_json.dumps(_explored_snapshot(), indent=2,
                                   sort_keys=True), encoding="utf-8")
        tmp.replace(target)
        return {"ok": True, "path": str(target)}
    except Exception as exc:  # noqa: BLE001 — a failed save never breaks a turn
        return {"ok": False, "reason": str(exc)}


def _save_explored_quietly() -> None:
    """Persist after a mutation when a path is configured; never
    raises, never reports (the mutation's own result carries the
    outcome — a failed save does not fail the mutation)."""
    try:
        if _EXPLORED_PATH is not None:
            save_explored_adapters()
    except Exception:  # noqa: BLE001 — persistence never breaks a mutation
        pass


# ---------------------------------------------------------------------------
# Terms gate (G2) — the only way an adapter becomes shippable
# ---------------------------------------------------------------------------

def record_terms(app_id, *, licence=None, terms=None, note="") -> dict:
    """Record a terms/licence read for an adapter. Requires at
    least one evidence reference (a licence/terms citation, never
    the licensed text itself and never a credential)."""
    record = _REGISTRY.get(str(app_id or ""))
    if record is None:
        return {"ok": False, "adapter_id": None,
                "refusal": _refusal("unknown-adapter",
                                    "no adapter '%s' is registered" % app_id)}
    evidence = " ".join(part for part in
                        (str(licence or "").strip(),
                         str(terms or "").strip(),
                         str(note or "").strip()) if part)
    if not evidence:
        return {"ok": False, "adapter_id": None,
                "refusal": _refusal(
                    "terms-evidence-required",
                    "a terms read needs a licence/terms citation — "
                    "an empty record keeps '%s' unshippable" % app_id)}
    record["terms_status"] = TERMS_READ
    record["terms_evidence"] = evidence
    return {"ok": True, "adapter_id": record["app_id"]}


def mark_terms_not_applicable(app_id, *, reason) -> dict:
    """Record that no vendor SDK/API licence is depended on and
    the app's terms do not restrict automation — with a reason.
    An empty reason refuses; the determination is recorded, not
    assumed."""
    record = _REGISTRY.get(str(app_id or ""))
    if record is None:
        return {"ok": False, "adapter_id": None,
                "refusal": _refusal("unknown-adapter",
                                    "no adapter '%s' is registered" % app_id)}
    if not str(reason or "").strip():
        return {"ok": False, "adapter_id": None,
                "refusal": _refusal(
                    "terms-evidence-required",
                    "a not-applicable determination needs a reason")}
    record["terms_status"] = TERMS_NOT_APPLICABLE
    record["terms_evidence"] = str(reason).strip()
    return {"ok": True, "adapter_id": record["app_id"]}


def shippability(app_id) -> dict:
    """{shippable, reason}. Shippable requires a recorded terms
    read (or a reasoned not-applicable), an adapter version, and
    at least one verified app version. Unread terms can never
    ship — that is the G2 gate, not a warning."""
    record = _REGISTRY.get(str(app_id or ""))
    if record is None:
        return {"shippable": False, "adapter_id": None,
                "reason": "no adapter '%s' is registered" % app_id}
    if record["terms_status"] == TERMS_UNREAD:
        return {"shippable": False, "adapter_id": record["app_id"],
                "reason": ("terms unread for '%s' — read the vendor "
                           "licence / app automation terms first"
                           % record["app_id"])}
    if not record["verified_app_versions"]:
        return {"shippable": False, "adapter_id": record["app_id"],
                "reason": ("no app version verified for '%s' — pin "
                           "at least one verified version"
                           % record["app_id"])}
    return {"shippable": True, "adapter_id": record["app_id"],
            "reason": "terms recorded; versions pinned"}


# ---------------------------------------------------------------------------
# Signature matching
# ---------------------------------------------------------------------------

def _signature_matches(signature, foreground) -> bool:
    proc = signature.get("proc")
    if proc is not None and str(proc).lower() != str(foreground.get("proc") or "").lower():
        return False
    window_class = signature.get("window_class")
    if window_class is not None and str(window_class) != str(foreground.get("window_class") or ""):
        return False
    substring = signature.get("title_substring")
    if substring is not None and str(substring) not in str(foreground.get("title") or ""):
        return False
    return True


def identify(foreground) -> dict:
    """Match a foreground identity against every registered
    adapter. Returns {matched: adapter_id | None, ambiguous: [...],
    note}. Ambiguity is a generic fallback, never a pick."""
    if not isinstance(foreground, dict):
        return {"matched": None, "ambiguous": [],
                "note": GENERIC_NOTE}
    matched = [app_id for app_id, record in _REGISTRY.items()
               if any(_signature_matches(sig, foreground)
                      for sig in record["identity_signatures"])]
    if len(matched) == 1:
        return {"matched": matched[0], "ambiguous": [], "note": None}
    if len(matched) > 1:
        return {"matched": None, "ambiguous": sorted(matched),
                "note": ("ambiguous foreground — %s both match; "
                         "using generic controls"
                         % " and ".join(sorted(matched)))}
    return {"matched": None, "ambiguous": [], "note": GENERIC_NOTE}


def _generic_result(note, app_version=None) -> dict:
    return {"ok": True, "mode": "generic", "adapter_id": None,
            "adapter_version": None, "app_version": app_version,
            "version_pinned": False, "action": None, "kind": None,
            "target": None, "needs_confirmation": False,
            "note": note, "refusal": None}


# ---------------------------------------------------------------------------
# Goal resolution (the framework's one entry point)
# ---------------------------------------------------------------------------

def resolve(goal, *, foreground, app_version=None, confirmed=False) -> dict:
    """Resolve a spoken goal through the foreground app's adapter.

    Procedure (the definition's resolution order): (1) identify
    the foreground app by signature; (2) load its adapter, or
    fall back to generic; (3) resolve the goal through the
    adapter's vocabulary (menu paths per item 3, dialog specs
    per item 4); (4) enforce safe/confirm lists; (5) the receipt
    names adapter + app version (see :func:`receipt_line`).

    A resolution never executes anything: a menu target is a
    path for the item-3 engine to invoke, a dialog target is a
    spec for the item-4 engine to drive, and a confirm-gated
    resolution stops before any of that."""
    identification = identify(foreground)
    if identification["matched"] is None:
        return _generic_result(identification["note"],
                               app_version=app_version)
    record = _REGISTRY[identification["matched"]]
    app_id = record["app_id"]
    if app_version is not None:
        app_version = str(app_version).strip()
        if app_version not in record["verified_app_versions"]:
            return _generic_result(
                "adapter '%s' is not verified against app version "
                "'%s' — using generic controls" % (app_id, app_version),
                app_version=app_version)
        pinned = True
    else:
        app_version = None
        pinned = False
    phrase = _clean_phrase(goal)
    if not phrase:
        return _fail("empty-goal", "no goal was named — name what to do "
                     "in the app.", mode="adapter", adapter_id=app_id,
                     adapter_version=record["adapter_version"],
                     app_version=app_version, version_pinned=pinned)
    entry = record["vocabulary"].get(phrase)
    if entry is None:
        return _fail("unknown-phrase",
                     "adapter '%s' has no vocabulary for '%s' — "
                     "say one of its known phrases, or use generic "
                     "controls." % (app_id, phrase),
                     mode="adapter", adapter_id=app_id,
                     adapter_version=record["adapter_version"],
                     app_version=app_version, version_pinned=pinned)
    quirk = entry.get("quirk")
    if quirk is not None:
        quirk_record = record["quirks"].get(quirk) or {}
        if quirk_record.get("working", True) is False:
            return _fail("quirk-failed",
                         "adapter '%s' quirk '%s' is not working "
                         "(%s) — that action refuses rather than "
                         "falling back to a pixel workaround."
                         % (app_id, quirk,
                            quirk_record.get("description") or "no detail"),
                         mode="adapter", adapter_id=app_id,
                         adapter_version=record["adapter_version"],
                         app_version=app_version, version_pinned=pinned)
    action = _entry_action(entry)
    if action in record["confirm_actions"] and not confirmed:
        return _fail("confirmation-required",
                     "adapter '%s' action '%s' needs confirmation — "
                     "confirm it explicitly, then resolve again."
                     % (app_id, action),
                     mode="adapter", adapter_id=app_id,
                     adapter_version=record["adapter_version"],
                     app_version=app_version, version_pinned=pinned,
                     needs_confirmation=True)
    if action not in record["safe_actions"] and action not in record["confirm_actions"]:
        # Unreachable through register() validation, kept as a
        # defence in depth: a mutated registry must not leak an
        # undeclared action into a resolution.
        return _fail("action-not-declared",
                     "adapter '%s' action '%s' is declared neither "
                     "safe nor confirm — it refuses."
                     % (app_id, action),
                     mode="adapter", adapter_id=app_id,
                     adapter_version=record["adapter_version"],
                     app_version=app_version, version_pinned=pinned)
    target = _entry_target(entry)
    return {"ok": True, "mode": "adapter", "adapter_id": app_id,
            "adapter_version": record["adapter_version"],
            "app_version": app_version, "version_pinned": pinned,
            "action": action, "kind": entry.get("kind"),
            "target": target, "needs_confirmation": False,
            "note": None, "refusal": None}


def _entry_target(entry) -> dict:
    if entry.get("kind") == "menu":
        from . import menu_paths as _mp  # Phase 3 S7a-2: menu_paths already in core/desktop/  # Phase 3 S7a: menu_paths moved to core/desktop/
        return {"path": _mp.parse_path(entry.get("path"))}
    if entry.get("kind") == "dialog":
        return {"action": entry.get("action"),
                "folder": entry.get("folder"),
                "filename": entry.get("filename"),
                "file_type": entry.get("file_type")}
    return {"name": entry.get("name") or entry.get("action")}


def receipt_line(resolution) -> str:
    """One line for receipts / activity records. Always names the
    adapter + app version for adapter resolutions, and says so
    plainly when the version was not supplied or the fallback
    was generic."""
    if not isinstance(resolution, dict):
        return "no adapter resolution"
    if resolution.get("mode") == "generic":
        note = resolution.get("note") or GENERIC_NOTE
        return "Generic controls — %s" % note
    if not resolution.get("ok"):
        refusal = resolution.get("refusal") or {}
        return "Adapter %s refused: %s" % (
            resolution.get("adapter_id") or "?",
            refusal.get("reason") or "no reason given")
    version = resolution.get("app_version")
    version_text = ("app version %s" % version) if version else (
        "app version not supplied — version pin unverified")
    return "Adapter %s v%s (%s) — %s" % (
        resolution.get("adapter_id"),
        resolution.get("adapter_version"),
        version_text,
        resolution.get("action"))


def receipt_fields(resolution) -> dict:
    """Structured receipt fields: adapter + versions, never raw
    arguments, never credentials."""
    if not isinstance(resolution, dict):
        return {}
    return {"adapter_id": resolution.get("adapter_id"),
            "adapter_version": resolution.get("adapter_version"),
            "app_version": resolution.get("app_version"),
            "version_pinned": bool(resolution.get("version_pinned")),
            "mode": resolution.get("mode"),
            "action": resolution.get("action")}


def describe(resolution) -> str:
    """Alias for receipt_line (mirrors the item-3 / item-4 shape)."""
    return receipt_line(resolution)


# ---------------------------------------------------------------------------
# Phase 17.2 — the explore loop (plan §2c, D1–D6)
#
# explore_app() is a COMPOSITION of existing readers + the existing
# click ladder, driven in sequence (tree -> marks -> probe ->
# vision fallback -> register_explored). It never touches the
# screen except through its injectables (read_tree / read_marks /
# probe / capture_fn / describe_image_fn), whose defaults are the
# production readers. Tests inject fakes; production on Windows
# uses the real ones. The function never raises: every failure is
# a result dict with ok False and a reason.
# ---------------------------------------------------------------------------

import re as _re
import time as _time

_QUOTED_SPAN_RE = _re.compile(r'"([^"]{2,80})"|\'([^\']{2,80})\'')


def _app_id_for_proc(proc) -> str:
    """"notepad.exe" -> "notepad"; a bare name lowercases as-is."""
    stem = str(proc or "").strip().lower()
    if stem.endswith(".exe"):
        stem = stem[:-4]
    return stem


def _probe_never(name) -> str | None:
    """The destructive-by-name refusal: the matched word, or None.
    A probe never clicks a control whose name carries one of these
    — the confirm gate asks first, or the probe refuses."""
    cleaned = _clean_phrase(name)
    for word in _PROBE_NEVER_NAMES:
        if word in cleaned:
            return word
    return None


def _default_read_tree(foreground) -> str:
    """The production tree read: uia_read_tree on the foreground
    title (max depth 3, max nodes 80 — the plan §2c bounds). Never
    raises: an unreadable window is an empty tree."""
    try:
        from . import uia_discover as _ud

        title = str((foreground or {}).get("title") or "")
        return str(_ud.uia_read_tree(title, max_depth=3, max_nodes=80)
                   or "")
    except Exception:  # noqa: BLE001 — an unreadable tree is empty, never a crash
        return ""


def _default_read_marks(foreground) -> list:
    """The production marks read: control_list_snapshot on the
    foreground title. Returns the marks table (list of {id, name,
    control_type, rect, source} dicts). Never raises."""
    try:
        from . import uia_marks as _um

        title = str((foreground or {}).get("title") or "")
        snapshot = _um.control_list_snapshot(title)
        controls = (snapshot or {}).get("controls") or []
        return [dict(mark) for mark in controls
                if isinstance(mark, dict)]
    except Exception:  # noqa: BLE001 — unreadable marks are an empty table
        return []


def _default_read_title() -> str:
    """The production foreground-title read (for the probe's
    effect check). Never raises."""
    try:
        from . import control as _control

        return str(_control.get_active_window() or "")
    except Exception:  # noqa: BLE001 — an unreadable title is ""
        return ""


def _default_probe(name, *, read_marks, read_title) -> dict:
    """The production probe: click the named control through the
    click-anywhere ladder (desktop route — the existing gate
    stack runs inside it), then verify by effect (10a D6): re-read
    the marks + the foreground title and compare with before.
    Returns {clicked, verified, detail}. A click whose effect
    cannot be observed is UNVERIFIED, never "known" (D3) — the
    control stays inventory, not vocabulary. Never raises."""
    before_marks = _marks_signature(read_marks() or [])
    before_title = read_title()
    try:
        from .. import click_anywhere_tool as _cat

        result = _cat.click_anywhere("click", target=str(name or ""),
                                     route="desktop")
    except Exception as exc:  # noqa: BLE001 — a broken ladder is a failed probe
        return {"clicked": False, "verified": False,
                "detail": f"click ladder failed: {exc}"}
    if not isinstance(result, dict) or not result.get("ok"):
        reason = ""
        if isinstance(result, dict):
            reason = str(result.get("reason") or "")
        return {"clicked": False, "verified": False,
                "detail": f"click refused or failed: {reason or 'no reason'}"}
    after_marks = _marks_signature(read_marks() or [])
    after_title = read_title()
    if after_title != before_title or after_marks != before_marks:
        return {"clicked": True, "verified": True,
                "detail": ("effect verified: the screen changed after "
                           "the click (title or controls differ)")}
    return {"clicked": True, "verified": False,
            "detail": ("clicked, but no effect could be observed "
                       "(title and controls unchanged) — unverified, "
                       "not knowledge")}


def _marks_signature(marks) -> tuple:
    """A comparable snapshot of a marks table: (name, type, rect)
    per mark, in order. The probe's before/after comparison."""
    signature = []
    for mark in marks or []:
        if not isinstance(mark, dict):
            continue
        rect = mark.get("rect")
        signature.append((
            str(mark.get("name") or ""),
            str(mark.get("control_type") or ""),
            tuple(rect) if isinstance(rect, (list, tuple)) else None,
        ))
    return tuple(signature)


def _default_capture() -> bytes:
    """The production capture for the vision fallback: one frame
    through the capture-gated screen evidence (a denylisted
    foreground yields no bytes). Never raises."""
    try:
        from .. import screen_qa as _sq

        evidence = _sq.collect_screen_evidence()
        return bytes((evidence or {}).get("image_bytes") or b"")
    except Exception:  # noqa: BLE001 — no frame: no vision fallback
        return b""


def _vision_candidates(text) -> list:
    """Candidate control names from a VLM description: its quoted
    spans. Prose around them is not a control name — only quoted
    spans are candidates, and each is still only a hypothesis
    until a probe verifies it by effect."""
    candidates = []
    for match in _QUOTED_SPAN_RE.finditer(str(text or "")):
        span = (match.group(1) or match.group(2) or "").strip()
        if span and span not in candidates:
            candidates.append(span)
    return candidates


def explore_app(foreground, task, *, read_tree=None, read_marks=None,
                probe=None, describe_image_fn=None, capture_fn=None,
                max_probes=5) -> dict:
    """Phase 17.2 — explore a brand-new app and remember the map.

    Triggered when identify() returns generic for the foreground,
    or by an explicit "explore this app". The loop (plan §2c):
    0. IDENTIFY (known adapter => use it, no explore); 1. READ
    (tree + marks, bounded); 2. MAP (controls the TASK touches,
    never the whole app — D2); 3. PROBE (safe actions only,
    verified by effect — D3; destructive names never probed);
    4. VISION FALLBACK (marks < 3 => describe_image names regions
    — D4, provenance vision, confidence low); 5. REMEMBER
    (register_explored — UNPROVEN, terms UNREAD, version
    "explored-1"); 6. GRADUATE (the explore run itself counts as
    verified session 1 when its probes verified — the second
    session comes from a later verified task in the app, counted
    through note_adapter_session by the task-completion path;
    see the build record).

    Returns a result dict: {ok, mode ("known" | "explored" |
    "failed"), adapter_id, app_id, announcement (what to say),
    map, probes, vocabulary, verified_sessions, graduated,
    steps_tried (for the playbook lesson caller — the lesson is
    recorded when the TASK completes, not here), timings}.
    Never raises."""
    t0 = _time.monotonic()
    timings: dict = {}

    def _result(ok, mode, **extra) -> dict:
        out = {"ok": bool(ok), "mode": mode, "adapter_id": None,
               "app_id": None, "announcement": "", "map": {},
               "probes": [], "vocabulary": [],
               "verified_sessions": 0, "graduated": False,
               "steps_tried": [],
               "timings": {**timings,
                           "total_ms": round(
                               (_time.monotonic() - t0) * 1000.0, 1)}}
        out.update(extra)
        return out

    if not isinstance(foreground, dict) or not foreground:
        return _result(False, "failed",
                       reason="no foreground identity to explore from")
    identification = identify(foreground)
    if identification.get("matched"):
        adapter_id = identification["matched"]
        record = get_adapter(adapter_id) or {}
        return _result(True, "known", adapter_id=adapter_id,
                       app_id=adapter_id,
                       announcement=(
                           "I already know %s — using its adapter%s."
                           % (adapter_id,
                              (" (mapped earlier, unproven — say 'do it "
                               "the usual way' to ignore that)")
                              if record.get("explored")
                              and not record.get("graduated") else "")),
                       verified_sessions=int(
                           record.get("verified_sessions") or 0),
                       graduated=bool(record.get("graduated")))
    proc = str(foreground.get("proc") or "").strip()
    window_class = str(foreground.get("window_class") or "").strip()
    title = str(foreground.get("title") or "").strip()
    app_id = _app_id_for_proc(proc) \
        or _app_id_for_proc(window_class)
    if not app_id:
        return _result(False, "failed",
                       reason=("cannot explore this window — no process "
                               "or window class to identify the app by"))
    app_version = foreground.get("app_version")
    task_text = str(task or "").strip()

    # 1. READ — tree + marks, bounded and cheap first.
    read_tree_fn = read_tree or _default_read_tree
    read_marks_fn = read_marks or _default_read_marks
    t_read = _time.monotonic()
    try:
        tree_text = str(read_tree_fn(foreground) or "")
    except Exception as exc:  # noqa: BLE001 — a broken reader is an empty tree
        tree_text = ""
    try:
        marks = [dict(m) for m in (read_marks_fn(foreground) or [])
                 if isinstance(m, dict)]
    except Exception:  # noqa: BLE001 — a broken reader is an empty table
        marks = []
    timings["read_ms"] = round((_time.monotonic() - t_read) * 1000.0, 1)
    mark_names = [str(m.get("name") or "") for m in marks
                  if str(m.get("name") or "").strip()]

    # 2. MAP — the controls the task touches (D2), never the whole
    # app. A candidate shares a token with the task; destructive
    # names are excluded before any probe is considered.
    task_tokens = set(_clean_phrase(task_text).split())
    candidates: list = []
    seen_names: set = set()
    for mark in marks:
        name = str(mark.get("name") or "").strip()
        cleaned = _clean_phrase(name)
        if not cleaned or cleaned in seen_names:
            continue
        name_tokens = set(cleaned.split())
        if task_tokens and not (name_tokens & task_tokens):
            continue
        if not task_tokens and mark.get("control_type") not in (
                "Button", "MenuItem"):
            continue
        never = _probe_never(name)
        if never is not None:
            continue
        seen_names.add(cleaned)
        candidates.append({
            "name": name, "control_type": str(
                mark.get("control_type") or ""),
            "provenance": "uia", "confidence": "high"})
        if len(candidates) >= max(1, int(max_probes or 5)):
            break
    truncated = len(mark_names) > len(candidates) and bool(task_tokens)

    # 3. PROBE — safe actions only, verified by effect (D3).
    probe_fn = probe
    probes: list = []
    steps_tried: list = []
    verified: list = []
    quirks: dict = {}
    t_probe = _time.monotonic()
    for candidate in candidates:
        name = candidate["name"]
        if probe_fn is not None:
            try:
                outcome = probe_fn(name)
            except Exception as exc:  # noqa: BLE001 — a broken probe is a failed probe
                outcome = {"clicked": False, "verified": False,
                           "detail": f"probe failed: {exc}"}
        else:
            outcome = _default_probe(
                name, read_marks=lambda: _default_read_marks(foreground),
                read_title=_default_read_title)
        outcome = outcome if isinstance(outcome, dict) else {}
        entry = {"name": name,
                 "control_type": candidate["control_type"],
                 "provenance": candidate["provenance"],
                 "confidence": candidate["confidence"],
                 "clicked": bool(outcome.get("clicked")),
                 "verified": bool(outcome.get("verified")),
                 "detail": str(outcome.get("detail") or "")}
        probes.append(entry)
        steps_tried.append({"tool": "probe", "target": name,
                            "verified": entry["verified"],
                            "detail": entry["detail"]})
        if entry["verified"]:
            verified.append(entry)
        else:
            slug = _clean_phrase(name).replace(" ", "_") or "control"
            quirks[slug] = {
                "description": ("probe of '%s' did not verify by "
                                "effect: %s" % (name, entry["detail"])),
                "working": False}
    timings["probe_ms"] = round((_time.monotonic() - t_probe) * 1000.0, 1)

    # 4. VISION FALLBACK (D4) — only where UIA exposes nothing.
    vision_note = ""
    if len(marks) < 3:
        t_vision = _time.monotonic()
        try:
            image_bytes = bytes((capture_fn or _default_capture)() or b"")
        except Exception:  # noqa: BLE001 — no frame: no vision fallback
            image_bytes = b""
        if image_bytes:
            describe_fn = describe_image_fn
            if describe_fn is None:
                try:
                    from ..vision_backend import (
                        describe_image as _describe)
                    describe_fn = _describe
                except Exception:  # noqa: BLE001 — no seam: no fallback
                    describe_fn = None
            if describe_fn is not None:
                try:
                    described = describe_fn(
                        image_bytes,
                        "Name the main regions and controls in this app "
                        "window, quoting each control's visible label.",
                        ocr_text="", control_names=mark_names)
                except Exception:  # noqa: BLE001 — a broken seam is silence
                    described = None
                if isinstance(described, dict) \
                        and described.get("ok"):
                    vision_note = str(described.get("text") or "")
                    for span in _vision_candidates(vision_note):
                        if _clean_phrase(span) in seen_names:
                            continue
                        if _probe_never(span) is not None:
                            continue
                        seen_names.add(_clean_phrase(span))
                        if probe_fn is not None:
                            try:
                                outcome = probe_fn(span)
                            except Exception as exc:  # noqa: BLE001
                                outcome = {"clicked": False,
                                           "verified": False,
                                           "detail": f"probe failed: {exc}"}
                        else:
                            outcome = _default_probe(
                                span,
                                read_marks=lambda: _default_read_marks(
                                    foreground),
                                read_title=_default_read_title)
                        outcome = outcome if isinstance(outcome, dict) \
                            else {}
                        entry = {"name": span, "control_type": "vision",
                                 "provenance": "vision",
                                 "confidence": "low",
                                 "clicked": bool(outcome.get("clicked")),
                                 "verified": bool(outcome.get("verified")),
                                 "detail": str(outcome.get("detail") or "")}
                        probes.append(entry)
                        steps_tried.append(
                            {"tool": "probe", "target": span,
                             "verified": entry["verified"],
                             "detail": entry["detail"]})
                        if entry["verified"]:
                            verified.append(entry)
                        else:
                            slug = _clean_phrase(span).replace(" ", "_") \
                                or "vision-control"
                            quirks[slug] = {
                                "description": (
                                    "vision-named probe of '%s' did not "
                                    "verify by effect: %s"
                                    % (span, entry["detail"])),
                                "working": False}
        timings["vision_ms"] = round(
            (_time.monotonic() - t_vision) * 1000.0, 1)

    app_map = {
        "controls_seen": len(mark_names),
        "control_names": mark_names[:20],
        "tree_lines": len([ln for ln in tree_text.splitlines()
                           if ln.strip()]),
        "tree_truncated": truncated,
        "vision_note": vision_note,
        "vision_fallback": bool(vision_note),
    }
    if not verified:
        return _result(False, "failed", app_id=app_id, map=app_map,
                       probes=probes, steps_tried=steps_tried,
                       reason=("no control verified by effect in %s — "
                               "nothing was mapped; the generic ladder "
                               "still works, it just remembers nothing"
                               % (proc or window_class or title or app_id)),
                       announcement=(
                           "I looked around %s but could not verify any "
                           "control by clicking it, so I mapped nothing — "
                           "I'll drive it generically instead."
                           % (proc or app_id)))

    # 5. REMEMBER — the map as an adapter record (D1/D5).
    vocabulary = {}
    safe_actions = []
    for entry in verified:
        phrase = _clean_phrase(entry["name"])
        vocabulary[phrase] = {
            "kind": "action", "name": entry["name"],
            "provenance": entry["provenance"]}
        safe_actions.append("action:" + entry["name"])
    identity_signatures = []
    signature = {}
    if proc:
        signature["proc"] = proc
    if window_class:
        signature["window_class"] = window_class
    if signature:
        identity_signatures.append(signature)
    registered = register_explored(
        app_id=app_id, identity_signatures=identity_signatures,
        vocabulary=vocabulary, safe_actions=safe_actions,
        confirm_actions=[], quirks=quirks,
        app_version=app_version)
    if not registered.get("ok"):
        refusal = registered.get("refusal") or {}
        return _result(False, "failed", app_id=app_id, map=app_map,
                       probes=probes, steps_tried=steps_tried,
                       vocabulary=sorted(vocabulary),
                       reason=("the map for %s could not be registered: "
                               "%s" % (app_id, refusal.get("reason") or
                                       "no reason given")))

    # 6. GRADUATE — this explore run is verified session 1 (its
    # probes verified by effect). The second session is counted by
    # the task-completion path through note_adapter_session.
    session = note_adapter_session(app_id, True)
    sessions = int((session or {}).get("verified_sessions") or 0)
    graduated = bool((session or {}).get("graduated"))
    names = ", ".join("'%s'" % entry["name"] for entry in verified)
    return _result(True, "explored", adapter_id=app_id, app_id=app_id,
                   map=app_map, probes=probes,
                   vocabulary=sorted(vocabulary),
                   verified_sessions=sessions, graduated=graduated,
                   steps_tried=steps_tried,
                   announcement=(
                       "I haven't used %s before — I looked around and "
                       "mapped %d control%s I verified by clicking: %s. "
                       "The map is unproven until I've used it in %d "
                       "verified session%s, and its terms are unread."
                       % (proc or app_id, len(verified),
                          "s" if len(verified) != 1 else "", names,
                          GRADUATION_SESSIONS,
                          "s" if GRADUATION_SESSIONS != 1 else "")))
