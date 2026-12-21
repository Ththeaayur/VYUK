"""One registry tool for click-anywhere (Batch 1, Plan 9 §1.5-§1.7,
§2, §4, §6): `click_anywhere`.

One tool, one policy. The click ladder (§1.6) is DOM box > UIA
name > mark > OCR text > raw coordinates (confirm-first) > refuse.
Routes (§1.7): extension primary, CDP attach/launch fallback,
sight+click fallback; desktop apps use the desktop route (§1.5) as
their PRIMARY, not a fallback. A route death NEVER silently falls
through mid-goal — it pauses the goal (M-29) with the route-death
reason and what he must do.

The picker's declared action class is a NAMED field (`action_class`
in the args), never inferred at the gate. Classification is by
element role/action, not by rung.

Safety (§4): D-17 messaging guard (domain + composer-context test),
D-18 always-ask (consequential clicks), scope guard (allowed sites
+ denied roles, per-frame denylist, login-wall recogniser, captcha),
password rule (M-38), game deny-list (M-37), taint tiers (D-20 —
the tiering lives in core/funnel/tools_gate_tier.py).

Playbook opt-out (M-24): the registry record carries
``playbook_opt_out: True``; run_goal's playbook-match step checks
it before any replayed step runs, and the lesson filter
(:func:`lesson_step_excluded`, :func:`strip_lesson_args`) excludes
coordinate shapes, selector strings, and this tool's args entirely.

Scoping (M-25): :func:`click_anywhere_goal_flags` reports the
strict-completion / pause-on-denial flags a goal must run with
when its plan includes click_anywhere steps; run_goal latches
them from the plan and from the first picked click_anywhere step.

Own code throughout, nothing adopted. The browser conversion /
host / channel / extension / CDP bypass / denylist live in
``core/browser/`` (another worker owns them) and are only IMPORTED
from here, never reimplemented: the CDP leg calls the other
worker's ``_cdp_handshake_toggle`` in
``core/desktop/browser_cdp.py`` (takes the debug port); the
DevTools delta check delegates to the conversion module's
``check_devtools_delta`` (``core/browser/viewport_convert``) for
delta-pair inputs and compares other measured-chrome terms
generically; the per-frame denylist check is the other worker's
``origin_denied`` (``core/browser/denylist.py``).

Licence: own code — nothing adopted (Parent-ruled (licence, 2026-11-14)).
"""

from __future__ import annotations

import math
import os
import re
import sys
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# Vocabulary
# ---------------------------------------------------------------------------

ACTIONS = ("observe", "click", "type", "press", "navigate", "read")
BY_VALUES = ("dom", "uia_name", "mark", "ocr", "point", "selector", "ref")
ACTION_CLASSES = ("navigation", "read-only", "consequential")
BROWSERS = ("chrome", "edge", "brave")
ROUTES = ("extension", "cdp", "sight", "desktop")

# The click ladder (§1.6), highest rung first. Classification is by
# element role/action, not by rung.
LADDER_RUNGS = ("dom_box", "uia_name", "mark", "ocr", "raw")

# Raw coordinates announce themselves out loud before asking (§1.6).
RAW_COORDINATE_ANNOUNCE = "raw coordinate"

# Route-death pause (M-29): the fallback initiator is the user.
ROUTE_DEATH_WHAT_TO_DO = (
    "re-enable the extension, restart the browser, or re-open the "
    "window, then say 'resume' — the goal waits paused, it never "
    "silently starts a new sight-based goal.")

# Tools that never replay from a playbook lesson (M-24). The
# registry record is the authority; this set is the fail-safe when
# the registry itself cannot be read.
_PLAYBOOK_OPT_OUT_TOOLS = frozenset({"click_anywhere"})

# The rename-symbol refusal, verbatim (Plan 9 §6.2, M-48).
RENAME_SYMBOL_REFUSAL = (
    "I can rename the text in this file, but a symbol rename touches "
    "every file that uses it and I can't verify that — ask me to "
    "rename the text in one file, or wait for rename-symbol support")

# Workspace-swap warning (N-22): carried in the plan-approval
# dialog's covered-steps list for `code -r` steps, before the
# first `code` call.
CODE_WORKSPACE_SWAP_WARNING = (
    "this will replace the current workspace in that window")

_TOOL_DESCRIPTION = (
    "Click, type, press, navigate, read, or observe anywhere — in a "
    "browser (extension, then CDP, then sight+click) or in a desktop "
    "app (UIA + sight+click as the primary route). The picker declares "
    "the action class (navigation, read-only, or consequential) as a "
    "named field; consequential clicks (submit, pay, send, delete, "
    "download, logout, and any state change such as Like, Follow, "
    "Save, or Star) always ask first. Clicks need the element's role "
    "and accessible name or text. A named route that dies pauses the "
    "goal — the tool never silently falls through to another route "
    "mid-goal; when no route is named, the first live route in the "
    "browser order above is used. "
    "Messaging sends are refused (D-17); passwords are never typed.")

_PARAMETERS = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": list(ACTIONS),
            "description": ("observe: render the foreground window + "
                            "focus and return the observation. click / "
                            "type / press: act on the target through "
                            "the click ladder. navigate: go to the "
                            "target URL. read: read the target's text."),
        },
        "target": {
            "type": "string",
            "description": ("What to act on: an element name, a mark "
                            "number, OCR text, a URL for navigate, or "
                            "a point as 'x,y' for the raw-coordinates "
                            "rung."),
        },
        "by": {
            "type": "string",
            "enum": list(BY_VALUES),
            "description": ("How the target is located: dom (DOM box), "
                            "uia_name (UIA control name), mark (grounding "
                            "mark number), ocr (OCR text), point (raw "
                            "screen coordinates, confirm-first), selector "
                            "(CSS/DOM selector)."),
        },
        "action_class": {
            "type": "string",
            "enum": list(ACTION_CLASSES),
            "description": ("The picker's declared action class — a "
                            "named field, never inferred at the gate: "
                            "navigation, read-only, or consequential. "
                            "Absent or unknown tiers Tier 2 (fail-safe)."),
        },
        "role": {
            "type": "string",
            "description": ("The element's role (button, link, textbox, "
                            "...). Required for click actions, carried "
                            "for the record and for future checks."),
        },
        "name": {
            "type": "string",
            "description": ("The element's accessible name or text. "
                            "REQUIRED for click actions — the gate-side "
                            "backstop refuses coverage on a D-18 word "
                            "match in it regardless of the declared class."),
        },
        "text": {
            "type": "string",
            "description": ("Text to type (type action), or the key to "
                            "press (press action), or extra element text "
                            "for the backstop check."),
        },
        "browser": {
            "type": "string",
            "enum": list(BROWSERS),
            "description": "Which browser the browser routes act on.",
        },
        "route": {
            "type": "string",
            "enum": list(ROUTES),
            "description": ("Which route to use: extension (primary), "
                            "cdp (fallback), sight (fallback), desktop "
                            "(primary for desktop apps). Omit it to use "
                            "the first live route in that order — the "
                            "extension route is dead until the browser "
                            "add-on lands, so a named extension route "
                            "pauses while an omitted one falls back to "
                            "CDP, then sight."),
        },
        "confirm": {
            "type": "boolean",
            "description": ("Confirm a raw-coordinate click (by='point' "
                            "on a sight/desktop live route): the first "
                            "call returns the 'raw coordinate' ask; "
                            "re-issue the same call with confirm=true "
                            "and the visible click runs. Only the raw "
                            "rung reads it — every other rung ignores "
                            "it. Voice-control batch (2026-11-16, C4): "
                            "before this, the ask had no resolver on "
                            "Live — the identical re-issue asked again "
                            "forever."),
        },
    },
    "required": ["action"],
}

# Exactly ten properties (the parent pins this count).
PROPERTY_COUNT = len(_PARAMETERS["properties"])


def _finite_coord(value):
    if isinstance(value, bool) or \
            not isinstance(value, (int, float)):
        return None
    out = float(value)
    return out if math.isfinite(out) else None


def _coord_pair(x, y):
    fx = _finite_coord(x)
    fy = _finite_coord(y)
    if fx is None or fy is None:
        return None
    return round(fx), round(fy)


def _flag_true(value):
    if value is True:
        return True
    if isinstance(value, str):
        return value.strip().lower() in ("true", "yes", "1")
    return isinstance(value, int) and not isinstance(value, bool) \
        and value == 1


def _flag_false(value):
    if value is False:
        return True
    if isinstance(value, str):
        return value.strip().lower() in ("false", "no", "0")
    return isinstance(value, int) and not isinstance(value, bool) \
        and value == 0


def _ocr_word_box(word):
    if not isinstance(word, dict):
        return None
    box = word.get("box")
    if not isinstance(box, dict):
        box = word
    values = [_finite_coord(box.get(k)) for k in
              ("left", "top", "right", "bottom")]
    if any(v is None for v in values):
        return None
    left, top, right, bottom = values
    if right <= left or bottom <= top:
        return None
    return left, top, right, bottom


def _ocr_conf_ok(word):
    if not isinstance(word, dict):
        return False
    if word.get("conf") is None:
        return True
    conf = _finite_coord(word.get("conf"))
    return conf is not None and 30.0 <= conf <= 100.0


def _ok(data: dict) -> dict:
    out = {"ok": True}
    out.update(data)
    return out


def _fail(reason: str, **extra) -> dict:
    out = {"ok": False, "reason": reason}
    out.update(extra)
    return out


def _paused(reason: str, **extra) -> dict:
    """A goal pause (M-23/M-29), never a silent fail: the reason
    names what died and what he must do, and the goal waits."""
    out = {"ok": False, "status": "paused", "reason": reason,
           "what_to_do": ROUTE_DEATH_WHAT_TO_DO}
    out.update(extra)
    return out


# ---------------------------------------------------------------------------
# Registry record + playbook opt-out (M-24)
# ---------------------------------------------------------------------------

def get_tool_record(tool_name: str):
    """The live registry record for a tool, or None when the
    registry cannot be read. Reads the singleton's stored dict —
    the same record run_goal's playbook-match step reads."""
    try:
        from .funnel.tools_registry import tools as _tools
        record = _tools._tools.get(str(tool_name or ""))
        return dict(record) if isinstance(record, dict) else None
    except Exception:  # noqa: BLE001 — unreadable: no record
        return None


def is_playbook_opted_out(tool_name: str) -> bool:
    """True when the tool's registry record carries
    playbook_opt_out — or when the registry cannot be read and
    the tool is in the module's fail-safe opt-out set. A
    click_anywhere step is never replayed from a lesson."""
    record = get_tool_record(tool_name)
    if record is not None:
        return bool(record.get("playbook_opt_out"))
    return str(tool_name or "") in _PLAYBOOK_OPT_OUT_TOOLS


# Coordinate shapes, selector strings, and this tool's args are
# never lessoned (M-24): a replayed click from a stale lesson is
# the failure the opt-out exists to prevent. The strip is SCOPED,
# not global (neighbour r3, 2026-11-14): the first version stripped
# x/y from every step's args and broke the lesson contract — a
# completed goal's lesson must record what actually ran
# (test_task_learning pins a fake_tool step's {"x": 1} surviving).
# So a coordinate/selector arg is stripped only when it can carry
# a stale click: (a) the tool is a pointer tool whose declared
# coordinate args move the pointer or click, or (b) the tool is
# registered and does NOT declare that key — a foreign (leaked)
# coordinate, never legitimate input. A declared coordinate arg
# of a pure-read tool (screenshot_region x/y) is legitimate input
# and is kept, and an unregistered tool's args (test fakes) are
# kept verbatim — there is no schema to judge them against.
_POINTER_TOOLS = frozenset({
    "mouse_control", "cursor_control", "click_by_mark"})
_COORDINATE_ARG_KEYS = frozenset({
    "x", "y", "point", "coords", "coordinates", "mark", "mark_id",
    "mark_number", "screen_x", "screen_y", "client_x", "client_y"})
_SELECTOR_ARG_KEYS = frozenset({
    "selector", "css", "css_selector", "xpath", "dom_selector"})


def strip_lesson_args(args, tool=None) -> dict:
    """A copy of a step's args with the lesson-unsafe coordinate /
    selector args removed (see the M-24 note above the key sets).
    Pure; the caller's dict is never mutated. ``tool`` is the
    step's tool name; without it, or for an unregistered tool,
    the args are kept verbatim — there is no schema to judge
    them against."""
    if not isinstance(args, dict):
        return {}
    tool = str(tool or "").strip()
    if tool in _POINTER_TOOLS:
        # Pointer tools act on the screen: their coordinate args
        # are never lessoned, declared or not. This branch needs
        # no registry read, so it holds even when the registry
        # cannot be read.
        return {k: v for k, v in args.items()
                if k not in _COORDINATE_ARG_KEYS
                and k not in _SELECTOR_ARG_KEYS}
    record = get_tool_record(tool) if tool else None
    if record is None:
        # Unregistered tool (test fakes, future tools): no schema
        # to judge against — the lesson records what ran, verbatim.
        return dict(args)
    declared = set(((record.get("parameters") or {}).get("properties")
                    or {}))
    out = {}
    for key, value in args.items():
        if ((key in _COORDINATE_ARG_KEYS or key in _SELECTOR_ARG_KEYS)
                and key not in declared):
            continue
        out[key] = value
    return out


def lesson_step_excluded(step) -> bool:
    """True when a playbook step must never be lessoned or
    replayed: it is a click_anywhere step (its args are excluded
    ENTIRELY). Any other step is kept with its coordinate /
    selector args stripped by :func:`strip_lesson_args` — a
    browser_read that happens to carry an x arg is not a click
    and is not dropped whole."""
    if not isinstance(step, dict):
        return True
    tool = str(step.get("tool", "") or "").strip()
    if tool == "click_anywhere" or is_playbook_opted_out(tool):
        return True
    return False


def filter_lesson_steps(steps):
    """The lesson-safe subset of tried steps: click_anywhere steps
    dropped entirely, lesson-unsafe coordinate/selector args
    stripped from the rest by :func:`strip_lesson_args` (pointer
    tools always; foreign args on registered tools; verbatim for
    unregistered tools). Returns a new list; the caller's steps
    are untouched."""
    out = []
    for step in steps or []:
        if not isinstance(step, dict):
            continue
        if lesson_step_excluded(step):
            continue
        kept = dict(step)
        kept["args"] = strip_lesson_args(step.get("args") or {},
                                         tool=step.get("tool"))
        out.append(kept)
    return out


def click_anywhere_goal_flags(plan_steps):
    """(strict_completion, pause_on_denial) for a goal whose plan
    is ``plan_steps`` (M-25): True/True when any declared step is
    a click_anywhere step, else False/False. run_goal latches the
    same flags from the first picked click_anywhere step, so a
    plan-less goal that picks one is scoped the same way."""
    for step in plan_steps or []:
        tool = ""
        if isinstance(step, dict):
            tool = str(step.get("tool", "") or "")
        else:
            tool = str(getattr(step, "tool", "") or "")
        if tool.strip() == "click_anywhere":
            return True, True
    return False, False


# ---------------------------------------------------------------------------
# Classification + guards (§4)
# ---------------------------------------------------------------------------

def classify_action_class(name="", text="", role="", declared=""):
    """The action class for a click target, from the element's
    role/action (never from the ladder rung). A D-18 word or a
    state-change word (Like/Follow/Save/Star) in the name/text
    makes it consequential whatever the picker declared; the
    declared class is trusted only when it does not contradict
    the words. Uncertain -> consequential (ask, never assume
    free)."""
    try:
        from . import browser_scope as _scope
    except Exception:  # noqa: BLE001
        try:
            from core import browser_scope as _scope
        except Exception:  # noqa: BLE001 — unreadable: consequential
            return "consequential"
    hay = " ".join(str(v or "") for v in (name, text))
    if _scope.matches_backstop_words(hay):
        return "consequential"
    declared = str(declared or "").strip().lower()
    if declared in ("navigation", "read-only"):
        return declared
    return "consequential"


def guard_click(*, name="", text="", role="", action_class="",
                host="", path="", dom_root=None):
    """The pre-click guard (§4). Returns (allowed, outcome):
    allowed False carries the refusal dict (rule named).

    Checks, in order: D-17 messaging domain; D-17 composer
    context (when a DOM root is supplied); D-18 mislabel — a
    consequential name/text declared navigation/read-only is
    the picker's failure and refuses (M-23 pause, not fail).
    A missing host/path/dom_root skips only the checks that need
    it; the mislabel check always runs."""
    try:
        from . import browser_scope as _scope
    except Exception:  # noqa: BLE001
        try:
            from core import browser_scope as _scope
        except Exception:  # noqa: BLE001 — unreadable: refuse
            return False, _fail(
                "cannot load the scope guard — refusing the click "
                "rather than clicking unguarded (D-17/D-18)",
                rule="scope-guard-unreadable")
    if isinstance(host, str) and host \
            and _scope.is_messaging_domain(host, path or ""):
        return False, _fail(
            "refused: %s is a messaging app (D-17) — VYUK never "
            "clicks Send on a messaging app; use social_send, "
            "which prepares the message and lets you send it"
            % _clean_echo(host, 120),
            rule="D-17-messaging-domain")
    if dom_root is not None:
        verdict = _scope.composer_context_test(dom_root)
        if isinstance(verdict, dict) \
                and verdict.get("messaging_send") is True:
            return False, _fail(
                "refused: %s (D-17)"
                % _clean_echo(verdict.get("reason", "")),
                rule="D-17-composer-context")
    declared = str(action_class or "").strip().lower()
    if declared in ("navigation", "read-only"):
        hay = " ".join(str(v or "") for v in (name, text))
        if _scope.matches_backstop_words(hay):
            return False, _paused(
                "a consequential control (%s) was declared %s — "
                "the picker mislabeled it, so the step pauses and "
                "asks instead of clicking under a wrong label "
                "(D-18 backstop)" % (_clean_echo(hay, 120),
                                      declared),
                rule="D-18-backstop")
    return True, {}


def check_session_marker(marker, *, observation_text="", login_wall=False):
    """The session-alive marker check (M-59, R-15). Returns
    (alive, outcome): alive False carries the pause dict.

    When the M-65 gate recorded a marker, a missing marker pauses
    with "session dead — sign in again". When NO marker was
    recorded, the marker check is SKIPPED and the login-wall
    recogniser is a NEGATIVE check only (wall present -> pause
    "session dead — sign in again"; no wall -> proceed)."""
    if marker is None or str(marker or "").strip() == "":
        if login_wall:
            return False, _paused(
                "session dead — sign in again (a login wall is "
                "present and no session marker was recorded)",
                rule="R-15-login-wall")
        return True, {}
    if str(marker) not in str(observation_text or ""):
        return False, _paused(
            "session dead — sign in again (the session marker %r "
            "is missing from this observation)" % str(marker),
            rule="M-59-marker-missing")
    return True, {}


def devtools_delta_check(baseline, current):
    """The DevTools delta check: the baseline recorded at session
    start against the current measurement; a mid-goal change
    refuses.

    When both sides are DevTools delta pairs (a {"height", "width"}
    dict or a (h, w) pair), the conversion module's helper is the
    authority — ``check_devtools_delta`` in
    ``core/browser/viewport_convert`` (the other worker's module,
    now present). Any other measured-chrome dict is compared
    generically here (key-by-key); a change in any term refuses.
    Returns (unchanged, detail)."""
    baseline = baseline or {}
    current = current or {}
    if _is_delta_pair(baseline) and _is_delta_pair(current):
        try:
            from core.browser.viewport_convert import (
                check_devtools_delta as _check)
            result = _check(baseline, current)
            if isinstance(result, dict) and not result.get("ok"):
                return False, {"changed": ["devtools-delta"],
                               "reason": str(result.get("reason")
                                             or result)}
            return True, {"changed": []}
        except Exception:  # noqa: BLE001 — helper unreadable: local check
            pass
    changed = sorted(k for k in set(baseline) | set(current)
                     if baseline.get(k) != current.get(k))
    if not changed:
        return True, {"changed": []}
    return False, {"changed": changed,
                   "reason": ("DevTools chrome changed mid-goal "
                              "(%s) — refusing rather than converting "
                              "against stale chrome" % ", ".join(changed))}


def _is_delta_pair(value):
    """True when the value is a DevTools delta pair: a dict with
    "height" + "width", or a 2-item (h, w) tuple/list."""
    if isinstance(value, dict):
        return "height" in value and "width" in value
    if isinstance(value, (list, tuple)):
        return len(value) == 2
    return False


def frame_origin_denied(origin):
    """Per-frame denylist (N-17): True when the frame's origin is
    denylisted — the other worker's ``origin_denied`` in
    ``core/browser/denylist.py``. A denied-origin frame's content
    is refused by name, never silently skipped. When the denylist
    module is unreadable, the origin is treated as DENIED (Tier 5
    C-L2: fail closed — the old ``return False`` let a denied
    origin pass whenever the import failed)."""
    try:
        from core.browser.denylist import origin_denied as _denied
        return bool(_denied(origin))
    except Exception:  # noqa: BLE001 — unreadable: denied, fail closed
        return True


# ---------------------------------------------------------------------------
# Click ladder (§1.6)
# ---------------------------------------------------------------------------

# Ladder rung order: DOM box > UIA name > mark > OCR text > raw
# coordinates (confirm-first) > refuse.
_LADDER_ORDER = {"dom_box": 0, "uia_name": 1, "mark": 2, "ocr": 3,
                 "raw": 4}


def _clean_announce_label(value) -> str:
    text = value if isinstance(value, str) else ""
    text = "".join(ch for ch in text if ch.isprintable())
    text = " ".join(text.split())[:80]
    return text or "it"


def _clean_echo(value, cap=200) -> str:
    text = value if isinstance(value, str) else str(value or "")
    text = "".join(ch for ch in text if ch.isprintable())
    text = " ".join(text.split())
    return text[:cap]

def _ladder_tie_question(tied):
    """The clarification question for a tied top rung: plain
    words, speakable, no coordinates read aloud. ``tied`` are
    the tied candidates in ladder order. Identical labels get
    ordinals ("the first one or the second one"); different
    labels are named."""
    _ORDINALS = ("first", "second", "third", "fourth", "fifth",
                 "sixth", "seventh", "eighth")
    labels = [_clean_announce_label(
        c.get("label") or c.get("name")) for c in tied]
    count = len(tied)
    if len(set(labels)) == 1:
        ordinals = [_ORDINALS[i] if i < len(_ORDINALS)
                    else ("number %d" % (i + 1))
                    for i in range(count)]
        if count == 2:
            choices = "the %s one or the %s one" % (
                ordinals[0], ordinals[1])
        else:
            choices = ", ".join("the %s one" % o
                                for o in ordinals[:-1])
            choices += ", or the %s one" % ordinals[-1]
        return ("I found %d things called %r — %s, or tell me "
                "more about which one you mean"
                % (count, labels[0], choices))
    named = "; ".join("'%s'" % lab for lab in labels)
    return ("I found %d matches — %s — which one did you mean?"
            % (count, named))


def _ladder_tie(usable):
    """A tie at the top of the ladder: two or more candidates on
    the SAME rung, equally confident (within _TIE_CONF_EPSILON),
    at DIFFERENT points. Returns the "ask" dict, or None when
    there is a clear winner. Different rungs never tie (rung
    order dominates confidence); the same point found by two
    rungs is one click, not a tie; a confidence gap wider than
    the epsilon is a win, not a tie. Guessing between tied
    candidates would click the wrong thing, so the ladder asks
    instead — the same ask status the raw rung already uses."""
    confident = [(cand, conf, rung)
                 for _key, cand, conf, rung in usable
                 if rung != "raw" and conf >= 0.5]
    if len(confident) < 2:
        return None
    top_cand, top_conf, top_rung = confident[0]
    top_point = (top_cand.get("x"), top_cand.get("y"))
    tied = [top_cand]
    for cand, conf, rung in confident[1:]:
        if rung != top_rung:
            continue  # a lower rung cannot tie the top rung
        if abs(conf - top_conf) > _TIE_CONF_EPSILON:
            continue  # a clear confidence gap is a win, not a tie
        if (cand.get("x"), cand.get("y")) == top_point:
            continue  # same point twice is one click, not a tie
        near = False
        for other in tied:
            try:
                if abs(float(cand.get("x")) - float(other.get("x"))) <= 4 \
                        and abs(float(cand.get("y"))
                                - float(other.get("y"))) <= 4:
                    near = True
                    break
            except (TypeError, ValueError, OverflowError):
                pass
        if near:
            continue
        tied.append(cand)
    if len(tied) < 2:
        return None
    return {"status": "ask", "rung": top_rung, "candidate": top_cand,
            "candidates": tied,
            "announce": _ladder_tie_question(tied)}


def click_ladder_pick(candidates):
    """Pick the highest-rung confident candidate (§1.6).

    ``candidates`` are dicts with "rung" (dom_box / uia_name /
    mark / ocr / raw), "x", "y", "confidence" (0..1), "label".
    Returns {"status": "pick", "candidate": ...} for a confident
    pick; {"status": "ask", "announce": "raw coordinate ...",
    "candidate": ...} for the raw-coordinates rung — the rung
    announces "raw coordinate" out loud BEFORE it asks; and
    {"status": "refuse", "reason": ...} when no rung yields a
    confident coordinate (M-23 pause, not fail).

    A candidate is confident at >= 0.5, except the raw rung,
    which is never confident on its own — it always asks first.
    A TIE at the top rung (same rung, equally confident,
    different points) asks with a clarification question and the
    candidate listing instead of silently picking the first —
    the ladder never guesses between equals.
    """
    usable = []
    for cand in candidates or []:
        if not isinstance(cand, dict):
            continue
        rung = str(cand.get("rung") or "")
        if rung not in _LADDER_ORDER:
            continue
        if _finite_coord(cand.get("x")) is None or \
                _finite_coord(cand.get("y")) is None:
            continue
        conf = _finite_coord(cand.get("confidence", 0))
        if conf is None or conf < 0.0 or conf > 1.0:
            continue
        usable.append(((_LADDER_ORDER[rung], -conf), cand, conf, rung))
    usable.sort(key=lambda item: item[0])
    tied = _ladder_tie(usable)
    if tied is not None:
        return tied
    for _key, cand, conf, rung in usable:
        if rung == "raw":
            continue  # raw never picks outright — it asks first
        if conf >= 0.5:
            return {"status": "pick", "rung": rung, "candidate": cand}
    for _key, cand, conf, rung in usable:
        if rung == "raw":
            return {"status": "ask", "rung": "raw", "candidate": cand,
                    "announce": (RAW_COORDINATE_ANNOUNCE + ": the "
                                 "only coordinate is a raw screen "
                                 "point at (%s, %s) — confirm before "
                                 "I click it"
                                 % (cand.get("x"), cand.get("y")))}
    return {"status": "refuse",
            "reason": ("no rung yields a confident coordinate — "
                       "the ladder is exhausted (DOM box, UIA name, "
                       "mark, OCR text, raw coordinates), so the "
                       "step pauses (M-23) instead of clicking on "
                       "a guess"),
            "rule": "M-23-ladder-failure"}


def re_ground_mark(mark, observation):
    """Re-ground a mark against the FRESH observation before the
    click (L-40 — marks never carried across observations).

    ``mark`` is {"number": n, "stamp": s, "x": x, "y": y};
    ``observation`` carries "stamp" and "foreground". Returns
    {"status": "ok", "point": (x, y)} or {"status": "re-observe",
    "reason": ...} — a stale mark re-observes, never clicks."""
    if not isinstance(mark, dict):
        mark = {}
    if not isinstance(observation, dict):
        observation = {}
    stamp = observation.get("stamp")
    mark_stamp = mark.get("stamp")
    if mark_stamp is None or stamp is None:
        return {"status": "re-observe",
                "reason": ("mark %s carries no observation stamp "
                           "to check against the fresh observation "
                           "— re-observe, never click an "
                           "unverifiable mark"
                           % _clean_announce_label(
                               str((mark or {}).get("number")
                                   or "")))}
    if str(mark_stamp) != str(stamp):
        return {"status": "re-observe",
                "reason": ("mark %s is stale — it was minted under "
                           "observation %s, the fresh observation is "
                           "%s; re-observe, never click a stale mark"
                           % (_clean_announce_label(
                               str(mark.get("number") or "")),
                              _clean_announce_label(str(mark_stamp)),
                              _clean_announce_label(str(stamp))))}
    stale = None
    try:
        from .desktop import uia_marks as _marks
        stale = _marks._marks_stale_reason(mark.get("number"))
    except Exception:  # noqa: BLE001 — no engine seam: stamp is the check
        stale = None
    if stale:
        return {"status": "re-observe", "reason": stale}
    point = (mark.get("x"), mark.get("y"))
    fx = _finite_coord(point[0])
    fy = _finite_coord(point[1])
    if fx is None or fy is None or abs(fx) > 100000 \
            or abs(fy) > 100000:
        return {"status": "re-observe",
                "reason": "mark %s carries no usable point - "
                          "re-observe"
                          % _clean_announce_label(
                              str(mark.get("number") or ""))}
    return {"status": "ok", "point": (round(fx), round(fy))}


# ---------------------------------------------------------------------------
# Browser observe + browser picker (internal helpers, NOT registry tools)
# ---------------------------------------------------------------------------

# Snapshot exclusion (M-8): values are never carried into the
# observation — beyond inputs, also textarea / contenteditable /
# select values.
_SNAPSHOT_EXCLUDED_TAGS = ("input", "textarea", "select")
_SNAPSHOT_EXCLUDED_ATTRS = ("contenteditable",)

# The observe renders the foreground window + focus (not the whole
# desktop) with this size cap on the rendered text.
OBSERVE_TEXT_CAP = 8000

# The conversion terms from the last browser observation that
# carried them (Tier 5 C-H5): the physical<->viewport seam
# converts with these when present, and refuses to guess when
# they were never measured. Set by browser_observe, read by
# the extension/CDP point rungs. Tests reset it via
# set_last_conversion_terms().
_LAST_CONVERSION = None


def set_last_conversion_terms(conversion):
    """Test seam: replace the last-measured conversion terms
    (None clears them)."""
    global _LAST_CONVERSION
    _LAST_CONVERSION = dict(conversion) if conversion else None


def get_last_conversion_terms():
    """The last-measured conversion terms, or None."""
    return dict(_LAST_CONVERSION) if _LAST_CONVERSION else None


def _screen_snapshot_values(snapshot, _depth=0):
    """Strip excluded values from a DOM snapshot (M-8): any node
    whose tag is input/textarea/select, or which is
    contenteditable, loses its value/text. Accepts the nested
    dict tree AND the flat elements list observe.js produces
    (Tier 5 C-H2: one agreed shape — the flat list). Returns a
    new snapshot of the same shape.

    Tier 5 C-H1: only an explicit ``"true"`` (or
    ``"plaintext-only"``) counts as editable. A MISSING
    ``contenteditable`` attribute used to yield ``""``, and
    ``""`` was in the editable tuple — so nearly every node
    counted as editable and had its text blanked before
    ``pick_browser`` ever saw it."""
    if _depth > 100:
        return [] if isinstance(snapshot, list) else {}
    if isinstance(snapshot, list):
        return [_screen_snapshot_values(item, _depth + 1)
                for item in snapshot[:20000]]
    if not isinstance(snapshot, dict):
        return snapshot
    tag = str(snapshot.get("tag") or "").strip().lower()
    attrs = snapshot.get("attrs") or {}
    attrs = attrs if isinstance(attrs, dict) else {}
    editable = str(attrs.get("contenteditable") or "").strip().lower() \
        in ("true", "plaintext-only")
    # Flat-list elements (observe.js) carry no "attrs"/"tag":
    # their exclusion is the tag + value_excluded fields.
    flat_excluded = (tag in _SNAPSHOT_EXCLUDED_TAGS or editable
                     or snapshot.get("value_excluded") is True)
    if tag in _SNAPSHOT_EXCLUDED_TAGS or editable or flat_excluded:
        out = dict(snapshot)
        out.pop("value", None)
        if "text" in out:
            out["text"] = ""
        if "children" in snapshot:
            out["children"] = [
                _screen_snapshot_values(c, _depth + 1) for c in
                (snapshot.get("children")
                       if isinstance(snapshot.get("children"),
                                     (list, tuple)) else [])[:20000]]
        return out
    out = dict(snapshot)
    if "children" in snapshot:
        out["children"] = [_screen_snapshot_values(c, _depth + 1) for c in
                           (snapshot.get("children")
                       if isinstance(snapshot.get("children"),
                                     (list, tuple)) else [])[:20000]]
    return out


def _wrap_observation_text(source, text):
    """Wrap untrusted observation text at the producer
    (wrap_untrusted, core/injection_envelope.py:32). Falls back
    to a plain [untrusted] marker when the envelope is
    unreadable — the text is never left unwrapped."""
    try:
        from .injection_envelope import wrap_untrusted as _wrap
        return _wrap(source, text)
    except Exception:  # noqa: BLE001 — envelope unreadable: mark it
        try:
            from core.injection_envelope import wrap_untrusted as _wrap
            return _wrap(source, text)
        except Exception:  # noqa: BLE001 — last resort: plain marker
            return "[untrusted %s]\n%s" % (source, text)


def browser_observe(*, foreground=None, focus=None, dom_snapshot=None,
                    routes=("extension", "cdp", "sight"),
                    profile="main", session_marker=None,
                    login_wall=False, conversion=None,
                    devtools_baseline=None, hwnd=None, pass_id=None,
                    frame_origins=None):
    """The browser observe (§2.1). Renders the foreground window +
    focus (not the whole desktop) with a size cap, and names the
    route list (extension/CDP/sight+click) AND the profile (main
    vs debug) alongside it (M-20). Re-measures the conversion
    terms per observation; the hwnd is re-resolved per observation
    (Q-5); the DOM box + window rect of one conversion carry the
    same observation pass id (R-10).

    ``dom_snapshot`` is the screened DOM dict (values already
    excluded per M-8, or excluded here). ``conversion`` is the
    freshly measured conversion terms for this observation.
    ``frame_origins`` are the origins of the page's frames — a
    denied-origin frame's content is refused by name (N-17),
    never silently skipped. Returns an observation dict with
    "status" ok/paused: the session-alive marker is checked on
    EVERY observation (M-59, R-15) and a missing marker pauses
    with "session dead — sign in again"."""
    stamp = pass_id or ("obs-%d" % int(time.time() * 1000))
    if conversion:
        # Tier 5 C-H5: remember the measured terms for the
        # physical<->viewport seam (the point rungs convert
        # with them; without them a point cannot be converted).
        global _LAST_CONVERSION
        _LAST_CONVERSION = dict(conversion)
    observation = {
        "kind": "browser",
        "pass_id": stamp,
        "foreground": foreground,
        "focus": focus,
        "routes": list(routes),
        "profile": profile,
        "hwnd": hwnd,
        "conversion": dict(conversion or {}),
        "dom": _screen_snapshot_values(dom_snapshot)
        if dom_snapshot is not None else None,
    }
    denied = [o for o in (frame_origins or [])
              if frame_origin_denied(o)]
    if denied:
        observation["status"] = "paused"
        observation["reason"] = (
            "denied-origin frame refused (N-17): %s — the frame's "
            "content must not reach the observation"
            % ", ".join(str(o) for o in denied))
        observation["rule"] = "N-17-denied-frame"
        return observation
    if devtools_baseline is not None:
        unchanged, detail = devtools_delta_check(
            devtools_baseline, conversion or {})
        if not unchanged:
            observation["status"] = "paused"
            observation["reason"] = detail.get("reason", "")
            observation["rule"] = "devtools-delta"
            return observation
    text = str(observation.get("dom") or "")[:OBSERVE_TEXT_CAP]
    observation["text"] = _wrap_observation_text("browser-observe", text)
    alive, outcome = check_session_marker(
        session_marker, observation_text=text, login_wall=login_wall)
    if not alive:
        observation["status"] = "paused"
        observation["reason"] = outcome.get("reason", "")
        observation["rule"] = outcome.get("rule", "")
        return observation
    observation["status"] = "ok"
    return observation


def pick_browser(observation, target, *, by="dom", vision_fn=None):
    """The browser picker (§2.2): picks from the observation — the
    ranked candidates, with the click ladder's rung named per
    candidate. The local picker renders only fg/focus + a marks
    table. Returns {"status": "pick"/"ask"/"refuse", ...} — the
    "pick" carries the ladder rung, the candidate, and the
    declared action class. A tie at the top rung asks instead of
    guessing (the ladder's tie rule). When the ladder refuses
    (nothing on-device matches), vision grounding runs as the
    last rung — screenshot -> Gemini -> coordinates, only when
    signed in; signed out it never runs and the refusal says
    so (``vision_note``)."""
    if not isinstance(observation, dict) or not observation:
        return {"status": "refuse",
                "reason": "no observation to pick from — re-observe"}
    target_text = str(target or "").strip()
    if not target_text:
        return {"status": "refuse",
                "reason": "no target named — the picker cannot pick "
                          "without one"}
    candidates = []
    dom = observation.get("dom")
    if isinstance(dom, list):
        # Tier 5 C-H2: the flat elements list observe.js
        # produces — one agreed shape. Each element carries
        # name/ref/selector/box; the click point is the box
        # CENTRE (centre_x/centre_y, falling back to x + w/2),
        # never the top-left corner, and the candidate carries
        # its frame ("viewport") plus ref/selector so the act
        # can use by="ref" instead of a point at all.
        for el in dom:
            if not isinstance(el, dict):
                continue
            name = str(el.get("name") or "")
            sub_text = " ".join(
                str((box or {}).get("text") or "")
                for box in (el.get("text_boxes") or [])
                if isinstance(box, dict))
            hay = (name + " " + sub_text).strip()
            if target_text.lower() not in hay.lower():
                continue
            if _flag_true(el.get("disabled")) \
                    or _flag_true(el.get("hidden")) \
                    or _flag_false(el.get("visible")) \
                    or _flag_true(el.get("offscreen")) \
                    or _flag_true(el.get("occluded")):
                continue
            box = el.get("box") or {}
            if not isinstance(box, dict) or not box:
                continue
            box_values = [_finite_coord(box.get(k)) for k in
                          ("x", "y", "width", "height")]
            has_box = all(v is not None for v in box_values) \
                and box_values[2] > 0 and box_values[3] > 0
            if box.get("centre_x") is not None:
                cx = _finite_coord(box.get("centre_x"))
                cy = _finite_coord(box.get("centre_y"))
                if cx is None or cy is None:
                    continue
                if has_box and not (
                        box_values[0] <= cx
                        <= box_values[0] + box_values[2]
                        and box_values[1] <= cy
                        <= box_values[1] + box_values[3]):
                    continue
                if box.get("width") is not None and not has_box:
                    continue
            elif has_box:
                cx = box_values[0] + box_values[2] / 2
                cy = box_values[1] + box_values[3] / 2
            else:
                continue
            exact = target_text.lower() in (
                name.strip().lower(), hay.strip().lower())
            candidates.append({
                "rung": "dom_box", "x": cx, "y": cy,
                "frame": "viewport",
                "confidence": 0.95 if exact else 0.8,
                "label": name.strip() or hay.strip(),
                "role": el.get("role") or "",
                "name": name.strip() or hay.strip(),
                "ref": el.get("ref") or "",
                # Tier 5 C-L16: a truncated CSS path (observe.js
                # stops at 6 levels) is NOT a unique anchor — it
                # matches every same-shaped subtree. Drop it here
                # so the act rung resolves by ref instead; the
                # ref is re-validated by name in act.js.
                "selector": "" if el.get("selector_truncated")
                else (el.get("selector") or "")})
    elif isinstance(dom, dict):
        for node, _path in _walk_dom(dom):
            text = str(node.get("text") or "") + " " + str(
                (node.get("attrs") or {}).get("aria-label") or "")
            if target_text.lower() in text.lower():
                box = node.get("box") or {}
                if isinstance(box, dict) and box.get("x") is not None:
                    # Nested-tree legacy shape: the box centre
                    # when centre terms exist, else the stored
                    # point (kept for callers that still build
                    # trees by hand).
                    if box.get("centre_x") is not None:
                        cx = _finite_coord(box.get("centre_x"))
                        cy = _finite_coord(box.get("centre_y"))
                    else:
                        cx = _finite_coord(box.get("x"))
                        cy = _finite_coord(box.get("y"))
                    if cx is None or cy is None:
                        continue
                    candidates.append({
                        "rung": "dom_box", "x": cx,
                        "y": cy, "frame": "viewport",
                        "confidence": 0.9,
                        "label": text.strip(),
                        "role": node.get("role") or "",
                        "name": text.strip()})
    obs_stamp = observation.get("stamp") \
        or observation.get("pass_id")
    raw_marks = observation.get("marks")
    for mark in raw_marks if isinstance(raw_marks,
                                         (list, tuple)) else []:
        if not isinstance(mark, dict):
            continue
        if mark.get("stamp") is not None and obs_stamp is not None \
                and str(mark.get("stamp")) != str(obs_stamp):
            continue
        label = str(mark.get("label") or "")
        if target_text.lower() in label.lower():
            candidates.append({
                "rung": "mark", "x": mark.get("x"),
                "y": mark.get("y"),
                "confidence": 0.85 if label.strip().lower()
                == target_text.lower() else 0.75,
                "label": label,
                "mark": mark.get("number")})
    raw_ocr = observation.get("ocr_words")
    for word in raw_ocr if isinstance(raw_ocr, (list, tuple)) else []:
        text = word.get("text") if isinstance(word, dict) else str(word)
        if str(text or "").strip().lower() == target_text.lower() \
                and _ocr_conf_ok(word):
            box = _ocr_word_box(word)
            if box is not None:
                candidates.append({
                    "rung": "ocr",
                    "x": round((box[0] + box[2]) / 2),
                    "y": round((box[1] + box[3]) / 2),
                    "confidence": 0.7, "label": str(text)})
    if by == "point":
        try:
            x_text, y_text = target_text.split(",", 1)
            candidates.append({"rung": "raw", "x": int(x_text),
                               "y": int(y_text), "confidence": 0.0,
                               "label": "raw point %s" % target_text})
        except (ValueError, TypeError):
            pass
    picked = click_ladder_pick(candidates)
    if picked["status"] == "pick":
        cand = picked["candidate"]
        return {"status": "pick", "rung": picked["rung"],
                "candidate": cand,
                "action_class": classify_action_class(
                    cand.get("name", ""), cand.get("label", ""),
                    cand.get("role", "")),
                "role": cand.get("role", ""),
                "name": cand.get("name") or cand.get("label", "")}
    if picked["status"] == "refuse":
        vision, note = _vision_fallback(target_text, vision_fn)
        if vision is not None:
            return vision
        picked["vision_note"] = note
        # Bug 1 (secondary half): a ladder refusal with a dead
        # OCR engine must name the dead rung — the observation
        # carries no OCR words because there is no engine, not
        # because the screen is empty.
        picked["reason"] = _append_refusal_note(
            picked.get("reason"), _dead_ocr_note(browser=True))
    return picked


def _walk_dom(node):
    """Yield (node, path) over a DOM-node dict tree."""
    if not isinstance(node, dict):
        return
    stack = [(node, [], 0)]
    seen = 0
    while stack and seen < 20000:
        current, path, depth = stack.pop()
        if not isinstance(current, dict) or depth > 100:
            continue
        seen += 1
        yield current, path
        children = current.get("children")
        if isinstance(children, (list, tuple)):
            for child in reversed(children[:20000]):
                stack.append((child, [current] + path, depth + 1))


# ---------------------------------------------------------------------------
# Desktop observe + desktop picker (§1.5, internal helpers)
# ---------------------------------------------------------------------------

def desktop_observe(*, scope="", snapshot_fn=None, base_fn=None):
    """The desktop observe (§2.1): the loop's default
    `core.desktop.uia.desktop_snapshot` PLUS
    `perception_adapter.observe()` — one capture, one stamp.
    The snapshot's `stamp` IS the desktop pass id; the capture is
    called EXACTLY ONCE (by the adapter itself) and OCR first,
    then marks, controls, pixels, all against the same capture.

    Records: foreground window + focus label + UIA tree (controls)
    + OCR words + marks + foreground identity + virtual bounds.
    NO session-alive marker, NO route list, NO profile.

    A denylisted foreground yields an empty snapshot with
    `denied` and the goal pauses with the reason named; a capture
    failure yields an empty snapshot with `failed` and the goal
    pauses (M-29). A game foreground (M-37) pauses the same way.
    """
    if base_fn is None:
        try:
            from .desktop.uia_discover import desktop_snapshot as _base
            base_fn = _base
        except Exception:  # noqa: BLE001
            try:
                from core.desktop.uia_discover import (
                    desktop_snapshot as _base)
                base_fn = _base
            except Exception:  # noqa: BLE001 — no base: empty
                base_fn = lambda: None  # noqa: E731
    if snapshot_fn is None:
        try:
            from .desktop.perception_adapter import observe as _obs
            snapshot_fn = _obs
        except Exception:  # noqa: BLE001
            try:
                from core.desktop.perception_adapter import (
                    observe as _obs)
                snapshot_fn = _obs
            except Exception:  # noqa: BLE001 — no adapter: failed
                snapshot_fn = None
    base = None
    try:
        base = base_fn()
    except Exception:  # noqa: BLE001 — base failure: still try adapter
        base = None
    if not isinstance(base, dict):
        base = {}
    if snapshot_fn is None:
        return {"kind": "desktop", "status": "paused",
                "capture_status": "failed",
                "reason": ("the desktop observe has no perception "
                           "adapter — the capture cannot run, so the "
                           "goal pauses (M-29)"),
                "rule": "M-29-observe-death",
                "foreground": base.get("fg"),
                "focus": base.get("focus")}
    try:
        snap = snapshot_fn(scope)
    except Exception as exc:  # noqa: BLE001 — capture failure: empty
        return {"kind": "desktop", "status": "paused",
                "capture_status": "failed",
                "reason": "capture failed (%s) — the goal pauses "
                          "(M-29)" % _clean_echo(exc),
                "rule": "M-29-observe-death",
                "foreground": base.get("fg"),
                "focus": base.get("focus")}
    if not isinstance(snap, dict):
        return {"kind": "desktop", "status": "paused",
                "capture_status": "failed",
                "reason": "the perception adapter returned no "
                          "snapshot — the goal pauses (M-29)",
                "rule": "M-29-observe-death"}
    raw_status = snap.get("capture_status")
    if raw_status is None or (
            isinstance(raw_status, str) and not raw_status.strip()):
        status = "ok"
    elif isinstance(raw_status, str):
        status = raw_status.strip().lower()
    else:
        status = "unreadable"
    if status not in ("ok", "denied", "failed"):
        return {"kind": "desktop", "status": "paused",
                "capture_status": "failed",
                "reason": ("capture reported an unreadable status "
                           "(%s) — the goal pauses (M-29)"
                           % _clean_echo(raw_status, 80)),
                "rule": "M-29-observe-death",
                "foreground": base.get("fg"),
                "focus": base.get("focus")}
    if status == "denied":
        return {"kind": "desktop", "status": "paused",
                "capture_status": "denied",
                "reason": ("denylisted foreground: %s — the goal "
                           "pauses with the denylist reason named"
                           % _clean_echo(
                               snap.get("capture_reason")
                               or "denied")),
                "rule": "denylist-foreground",
                "foreground": base.get("fg"),
                "focus": base.get("focus")}
    if status == "failed":
        return {"kind": "desktop", "status": "paused",
                "capture_status": "failed",
                "reason": ("capture failed: %s — the goal pauses "
                           "(M-29)"
                           % _clean_echo(
                               snap.get("capture_reason")
                               or "failed")),
                "rule": "M-29-observe-death"}
    observation = {
        "kind": "desktop",
        "status": "ok",
        "pass_id": snap.get("stamp"),
        "stamp": snap.get("stamp"),
        "foreground": base.get("fg"),
        "focus": base.get("focus"),
        "foreground_identity": snap.get("foreground_identity"),
        "bounds": snap.get("bounds"),
        "controls": snap.get("controls") or [],
        "ocr_words": snap.get("ocr_words") or [],
        "marks": snap.get("marks") or [],
        "pixels": snap.get("pixels") or [],
        "notes": snap.get("notes") or {},
        "capture_status": status,
        "capture_reason": snap.get("capture_reason"),
    }
    game = None
    try:
        from . import browser_scope as _scope
        game = _scope.is_game_foreground(
            observation.get("foreground_identity") or
            {"title": observation.get("foreground")})
    except Exception:  # noqa: BLE001 — unreadable: no game recognised
        game = None
    if game:
        observation["status"] = "paused"
        observation["reason"] = (
            "the foreground is a denylisted game (%s) — the goal "
            "pauses (M-37)" % game)
        observation["rule"] = "M-37-game-denylist"
    return observation


def _control_usable(control):
    """A UIA control dict is usable when it is not disabled,
    hidden, or zero-size. Returns (usable, reason)."""
    if not isinstance(control, dict):
        return False, "not a control"
    if _flag_true(control.get("disabled")) \
            or _flag_false(control.get("enabled")):
        return False, "disabled"
    if _flag_true(control.get("hidden")) \
            or _flag_false(control.get("visible")):
        return False, "hidden"
    if _flag_true(control.get("offscreen")) \
            or _flag_true(control.get("occluded")):
        return False, "offscreen or occluded"
    rect = control.get("rect")
    if rect is not None:
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            return False, "unreadable rect"
        if any(_finite_coord(v) is None for v in rect):
            return False, "unreadable rect"
        left, top, right, bottom = rect
        if any(abs(float(v)) > 100000 for v in rect):
            return False, "unreadable rect"
        if right <= left or bottom <= top:
            return False, "zero-size"
    return True, ""


def _normalise_text(text):
    """Whole-word, case-insensitive, normalised text (§6.3
    folding without the confusable step: strip non-alphanumerics,
    fold case)."""
    if not isinstance(text, str):
        return ""
    folded = "".join(ch if ch.isalnum() else " "
                     for ch in text.lower())
    return " ".join(folded.split())


def _press_ok(result):
    """Whether a hotkey press succeeded, across the shapes a
    press function returns: True, or the control_input success
    message ("Pressed hotkey ..."), count as sent; anything else
    (False, None, a refusal message) counts as failed. Returns
    (ok, detail). Never raises."""
    try:
        if result is True:
            return True, "pressed"
        if isinstance(result, str):
            if result.startswith("Pressed"):
                return True, _clean_echo(result)
            return False, _clean_echo(result)
        if isinstance(result, dict):
            if result.get("ok") is True:
                return True, _clean_echo(
                    result.get("message") or "pressed")
            return False, _clean_echo(
                result.get("error") or result.get("message")
                or "press refused")
        kind = getattr(result, "kind", None)
        message = getattr(result, "message", None)
        if isinstance(message, str) and kind in (
                "verified", "unverified", "failed"):
            if kind == "failed":
                return False, _clean_echo(message)
            if message.startswith("Pressed"):
                return True, _clean_echo(message)
            return False, _clean_echo(message)
        return False, "press returned no confirmation"
    except Exception:  # noqa: BLE001
        return False, "press result unreadable"


def _marks_signature(marks):
    """A comparable signature for a marks table: the sorted
    (name, rect) pairs. A changed layout is a changed signature;
    an unchanged layout is the same tuple. Never raises."""
    try:
        items = sorted(
            (str(m.get("name") or ""), str(m.get("rect") or ""))
            for m in (marks or []) if isinstance(m, dict))
        return tuple(items)
    except Exception:  # noqa: BLE001
        return ()


def _default_shortcut_marks():
    """A fresh marks walk for the shortcut verify — the FRESH
    walk (enumerate_marks), never the P2 layout cache: a cached
    table would report \"no change\" by construction. Never
    raises: an unreadable screen reads as no marks."""
    try:
        from .desktop.uia_marks import enumerate_marks as _enum

        marks, _note = _enum("")
        return marks
    except Exception:  # noqa: BLE001
        return []


def _shortcut_slug(action: str) -> str:
    """A stable quirk slug for a failed shortcut, e.g.
    \"shortcut-menu-file-save-failed\"."""
    slug = re.sub(r"[^0-9a-z]+", "-", str(action or "").lower())
    slug = slug.strip("-") or "unknown"
    return ("shortcut-%s-failed" % slug)[:80]


def try_adapter_shortcut(snapshot_or_foreground, target, *,
                         foreground=None, press_fn=None,
                         marks_fn=None, title_fn=None,
                         record_quirk_fn=None):
    """Shortcut-first (Phase 17.5 P3): try the foreground app's
    adapter shortcut for ``target`` before the click ladder.

    ``snapshot_or_foreground`` is a desktop snapshot (its
    foreground_identity is used) or a foreground-identity dict;
    ``foreground`` overrides it, and a missing identity falls
    back to the live foreground read. Returns None when no
    shortcut applies — no adapter, no vocabulary match, no
    shortcut for the action, or a confirm-gated action (a
    shortcut must never bypass the adapter's confirm list) —
    and the caller runs the ladder unchanged. Otherwise returns
    {status, app_id, action, combos, ...}:

    - "shortcut-ok": every combo pressed; "verified" True when
      the marks signature or the foreground title changed after
      the press, False when the press went out but no effect was
      observed (the press still happened — the result says so
      honestly, it never claims the action worked).
    - "shortcut-failed": a press raised or refused; a quirk is
      recorded on the adapter and the caller falls back to the
      ladder once.

    The press function defaults to control_input.press_hotkey
    (one SendInput per combo element; a chord is several
    elements). Never raises."""
    try:
        fg = foreground
        if fg is None and isinstance(snapshot_or_foreground, dict):
            # A snapshot carries its foreground_identity; a bare
            # identity dict IS the foreground.
            fg = (snapshot_or_foreground.get("foreground_identity")
                  or snapshot_or_foreground)
        if not isinstance(fg, dict) or not fg:
            try:
                from .desktop import control as _control

                fg = _control._foreground_identity()
            except Exception:  # noqa: BLE001 — no identity: no
                return None  # shortcut, ladder as today
        try:
            from .desktop import app_adapters as _adapters
        except Exception:  # noqa: BLE001 — no adapters: no shortcut
            return None
        identified = _adapters.identify(fg)
        app_id = identified.get("matched")
        if not app_id:
            return None
        record = _adapters._REGISTRY.get(app_id)
        if record is None:
            return None
        vocabulary = record.get("vocabulary") or {}
        if not vocabulary:
            return None
        needle = _adapters._clean_phrase(target)
        if not needle:
            return None
        entry = vocabulary.get(needle)
        if entry is None:
            matches = [phrase for phrase in vocabulary
                       if needle in phrase or phrase in needle]
            if not matches:
                return None
            entry = vocabulary[max(matches, key=len)]
        if not isinstance(entry, dict):
            return None
        quirk = entry.get("quirk")
        if quirk is not None:
            quirk_record = (record.get("quirks") or {}).get(quirk) or {}
            working = quirk_record.get("working", True) \
                if isinstance(quirk_record, dict) else True
            if working is False or _flag_false(working):
                return None  # the adapter says this action is
                # broken — the ladder proceeds as today
        action = _adapters._entry_action(entry)
        if action in (record.get("confirm_actions") or []):
            return None  # a shortcut must never bypass confirmation
        combos = _adapters.shortcut_for(app_id, action)
        if not isinstance(combos, (list, tuple)) or not combos \
                or not all(isinstance(c, str) and c.strip()
                           for c in combos):
            return None
        combos = list(combos)
        press = press_fn
        if press is None:
            try:
                from .desktop.control_input import (
                    press_hotkey as _press)
            except Exception:  # noqa: BLE001 — no press path
                return None
            press = _press
        read_marks = marks_fn or _default_shortcut_marks
        read_title = title_fn or _foreground_title
        try:
            before_marks = _marks_signature(read_marks())
        except Exception:  # noqa: BLE001 — unreadable baseline
            before_marks = ()  # reads as "could not tell"
        try:
            before_title = read_title()
        except Exception:  # noqa: BLE001
            before_title = None
        pressed: list = []
        for combo in combos:
            try:
                result = press(combo)
            except Exception as exc:  # noqa: BLE001 — a failed
                result = None  # press falls back, never raises
                pressed.append({"combo": combo, "ok": False,
                                "detail": str(exc)})
                break
            ok, detail = _press_ok(result)
            pressed.append({"combo": combo, "ok": bool(ok),
                            "detail": detail})
            if not ok:
                break
        failed = [p for p in pressed if not p.get("ok")]
        if failed:
            reason = str(failed[0].get("detail") or
                         "the shortcut did not press")
            slug = _shortcut_slug(action)
            try:
                recorder = record_quirk_fn or _adapters.note_adapter_quirk
                recorded = recorder(app_id, slug,
                                    "shortcut %s for '%s' failed: %s"
                                    % (" + ".join(combos), action, reason))
                quirk_name = (recorded.get("quirk")
                              if isinstance(recorded, dict) else None)
            except Exception:  # noqa: BLE001 — the quirk note
                quirk_name = None  # never blocks the fallback
            return {"status": "shortcut-failed", "app_id": app_id,
                    "action": action, "combos": list(combos),
                    "pressed": pressed, "reason": reason,
                    "quirk": quirk_name}
        try:
            after_marks = _marks_signature(read_marks())
        except Exception:  # noqa: BLE001
            after_marks = before_marks
        try:
            after_title = read_title()
        except Exception:  # noqa: BLE001
            after_title = before_title
        title_changed = _titles_differ(before_title, after_title)
        changed = bool(after_marks != before_marks
                       or title_changed is True)
        if title_changed is None and after_marks == before_marks:
            verification = ("pressed, but the effect could not be "
                            "observed (screen unreadable)")
        elif changed:
            verification = "pressed — the screen changed afterwards"
        else:
            verification = ("pressed, but the screen looks unchanged "
                            "(the action may still have worked — "
                            "saving, for example, changes nothing "
                            "visible)")
        return {"status": "shortcut-ok", "app_id": app_id,
                "action": action, "combos": list(combos),
                "pressed": pressed, "verified": changed,
                "verification": verification}
    except Exception:  # noqa: BLE001 — the shortcut attempt never
        return None  # breaks the ladder


def pick_desktop(snapshot, target, *, adapter_vocabulary=None,
                 vision_fn=None, shortcut_fn=None, press_fn=None,
                 marks_fn=None, title_fn=None):
    """The desktop picker (§1.5/§2.2): picks from the desktop
    observation — UIA control / mark / OCR text candidates, with
    the click ladder's rung named per candidate and the action
    class from the adapter vocabulary (VS Code) or the control
    type + name (generic desktop, M-34 sight-path classification).

    UIA: exact name wins over substring; several usable candidates
    in the winning tier -> refuse with the candidate listing.
    Disabled/hidden/zero-size skipped with disclosure. Mark:
    re-grounded (stale -> re-observe, never click). OCR: whole-
    word, case-insensitive, normalised; several boxes -> refuse
    with candidates; one -> its centre. Electron wall
    (kind electron/chrome/chromium-unknown) -> fall back to
    mark/OCR rungs, never a full tree. A tie at the top rung asks
    instead of guessing (the ladder's tie rule). When the ladder
    refuses (nothing on-device matches), vision grounding runs
    as the last rung — screenshot -> Gemini -> coordinates, only
    when signed in; signed out it never runs and the refusal
    says so (``vision_note``). Ambiguity refuses above (UIA
    tier, OCR boxes) stand as they are — vision never overrides
    a refusal that needs the user to choose."""
    if not isinstance(snapshot, dict) or not snapshot:
        return {"status": "refuse",
                "reason": "no desktop observation to pick from — "
                          "re-observe"}
    target_text = str(target or "").strip()
    if not target_text:
        return {"status": "refuse",
                "reason": "no target named — the picker cannot pick "
                          "without one"}
    # Phase 17.5 (P3): shortcut-first — the adapter shortcut for
    # this target runs before the ladder. A pressed shortcut
    # (verified or not) IS the pick: the act already happened, so
    # the caller must not click again. A failed press falls back
    # to the ladder once below (the quirk is already recorded on
    # the adapter); no shortcut at all runs the ladder unchanged.
    _shortcut_attempt = shortcut_fn or try_adapter_shortcut
    try:
        _shortcut = _shortcut_attempt(
            snapshot, target_text, press_fn=press_fn,
            marks_fn=marks_fn, title_fn=title_fn)
    except Exception:  # noqa: BLE001 — the attempt never breaks
        _shortcut = None  # the pick
    if isinstance(_shortcut, dict) and \
            _shortcut.get("status") == "shortcut-ok":
        return {"status": "pick", "rung": "shortcut",
                "candidate": {"label": target_text,
                             "name": target_text,
                             "action": _shortcut.get("action")},
                "action_class": classify_desktop_action(
                    "", target_text,
                    adapter_vocabulary=adapter_vocabulary),
                "role": "", "name": target_text,
                "shortcut": [c for c in (
                    _shortcut.get("combos")
                    if isinstance(_shortcut.get("combos"),
                                  (list, tuple)) else [])
                    if isinstance(c, str)],
                "verified": _shortcut.get("verified") is True,
                "verification": _clean_echo(
                    _shortcut.get("verification") or ""),
                "note": ("pressed %s — no click needed"
                         % " then ".join(
                             _clean_echo(c, 40) for c in (
                                 _shortcut.get("combos")
                                 if isinstance(
                                     _shortcut.get("combos"),
                                     (list, tuple)) else [])
                             if isinstance(c, str)))}
    needle = _normalise_text(target_text)
    wall = snapshot.get("electron_wall") or snapshot.get("wall")
    if not isinstance(wall, dict):
        wall = {}
    wall_kind = str(wall.get("kind") or "").strip().lower()
    behind_wall = wall_kind in ("electron", "chrome",
                                "chromium-unknown")
    candidates = []
    skipped = []
    if not behind_wall:
        raw_controls = snapshot.get("controls")
        controls = raw_controls if isinstance(
            raw_controls, (list, tuple)) else []
        exact, partial = [], []
        for control in controls:
            if not isinstance(control, dict):
                continue
            name = str(control.get("name") or "")
            if needle and _normalise_text(name) == needle:
                exact.append(control)
            elif needle and needle in _normalise_text(name):
                partial.append(control)
        tier, tier_kind = ((exact, "exact") if exact
                           else (partial, "partial"))
        if len(tier) > 1:
            usable = [c for c in tier if _control_usable(c)[0]]
            if len(usable) > 1:
                return {"status": "refuse",
                        "reason": ("several %s matches for %r — "
                                   "refusing with the candidate "
                                   "listing, never guessing: %s"
                                   % (tier_kind, target_text,
                                      "; ".join(
                                          _clean_echo(c.get("name"), 80)
                                          for c in usable[:10]))),
                        "rule": "ambiguous-tier",
                        "candidates": [
                            _clean_echo(c.get("name"), 80)
                            for c in usable[:10]]}
        for control in tier:
            ok, why = _control_usable(control)
            if not ok:
                skipped.append("%s (%s)" % (control.get("name"), why))
                continue
            rect = control.get("rect")
            if isinstance(rect, (list, tuple)) and len(rect) == 4 \
                    and all(_finite_coord(v) is not None
                            for v in rect):
                left, top, right, bottom = rect
                candidates.append({
                    "rung": "uia_name",
                    "x": int((left + right) // 2),
                    "y": int((top + bottom) // 2),
                    "confidence": 0.95 if tier_kind == "exact" else 0.8,
                    "label": str(control.get("name") or ""),
                    "role": str(control.get("type") or ""),
                    "name": str(control.get("name") or ""),
                    "tier": tier_kind})
                break
    else:
        skipped.append("UIA tree is shallow behind the Electron wall "
                       "(%s) — falling back to mark/OCR rungs" % wall_kind)
    raw_marks = snapshot.get("marks")
    for mark in raw_marks if isinstance(raw_marks,
                                         (list, tuple)) else []:
        if not isinstance(mark, dict):
            continue
        label = str(mark.get("label") or "")
        if needle and needle in _normalise_text(label):
            grounded = re_ground_mark(mark, snapshot)
            if grounded["status"] == "re-observe":
                return {"status": "re-observe",
                        "reason": grounded["reason"]}
            x, y = grounded["point"]
            candidates.append({"rung": "mark", "x": x, "y": y,
                               "confidence": 0.85, "label": label,
                               "mark": mark.get("number")})
    ocr_hits = []
    seen_centres = set()
    raw_ocr = snapshot.get("ocr_words")
    for word in raw_ocr if isinstance(raw_ocr, (list, tuple)) else []:
        text = word.get("text") if isinstance(word, dict) else str(word)
        if _normalise_text(str(text or "")) == needle and needle \
                and _ocr_conf_ok(word):
            box = _ocr_word_box(word)
            centre = None
            if box is not None:
                centre = (round((box[0] + box[2]) / 2),
                          round((box[1] + box[3]) / 2))
            if centre is not None and centre in seen_centres:
                continue
            if centre is not None:
                seen_centres.add(centre)
            ocr_hits.append(word)
    if len(ocr_hits) > 1:
        return {"status": "refuse",
                "reason": ("several OCR boxes match %r — refusing "
                           "with the candidates named: %s"
                           % (_clean_echo(target_text, 80),
                              "; ".join(
                                  _clean_echo(
                                      w.get("text")
                                      if isinstance(w, dict) else w, 80)
                                  for w in ocr_hits[:10]))),
                "rule": "ambiguous-ocr",
                "candidates": [
                    _clean_echo(w.get("text")
                                if isinstance(w, dict) else w, 80)
                    for w in ocr_hits[:10]]}
    if len(ocr_hits) == 1:
        word = ocr_hits[0]
        box = _ocr_word_box(word)
        if box is not None:
            candidates.append({
                "rung": "ocr",
                "x": round((box[0] + box[2]) / 2),
                "y": round((box[1] + box[3]) / 2),
                "confidence": 0.7,
                "label": str(word.get("text"))})
    picked = click_ladder_pick(candidates)
    if picked["status"] != "pick":
        if picked["status"] == "refuse":
            vision, note = _vision_fallback(target_text, vision_fn)
            if vision is not None:
                if skipped:
                    vision["skipped"] = skipped
                return vision
            picked["vision_note"] = note
            # Bug 1 (secondary half): as in pick_browser — a
            # ladder refusal with a dead OCR engine names the
            # dead rung instead of reading as "nothing here".
            picked["reason"] = _append_refusal_note(
                picked.get("reason"), _dead_ocr_note(browser=False))
        if skipped:
            picked["skipped"] = skipped
        return picked
    cand = picked["candidate"]
    action_class = classify_desktop_action(
        cand.get("role", ""), cand.get("name", "") or cand.get("label", ""),
        adapter_vocabulary=adapter_vocabulary)
    out = {"status": "pick", "rung": picked["rung"],
           "candidate": cand, "action_class": action_class,
           "role": cand.get("role", ""),
           "name": cand.get("name") or cand.get("label", "")}
    if skipped:
        out["skipped"] = skipped
    if behind_wall:
        out["wall_note"] = ("Electron wall (%s): the UIA tree is "
                            "shallow — picked by the %s rung"
                            % (wall_kind, picked["rung"]))
    return out


def classify_desktop_action(control_type, name, *,
                            adapter_vocabulary=None):
    """The action class for a desktop control (M-34 sight-path
    classification): UIA control type + name, whole-word,
    case-insensitive, on the D-18 word list. For an app with an
    adapter (VS Code, 19 entries), the adapter vocabulary decides
    first; generic controls fall back to type + name. Uncertain
    -> consequential (ask)."""
    vocab = adapter_vocabulary or {}
    key = _normalise_text(str(name or ""))
    if isinstance(vocab, dict):
        for entry_name, entry in vocab.items():
            if _normalise_text(str(entry_name)) == key and key:
                if isinstance(entry, dict):
                    if _flag_true(entry.get("confirm")):
                        return "consequential"
                    if isinstance(entry.get("confirm"), bool):
                        return "navigation"
                    break
                break
    try:
        from . import browser_scope as _scope
        hay = " ".join(str(v or "") for v in (control_type, name))
        if _scope.matches_backstop_words(hay):
            return "consequential"
    except Exception:  # noqa: BLE001 — unreadable: consequential
        return "consequential"
    return "navigation"


# ---------------------------------------------------------------------------
# Desktop point rule (§1.5/§2.3) + visible click (D-8)
# ---------------------------------------------------------------------------

def desktop_point_fence(x, y, *, bounds=None, window_rect=None):
    """The fence (L-6) for desktop points: the point must be inside
    the virtual desktop bounds AND inside the window's visible
    rect, else refuse with the numbers. Desktop points are already
    in screen coordinates — NO §1.1 conversion runs on them.
    Returns (inside, detail)."""
    pair = _coord_pair(x, y)
    if pair is None:
        return False, {"reason": "the point is not a coordinate pair"}
    x, y = pair
    for rect, label, key in (
            (bounds, "virtual desktop bounds", "bounds"),
            (window_rect, "window's visible rect", "window_rect")):
        if rect is None:
            continue
        try:
            values = [_finite_coord(v) for v in rect]
        except TypeError:
            values = []
        if len(values) != 4 or any(v is None for v in values) \
                or values[2] <= values[0] or values[3] <= values[1]:
            return False, {
                "reason": ("the %s could not be read, so the "
                           "point cannot be fenced" % label),
                "point": (x, y)}
        left, top, right, bottom = (round(v) for v in values)
        if not (left <= x < right and top <= y < bottom):
            return False, {
                "reason": ("point (%d, %d) is outside the %s "
                           "(%d, %d, %d, %d)"
                           % (x, y, label, left, top, right, bottom)),
                "point": (x, y), key: (left, top, right, bottom)}
    return True, {"point": (x, y)}


def virtual_bounds():
    """The virtual desktop bounds via virtual_screen_bounds
    (core/desktop/screen_capture.py:972), or None when they cannot
    be determined."""
    try:
        from .desktop.screen_capture import (
            virtual_screen_bounds as _bounds)
        return _bounds()
    except Exception:  # noqa: BLE001
        try:
            from core.desktop.screen_capture import (
                virtual_screen_bounds as _bounds)
            return _bounds()
        except Exception:  # noqa: BLE001 — unmeasurable: None
            return None


def visible_click(x, y):
    """The VISIBLE click (D-8): the physical cursor moves to the
    point via the SendInput hub (`_sendinput_move`,
    core/desktop/cursor_input.py:288) and the click goes through
    the hub — NOT via `el.click_input()`. On darwin the hub
    drives the platform backend's input engine instead (Phase
    4b), and a failure carries the backend's own receipt (e.g.
    the Accessibility Settings path) in the reason. Returns
    (ok, detail). Off Windows (or with no hub) the click is
    honestly unavailable, never silently faked."""
    try:
        from .desktop.cursor_input import (
            _sendinput_move as _move, _sendinput_click as _click,
            last_backend_receipt as _last_receipt)
    except Exception:  # noqa: BLE001
        try:
            from core.desktop.cursor_input import (
                _sendinput_move as _move,
                _sendinput_click as _click,
                last_backend_receipt as _last_receipt)
        except Exception:  # noqa: BLE001 — no hub here
            return False, {"reason": ("the SendInput hub is not "
                                      "available on this machine — "
                                      "no click was made")}
    try:
        if not _move(int(x), int(y)):
            reason = ("the cursor could not be moved "
                      "to (%d, %d)" % (int(x), int(y)))
            receipt = _last_receipt()
            if receipt:
                reason += " — %s" % receipt
            return False, {"reason": reason}
        if not _click("left", 1):
            reason = ("the cursor moved to (%d, %d) "
                      "but the click did not land"
                      % (int(x), int(y)))
            receipt = _last_receipt()
            if receipt:
                reason += " — %s" % receipt
            return False, {"reason": reason}
    except Exception as exc:  # noqa: BLE001 — hub failure: no click
        return False, {"reason": "the visible click failed: %s" % exc}
    return True, {"point": (int(x), int(y)), "visible": True}


# ---------------------------------------------------------------------------
# Routes (§1.7) — extension primary, CDP fallback, sight fallback,
# desktop primary for desktop apps
# ---------------------------------------------------------------------------

# Route-availability probes. The browser worker owns core/browser/
# (conversion, host, channel, extension, CDP bypass, denylist); the
# extension probe is registered by core/browser/extension_route at
# startup (register_extension_route) once the channel is up — until
# then the extension route honestly reports itself unavailable
# instead of being guessed at.
_ROUTE_PROBES: dict = {}


def register_route_probe(route, fn):
    """Register an availability probe for a route (the browser
    worker's seam: its host registers the extension probe when
    core/browser/ lands). ``fn`` returns (available, reason)."""
    _ROUTE_PROBES[str(route)] = fn


def _extension_available():
    probe = _ROUTE_PROBES.get("extension")
    if probe is not None:
        try:
            return bool(probe()[0]), str(probe()[1] or "")
        except Exception as exc:  # noqa: BLE001 — probe failed: dead
            return False, "extension probe failed: %s" % exc
    return False, ("the extension route is unavailable — the "
                   "browser host in core/browser/ has not started "
                   "yet (start VYUK and connect the browser add-on)")


def _cdp_available():
    """CDP attach/launch fallback — probe the NORMAL port first
    with `_cdp_handshake` in core/desktop/browser_cdp.py
    (takes the debug port; the default is 9222 via `_cdp_port`),
    VALIDATED by `_cdp_response_is_chrome` on the /json/version
    shape (Tier 5 C-M3: the old handshake returned {version,
    targets} for ANY JSON that parses — any JSON server on the
    port read as "CDP live"). A standard --remote-debugging-port
    server answers /json/version, and page targets in /json/list
    are enough — the browser socket lives in /json/version, and
    /json/list never carries a browser-type target on a standard
    Chrome (field check B2, 2026-11-17: HeadlessChrome 156 lists
    only page targets). The toggle probe (`_cdp_handshake_toggle`)
    is reserved for toggle servers, where /json/version 404s
    and the normal handshake returns None before ever trying
    /json/list. While both probes are absent, CDP refuses with
    "CDP bypass unavailable" rather than reimplementing the
    bypass here. Tier 5 C-M11: a live CDP port that serves the
    separate debug-profile Chrome (no logins/tabs) is NOT the
    user's real browser — it refuses here, with the reason
    naming the extension route instead."""
    try:
        from .desktop.browser_cdp import (
            _cdp_handshake as _handshake,
            _cdp_response_is_chrome as _is_chrome,
            _cdp_handshake_toggle as _toggle,
            _cdp_handshake_toggle_reason as _reason_fn,
            _cdp_port as _port_fn)
    except Exception:  # noqa: BLE001
        try:
            from core.desktop.browser_cdp import (
                _cdp_handshake as _handshake,
                _cdp_response_is_chrome as _is_chrome,
                _cdp_handshake_toggle as _toggle,
                _cdp_handshake_toggle_reason as _reason_fn,
                _cdp_port as _port_fn)
        except Exception:  # noqa: BLE001 — not there yet
            return False, "CDP bypass unavailable"
    try:
        port = _port_fn()
    except Exception:  # noqa: BLE001 — unreadable: default port
        port = 9222
    # Normal port first: /json/version answering WITH a
    # Chrome-shaped Browser string means a CDP server is there
    # (Tier 5 C-M3 — the old handshake returned a dict for ANY
    # JSON that parses, so any JSON server read as "CDP live";
    # the version shape is validated here, and the toggle
    # fallback below still demands a browser-type target, so a
    # pages-only /json/list never counts on its own).
    try:
        hs = _handshake(port)
        if isinstance(hs, dict) and _is_chrome(hs.get("version")):
            if _cdp_port_is_debug_profile(port):
                return False, (
                    "the CDP endpoint on port %d is the separate "
                    "debug-profile Chrome (no logins, no open tabs) "
                    "— not your everyday browser; connect the "
                    "browser add-on (extension route) instead"
                    % port)
            return True, ""
    except Exception:  # noqa: BLE001 — fall through to toggle
        pass
    # Toggle server: /json/version 404s, so the normal handshake
    # returned None — try the toggle probe, which reads
    # /json/list directly and needs a browser-type target (the
    # N-9 premise, still owed from his machine).
    try:
        result = _toggle(port)
    except Exception as exc:  # noqa: BLE001 — toggle failed: dead
        return False, "CDP bypass unavailable (%s)" % exc
    if result:
        return True, ""
    try:
        reason = _reason_fn()
    except Exception:  # noqa: BLE001 — no reason: generic
        reason = None
    return False, "CDP bypass unavailable (%s)" % (
        reason or "no browser-type CDP target answered")


def _cdp_port_is_debug_profile(port):
    """True when ``port`` is named by the DEBUG profile's
    DevToolsActivePort file but NOT by the default (real)
    profile's (Tier 5 C-M11). The file outlives its server, so
    a stale debug file alone is not proof — but when the real
    profile names the same port, the endpoint IS the real
    browser and this returns False. Any unreadable file reads
    as "not this profile". Never raises."""
    try:
        from .desktop.browser_cdp import (
            _debug_profile_dir as _debug_dir,
            _default_chrome_profile_dir as _default_dir,
            _read_devtools_active_port as _read_port)
    except Exception:  # noqa: BLE001
        try:
            from core.desktop.browser_cdp import (
                _debug_profile_dir as _debug_dir,
                _default_chrome_profile_dir as _default_dir,
                _read_devtools_active_port as _read_port)
        except Exception:  # noqa: BLE001 — unreadable: not debug
            return False
    try:
        debug_dir = _debug_dir()
        if debug_dir is None:
            return False
        if _read_port(debug_dir) != port:
            return False
        default_dir = _default_dir()
        if default_dir is not None and _read_port(default_dir) == port:
            return False  # the real profile names it too: real browser
        return True
    except Exception:  # noqa: BLE001 — unreadable: not debug
        return False


def _sight_available():
    probe = _ROUTE_PROBES.get("sight")
    if probe is not None:
        try:
            return bool(probe()[0]), str(probe()[1] or "")
        except Exception as exc:  # noqa: BLE001 — probe failed: dead
            return False, "sight+click probe failed: %s" % exc
    try:
        from .desktop import screen_capture as _sc  # noqa: F401
        return True, ""
    except Exception:  # noqa: BLE001 — no capture stack
        return False, ("sight+click is unavailable — no screen "
                       "capture stack on this machine")


def _route_available(route):
    if route == "extension":
        return _extension_available()
    if route == "cdp":
        return _cdp_available()
    if route == "sight":
        return _sight_available()
    if route == "desktop":
        return _sight_available()
    return False, "unknown route %r" % route


# ---------------------------------------------------------------------------
# Click-route probe (Bug 1, secondary half): the honest capability
# answer. The model answers "you can click anywhere right" from
# this tool's registry description, so that description must be
# backed by a live probe, not by the tool existing. The probe is
# cheap local checks only — the route availability functions this
# module already uses, tesseract_path(), and the UIA engines'
# import-level availability — no network, no launching Chrome, no
# screenshot, no model call. It never raises: an unreadable leg
# reads as dead, with its reason named.
# ---------------------------------------------------------------------------

def _probe_ocr():
    """(live, path-or-None, reason): the OCR leg of the probe."""
    try:
        from .voice.local_assets_tesseract import tesseract_path
    except Exception:  # noqa: BLE001 — dual-import trap
        try:
            from core.voice.local_assets_tesseract import tesseract_path
        except Exception:  # noqa: BLE001 — unreadable: dead
            return False, None, "the OCR engine module is unreadable"
    try:
        path = tesseract_path()
    except Exception as exc:  # noqa: BLE001 — resolution failed: dead
        return False, None, "the OCR engine could not be resolved (%s)" % exc
    if path is None:
        return False, None, "no Tesseract engine resolves on this machine"
    return True, str(path), ""


def _probe_uia():
    """(live, reason): the UIA leg of the probe — any engine
    available, without opening anything (engines_status is the
    import-level check)."""
    try:
        from .desktop import uia_engine as _uia
    except Exception:  # noqa: BLE001 — dual-import trap
        try:
            from core.desktop import uia_engine as _uia
        except Exception:  # noqa: BLE001 — unreadable: dead
            return False, "the UIA engine module is unreadable"
    try:
        status = _uia.engines_status()
    except Exception as exc:  # noqa: BLE001 — status failed: dead
        return False, "the UIA engines could not be checked (%s)" % exc
    live = [name for name, entry in (status or {}).items()
            if isinstance(entry, dict) and entry.get("available")]
    if live:
        return True, ""
    reasons = [str(entry.get("reason") or "") for entry in
               (status or {}).values() if isinstance(entry, dict)]
    return False, ("; ".join(r for r in reasons if r)
                   or "no UIA engine is available")


def probe_click_routes():
    """Which click routes are actually live right now.

    Returns {"routes": {"extension"/"cdp"/"sight": {"live", "reason"}},
    "ocr": {"live", "path", "reason"}, "uia": {"live", "reason"},
    "live_routes": [names in ladder order], "summary": one line}.
    The summary is the honest capability answer: it names the
    first live route, and when the only live route is sight with
    a dead OCR engine it says screen reading isn't set up and
    the browser add-on should be connected first — never a bare
    "I can click anywhere". Never raises."""
    routes = {}
    for name in ("extension", "cdp", "sight"):
        try:
            live, reason = _route_available(name)
        except Exception as exc:  # noqa: BLE001 — probe failed: dead
            live, reason = False, "route probe failed: %s" % exc
        routes[name] = {"live": bool(live), "reason": str(reason or "")}
    ocr_live, ocr_path, ocr_reason = _probe_ocr()
    uia_live, uia_reason = _probe_uia()
    live_routes = [n for n in ("extension", "cdp", "sight")
                   if routes[n]["live"]]
    if routes["extension"]["live"]:
        summary = ("I can click anywhere in your browser through the "
                   "connected browser add-on.")
    elif routes["cdp"]["live"]:
        summary = ("I can click in your browser through its debugging "
                   "connection — the browser add-on isn't connected.")
    elif routes["sight"]["live"] and ocr_live:
        summary = ("I can click on things on screen by their text or "
                   "control name through screen reading — the browser "
                   "add-on isn't connected.")
    elif routes["sight"]["live"]:
        summary = ("Screen reading isn't set up — the OCR engine isn't "
                   "in place — and the browser add-on isn't connected, "
                   "so I can't find that icon; connect the browser "
                   "add-on first.")
    else:
        summary = ("No click route is live right now — the browser "
                   "add-on isn't connected and screen reading isn't "
                   "set up; connect the browser add-on first.")
    return {"routes": routes,
            "ocr": {"live": ocr_live, "path": ocr_path,
                    "reason": ocr_reason},
            "uia": {"live": uia_live, "reason": uia_reason},
            "live_routes": live_routes,
            "summary": summary}


def click_capability_summary() -> str:
    """The honest one-line click capability, from a live probe.
    Never raises — a failed probe says so instead of claiming a
    route."""
    try:
        return str(probe_click_routes()["summary"])
    except Exception:  # noqa: BLE001 — probe failed: say so
        return ("I can't tell which click routes are live right now — "
                "the probe failed; try the click and I'll say what "
                "happened.")


def click_tool_description() -> str:
    """The registry description: the probe-backed right-now line
    FIRST, then the static capability. First because the
    assistant declaration cap (150 chars, toolbox_declarations)
    truncates from the end — a trailing honest line would never
    reach the model in capped profiles, and the right-now line
    is the part the model must not get wrong."""
    return ("Right now: " + click_capability_summary() + " "
            + _TOOL_DESCRIPTION)


def refresh_tool_description(registry=None) -> bool:
    """Re-probe and rewrite the registered click_anywhere
    description when it changed — routes connect and disconnect
    after registration (the add-on connects mid-session), so a
    startup-time description goes stale. ``registry`` is the
    registry to update (the funnel singleton when omitted, the
    same private-record access register_all already uses).
    Returns True when the stored description changed. Never
    raises; a missing registry record is a no-op."""
    try:
        if registry is None:
            try:
                from .funnel.tools_registry import tools as _tools
            except Exception:  # noqa: BLE001 — dual-import trap
                from core.funnel.tools_registry import tools as _tools
            registry = _tools
        record = registry._tools.get("click_anywhere")
        if not isinstance(record, dict):
            return False
        fresh = click_tool_description()
        if record.get("description") == fresh:
            return False
        record["description"] = fresh
        return True
    except Exception:  # noqa: BLE001 — refresh never sinks a caller
        return False


def _append_refusal_note(reason, note) -> str:
    """``reason`` + ``note`` as one refusal, punctuated. "" note
    returns the reason untouched."""
    note = str(note or "").strip()
    if not note:
        return str(reason or "")
    reason = str(reason or "").rstrip()
    if reason and not reason.endswith((".", "!", "?")):
        reason += "."
    return (reason + " " + note) if reason else note


def _dead_ocr_note(*, browser=True) -> str:
    """The dead-OCR sentence a ladder refusal carries, or "" when
    OCR is live. Probe-backed: the browser variant names the
    add-on only when it really is disconnected; the desktop
    variant names what still works (UIA names / marks)."""
    try:
        probe = probe_click_routes()
    except Exception:  # noqa: BLE001 — no probe: no claim
        return ""
    if probe.get("ocr", {}).get("live"):
        return ""
    if browser:
        if not probe.get("routes", {}).get(
                "extension", {}).get("live"):
            return ("Screen reading isn't set up — the OCR engine "
                    "isn't in place — and the browser add-on isn't "
                    "connected, so I can't find that icon; connect "
                    "the browser add-on first.")
        return ("Screen reading isn't set up — the OCR engine isn't "
                "in place — so text on screen can't be found by its "
                "words; the browser add-on is connected, so page "
                "controls still work.")
    if probe.get("uia", {}).get("live"):
        return ("Screen reading isn't set up — the OCR engine isn't "
                "in place — so text on screen can't be found by its "
                "words; UIA control names and marks still work.")
    return ("Screen reading isn't set up — the OCR engine isn't in "
            "place — so text on screen can't be found by its words, "
            "and no UIA controls are reachable either.")


# First-run onboarding (2026-11-16): a dead browser route is
# the browser never having been connected as often as a route
# dying mid-goal — the pause names the one-tap way back, so a
# fresh install that skipped the browser ask is told the fix
# instead of only the route-death procedure.
_CONNECT_WAY_BACK = (
    " If your browser was never connected, tap 'Connect my "
    "browser' and I'll set it up — one tap, about a minute.")


def _extension_jit_guidance(reason, browser="chrome"):
    """The Phase 4 extension JIT guidance for a dead extension
    route, classified from the probe reason the resolver already
    holds (``core/browser/extension_jit.py``). "" when the
    guidance cannot be built — the caller then falls back to
    ``_CONNECT_WAY_BACK``. Never raises."""
    try:
        from .browser import extension_jit as _jit
    except Exception:  # noqa: BLE001 — try the other name
        try:
            from core.browser import extension_jit as _jit
        except Exception:  # noqa: BLE001 — no guidance: fallback
            return ""
    try:
        state = _jit.classify_from_probe(False, reason)
        return _jit.guidance_for(state, browser=browser)
    except Exception:  # noqa: BLE001 — guidance never raises; belt
        return ""


def resolve_route(route, *, browser="chrome"):
    """Resolve the route for one act (§1.7). Desktop apps use the
    desktop route as their primary, not a fallback. Returns
    (route, outcome): outcome is None when the route is live,
    else the route-death pause dict — a route death pauses the
    goal (M-29), it never silently falls through to another
    route mid-goal. This is the EXPLICIT-route resolver: use
    resolve_default_route when no route was requested."""
    available, reason = _route_available(route)
    if available:
        return route, None
    pause_reason = (
        "the %s route died (%s) — the goal pauses; %s"
        % (route, reason, ROUTE_DEATH_WHAT_TO_DO))
    if route == "extension":
        # Phase 4 (E1–E3): the pause names the fix for the
        # extension state the probe could tell apart, and offers
        # the guided one-tap connect — the old way-back line
        # ("about a minute", never connected only) is subsumed
        # by it. The guidance falls back to the way-back line
        # when it cannot be built.
        jit = _extension_jit_guidance(reason, browser=browser)
        pause_reason += " " + (jit or _CONNECT_WAY_BACK.strip())
    elif route == "cdp":
        pause_reason += _CONNECT_WAY_BACK
    return route, _paused(
        pause_reason,
        rule="M-29-route-death", route=route, browser=browser)


def resolve_default_route(*, browser="chrome"):
    """Resolve the DEFAULT route — no route was requested (§1.7,
    hunt #2, 2026-11-16). Walks the documented order extension
    -> CDP -> sight and uses the first live route. This is route
    SELECTION, not a mid-goal fall-through: M-29 forbids silently
    switching routes after one was named and died; it does not
    forbid picking the first live route when none was named.
    Before this fix the default was the extension route, which
    is dead (no extension probe is registered anywhere), so
    every default click paused even with the browser connected.
    Returns (route, None) for the first live route, else
    (None, pause-dict) naming every dead route honestly."""
    tried = []
    for candidate in ("extension", "cdp", "sight"):
        available, reason = _route_available(candidate)
        if available:
            return candidate, None
        tried.append((candidate, reason))
    pause_reason = (
        "no browser route is live — " + "; ".join(
            "the %s route is unavailable (%s)" % (name, why)
            for name, why in tried)
        + " — the goal pauses; %s"
        % ROUTE_DEATH_WHAT_TO_DO)
    # Phase 4 (E1–E3): the extension is the primary route, so its
    # state is the one the user can fix — append its JIT guidance
    # (classified from the extension tried-reason above) instead
    # of the generic way-back line; the way-back line is the
    # fallback when the guidance cannot be built.
    _ext_reason = dict(tried).get("extension", "")
    jit = _extension_jit_guidance(_ext_reason, browser=browser)
    pause_reason += " " + (jit or _CONNECT_WAY_BACK.strip())
    return None, _paused(
        pause_reason,
        rule="M-29-route-death", route="extension", browser=browser)


# ---------------------------------------------------------------------------
# The CDP act (hunt fix #2b, 2026-11-16)
# ---------------------------------------------------------------------------

def _cdp_click(target, by, confirm):
    """CDP act seam — the real Playwright click via browser_click
    (core/browser_dispatch.py:152). Lazy import: browser_dispatch
    is only pulled in when a CDP act actually runs, so importing
    this module never drags the browser stack in. Tests stub this
    seam, or the dispatch function itself."""
    from .browser_dispatch import browser_click
    return browser_click(target, by=by, confirm=bool(confirm))


def _cdp_type(target, text, by, confirm):
    """CDP act seam — the real Playwright fill via browser_type
    (core/browser_dispatch.py:163). Same lazy-import shape as
    _cdp_click."""
    from .browser_dispatch import browser_type
    return browser_type(target, text, by=by, confirm=bool(confirm))


def _cdp_press(key, confirm):
    """CDP act seam — the real Playwright key press via
    browser_press (core/browser_dispatch.py:191). Same
    lazy-import shape as _cdp_click."""
    from .browser_dispatch import browser_press
    return browser_press(key, confirm=bool(confirm))


def _cdp_navigate(url):
    """CDP act seam — the real Playwright navigation via
    browser_control("goto", url=...) (core/browser_dispatch.py:51).
    Same lazy-import shape as _cdp_click."""
    from .browser_dispatch import browser_control
    return browser_control("goto", url=url)


def _cdp_read(query):
    """CDP act seam — the real page read via browser_read
    (core/browser_dispatch.py:112). No query reads the whole
    current page ("text"); a query searches the page for that
    text ("find") and returns the matching passages."""
    from .browser_dispatch import browser_read
    if str(query or "").strip():
        return browser_read("find", query=query)
    return browser_read("text")


def _cdp_result_text(result):
    """The browser_* result as plain text: browser_click returns a
    string; browser_type / browser_press return a string or an
    Outcome, which formats as its message string."""
    if isinstance(result, str):
        return result
    try:
        return str(result)
    except Exception:  # noqa: BLE001 — unreadable: no claim
        return ""


def _strip_bootstrap_note(text: str) -> str:
    """Drop the first-attach note before judging a browser result.

    _with_bootstrap (browser_session) prefixes "Attached to your
    Chrome to do this. " when THIS call attached — so a landed
    navigation reads "Attached to your Chrome to do this. Opened
    '...'". The note says the attach happened, not what the act
    did; the outcome translators judge the act, so they classify
    on the body after the note (the _classify_attached_open
    precedent in tools_handlers_command_url.py keeps the note in
    the message and skips it for classification). The full text,
    note included, is what the translators report. The import is
    lazy, as in _classify_attached_open — browser_session is
    heavy and this module must not import it at load time.
    """
    from .desktop.browser_session import _BOOTSTRAP_NOTE

    prefix = _BOOTSTRAP_NOTE + " "
    if text.startswith(prefix):
        return text[len(prefix):]
    return text


def _cdp_click_outcome(result, *, action, target, by):
    """Translate a browser_click string into the click_anywhere
    dict. A landed click starts with 'Clicked' — the in-tree
    precedent (music_player_spotify.py judges the same prefix).
    Anything else is an honest failure carrying the browser's
    own words: a miss, a no-guess list, a login wall, or a lost
    connection never reads as a click."""
    text = _cdp_result_text(result)
    body = _strip_bootstrap_note(text)
    if body.startswith("Clicked"):
        # Tier 5 C-M2: "Clicked … No effect followed" is
        # browser_click's own no-effect verdict — it must not
        # count as landed.
        if "No effect followed" in body:
            return _fail(text or "the browser click had no effect",
                         rule="cdp-click-no-effect")
        return _ok({"action": action, "target": target, "by": by,
                    "route": "cdp", "status": "clicked",
                    "report": text})
    return _fail(text or "the browser click returned no result",
                 rule="cdp-click-failed")


def _cdp_type_outcome(result, *, action, target, by):
    """Translate a browser_type result. A landed fill starts with
    'Filled' — except the read-back mismatch, which starts the
    same way but says the fill did not land as typed."""
    text = _cdp_result_text(result)
    body = _strip_bootstrap_note(text)
    if body.startswith("Filled") and "did not land as typed" not in body:
        return _ok({"action": action, "target": target, "by": by,
                    "route": "cdp", "status": "typed",
                    "report": text})
    return _fail(text or "the browser type returned no result",
                 rule="cdp-type-failed")


def _cdp_press_outcome(result, *, action, target, by):
    """Translate a browser_press result. A dispatched key starts
    with 'Pressed'."""
    text = _cdp_result_text(result)
    body = _strip_bootstrap_note(text)
    if body.startswith("Pressed"):
        return _ok({"action": action, "target": target, "by": by,
                    "route": "cdp", "status": "pressed",
                    "report": text})
    return _fail(text or "the browser press returned no result",
                 rule="cdp-press-failed")


def _cdp_navigate_outcome(result, *, action, target, by):
    """Translate a browser_control("goto") string into the
    click_anywhere dict. A landed navigation starts with
    'Opened' — or 'Still loading', the soft timeout: the page
    is under way and the connection is fine, so the act landed
    and the browser's own words say to wait or read. The
    first-attach note ("Attached to your Chrome to do this. ")
    is skipped for the check — a landed navigation on the call
    that attached reads the same as any other. Anything
    else is an honest failure carrying the browser's own words:
    a refused scheme, a failed open, or a dead session never
    reads as a navigation."""
    text = _cdp_result_text(result)
    body = _strip_bootstrap_note(text)
    if body.startswith("Opened ") or body.startswith("Still loading "):
        return _ok({"action": action, "target": target, "by": by,
                    "route": "cdp", "status": "navigated",
                    "report": text})
    return _fail(text or "the browser navigation returned no result",
                 rule="cdp-navigate-failed")


def _cdp_read_outcome(result, *, action, target, by):
    """Translate a browser_read string into the click_anywhere
    dict. A read has no single landed prefix — the page text
    itself is the result — so the translator fails on the
    known failure shapes and otherwise carries the browser's
    own words: a failed read and a dead session fail honestly;
    an empty page and a find with no hits are completed reads
    whose absence IS the answer."""
    text = _cdp_result_text(result)
    body = _strip_bootstrap_note(text)
    if body.startswith("Browser action failed") or body.startswith(
            "No controllable browser session is active."):
        return _fail(text or "the browser read returned no result",
                     rule="cdp-read-failed")
    return _ok({"action": action, "target": target, "by": by,
                "route": "cdp", "status": "read",
                "report": text})


def _cdp_act(action, target, by, role, name, text, confirm):
    """The CDP act (hunt fix #2b, extended by #2c, 2026-11-16):
    on a live CDP route, click/type/press/navigate/read actually
    act through browser_click / browser_type / browser_press /
    browser_control("goto") / browser_read instead of returning
    'routed' and doing nothing.

    Mapping (click_anywhere `by` -> browser_* `by`):
    - click selector -> selector (1:1).
    - click dom / uia_name -> role_button when the role is a
      button, else text: both name the element by its accessible
      name / visible text, which is what the DOM and UIA rungs
      identify.
    - click ocr -> text: OCR reads visible text; get_by_text
      matches it.
    - click/type/press point -> the C4 ask, mirrored from the
      sight/desktop branch: a raw point asks first; only a click
      re-issued with confirm=true acts (through browser_click
      by='point'). A type/press at a point keeps asking, exactly
      as on sight — it has no act of its own.
    - click mark -> NO mapping (a grounding mark is not a
      browser_read ref): a clear fail, never a guess.
    - type selector -> selector (1:1); type dom / uia_name ->
      label (the field's label is the browser-side name of a
      DOM/UIA field); type ocr / mark -> a clear fail, never a
      guessed fill.
    - press needs no locator: the key in `text` maps straight
      onto browser_press (any non-point `by`).
    - navigate -> browser_control("goto", url=target): the
      target IS the URL. An empty target is a clear fail, never
      a call with an empty URL. A landed navigation starts with
      'Opened' (or 'Still loading', the soft timeout — the page
      is under way, the connection is fine).
    - read -> browser_read: no target reads the whole current
      page ("text"); a target searches the page for that text
      ("find") and returns the matching passages. A find with
      no hits is a completed read, not a failure.

    Confirm: only the raw point rung reads click_anywhere's
    confirm (C4) — every other rung passes False, so the
    funnel's confirm gate stays the first ask and the
    browser_* trust gates stay the second. A browser result
    that did not land fails with the browser's own words."""
    by = str(by or "dom").strip().lower()
    confirm_yes = str(confirm).strip().lower() in ("true", "1", "yes", "on")
    if by == "point":
        if action == "click" and confirm_yes:
            # Tier 5 C-H5: the raw point is physical screen px;
            # Playwright's mouse is viewport CSS px, so convert
            # at this seam (pass-through, unconverted, when no
            # terms were ever measured — the pinned behaviour).
            try:
                px, py = (int(v) for v in
                          str(target or "").split(",", 1))
            except (ValueError, TypeError):
                return _fail("the raw-coordinates rung needs a "
                             "target of the form 'x,y'",
                             rule="raw-point-shape")
            converted = _physical_to_viewport(px, py)
            if not converted["ok"]:
                return _fail(converted["reason"],
                             rule="point-conversion-failed")
            point_target = target
            if converted["converted"]:
                vx, vy = converted["point"]
                point_target = "%d,%d" % (round(vx), round(vy))
            return _cdp_click_with_verify(
                point_target, "point", action=action, target=target, by=by,
                confirm=True,
                state_change=_click_is_state_change(name, text, role),
                download=_click_is_download(name, text, target),
                consequential=_click_is_consequential(name, text, target))
        return _ok({"action": action, "target": target,
                    "route": "cdp", "status": "ask",
                    "announce": RAW_COORDINATE_ANNOUNCE,
                    "report": (RAW_COORDINATE_ANNOUNCE + ": the "
                               "only coordinate is a raw screen "
                               "point - confirm before I click it: say yes to "
                               "confirm it in VYUK's window")})
    if action == "click":
        if by == "mark":
            return _fail("a grounding mark needs a fresh observation "
                         "first — click by text, by the button's "
                         "name, or by selector on the CDP route",
                         rule="cdp-mark-needs-observation")
        element = (str(target or "").strip()
                   or str(name or "").strip()
                   or str(text or "").strip())
        if by == "selector":
            click_by = "selector"
        elif by == "ocr":
            click_by = "text"
        elif by in ("dom", "uia_name"):
            if str(role or "").strip().lower() == "button":
                click_by = "role_button"
            else:
                click_by = "text"
        else:
            return _fail("unknown locator %r for a CDP click" % by,
                         rule="cdp-unknown-by")
        return _cdp_click_with_verify(
            element, click_by, action=action, target=target, by=by,
            state_change=_click_is_state_change(name, text, role),
            download=_click_is_download(name, text, target),
                consequential=_click_is_consequential(name, text, target))
    if action == "type":
        if by in ("dom", "uia_name"):
            type_by = "label"
        elif by == "selector":
            type_by = "selector"
        else:
            return _fail("a %s type has no clean mapping onto "
                         "browser_type (it types by label or "
                         "selector) — type by the field's label or "
                         "selector on the CDP route" % by,
                         rule="cdp-type-unmapped-by")
        field = (str(target or "").strip()
                 or str(name or "").strip())
        return _cdp_type_outcome(
            _cdp_type(field, text, type_by, False),
            action=action, target=target, by=by)
    if action == "press":
        return _cdp_press_outcome(
            _cdp_press(text, False),
            action=action, target=target, by=by)
    if action == "navigate":
        url = str(target or "").strip()
        if not url:
            return _fail("a navigate needs a URL to go to — "
                         "refusing without one",
                         rule="cdp-navigate-needs-url")
        return _cdp_navigate_outcome(
            _cdp_navigate(url),
            action=action, target=target, by=by)
    if action == "read":
        return _cdp_read_outcome(
            _cdp_read(target),
            action=action, target=target, by=by)
    return _fail("unknown action %r for the CDP route" % action,
                 rule="cdp-unknown-action")


# ---------------------------------------------------------------------------
# The extension act (commercial Phase 3, extension-first)
# ---------------------------------------------------------------------------

def _extension_send(command):
    """Extension act seam — the real transport via
    core/browser/extension_route.send_act_command (channel queue
    + waited-for act-result). Lazy import: the browser stack is
    only pulled in when an extension act actually runs, so
    importing this module never drags it in. Tests stub this
    seam, or the transport function itself."""
    try:
        from .browser import extension_route as _route
    except Exception:  # noqa: BLE001 — dual-import trap
        from core.browser import extension_route as _route
    return _route.send_act_command(command)


def _extension_act_result(result, *, action, target, by):
    """Translate the extension's act-result dict into the
    click_anywhere dict. A landed act carries ok True with a
    status naming what happened (clicked / typed / pressed /
    navigated / read); anything else fails with the extension's
    own words. A ``needs_permission`` answer is its own rule:
    the site has no per-site grant yet, so the act asks — in
    plain words — instead of failing as a dead route."""
    if not isinstance(result, dict):
        return _fail("the browser add-on answered oddly — nothing was done",
                     rule="extension-act-failed")
    if result.get("needs_permission"):
        host = str(result.get("needs_permission") or "").strip()
        try:
            from .browser import site_grants as _grants
        except Exception:  # noqa: BLE001 — dual-import trap
            from core.browser import site_grants as _grants
        prompt = _grants.site_grant_prompt(host or target)
        return _ok({"action": action, "target": target, "by": by,
                    "route": "extension", "status": "ask",
                    "announce": prompt,
                    "report": (prompt + " (say yes and I will ask "
                               "the browser for that site, then "
                               "try again)")})
    if not result.get("ok"):
        error = str(result.get("error") or
                    "the browser add-on refused the act")
        if error.startswith("needs-confirm:"):
            prompt = error.split(":", 1)[1].strip()
            return _ok({"action": action, "target": target, "by": by,
                        "route": "extension", "status": "ask",
                        "announce": prompt,
                        "report": (prompt + " - say yes to confirm "
                                   "it in VYUK's window")})
        return _fail(error, rule="extension-act-failed")
    status = str(result.get("status") or "").strip()
    report = str(result.get("report") or "").strip()
    if action == "click" and status == "clicked":
        clicked = {"action": action, "target": target, "by": by,
                   "route": "extension", "status": "clicked",
                   "report": report or "clicked it in your browser"}
        if result.get("download"):
            clicked["download"] = True
        return _ok(clicked)
    if action == "type" and status == "typed":
        return _ok({"action": action, "target": target, "by": by,
                    "route": "extension", "status": "typed",
                    "report": report or "typed it in your browser"})
    if action == "press" and status == "pressed":
        return _ok({"action": action, "target": target, "by": by,
                    "route": "extension", "status": "pressed",
                    "report": report or "pressed it in your browser"})
    if action == "navigate" and status == "navigated":
        return _ok({"action": action, "target": target, "by": by,
                    "route": "extension", "status": "navigated",
                    "report": report or "opened it in your browser"})
    if action == "read" and status == "read":
        return _ok({"action": action, "target": target, "by": by,
                    "route": "extension", "status": "read",
                    "report": report})
    return _fail("the browser add-on answered without a landed "
                 "status (%s) — nothing was done" % (status or "none"),
                 rule="extension-act-failed")


def _extension_scroll_descriptor(descriptor, by):
    """The pre-click scroll command for an element descriptor:
    the same locator, action "scroll". Only locator keys travel
    (ref / selector / name / role) — never the text to type, and
    never the act itself. The add-on's doScroll resolves the
    element and scrolls it into view before anything acts on
    it."""
    scroll = {"action": "scroll", "by": by}
    for key in ("ref", "selector", "name", "role"):
        if key in descriptor:
            scroll[key] = descriptor[key]
    return scroll


def _extension_scroll_first(descriptor, by, *, action, target):
    """Send the pre-act scroll for an element descriptor.
    Returns None when the element scrolled into view, or the
    result dict to return instead (a failure, or the
    needs-permission ask) when it did not. A scroll that fails
    means the element is not there to act on — the act never
    runs blind after it."""
    scroll = _extension_scroll_descriptor(descriptor, by)
    scrolled = _extension_send(scroll)
    if isinstance(scrolled, dict) and scrolled.get("needs_permission"):
        return _extension_act_result(
            scrolled, action=action, target=target, by=by)
    if not isinstance(scrolled, dict) or not scrolled.get("ok"):
        verb = "clicked" if action == "click" else "typed into"
        return _fail(str((scrolled or {}).get("error")
                         or "the browser add-on could not scroll to "
                            "it — nothing was %s" % verb),
                     rule="extension-scroll-failed")
    return None


def _extension_act(action, target, by, role, name, text, confirm):
    """The extension act (Phase 3): on a live extension route,
    click/type/press/navigate/read act at DOM level
    through the add-on instead of returning 'routed' and doing
    nothing. The element is named the way the observation named
    it — a stable ``ref`` from a fresh observation when the
    caller has one (by="ref"), a CSS selector (by="selector"),
    or the accessible name / visible text + role (dom /
    uia_name / ocr). A raw point is a PHYSICAL screen point;
    it is converted to viewport CSS px with the last-measured
    conversion terms before it is sent (Tier 5 C-H5), and the
    point payload carries its frame explicitly — the add-on
    resolves ``elementFromPoint`` in viewport CSS px, so a
    physical point sent raw would resolve the wrong element.
    The sight fallback keeps viewport conversion for the pages
    DOM access cannot reach.

    Mapping (click_anywhere `by` -> act descriptor):
    - click ref -> ref (the observation's stable element id).
    - click selector -> selector (1:1).
    - click dom / uia_name -> name + role (the observation's
      name/role for that element); ocr -> visible text.
    - click mark -> NO mapping (a grounding mark is not an
      observation ref): a clear fail, never a guess.
    - click/type/press point -> the C4 ask, mirrored from the
      sight/CDP branch: a raw point asks first; only a click
      re-issued with confirm=true acts (the add-on resolves
      the point to the element under it in the page). A
      type/press at a point keeps asking, exactly as on sight
      — it has no act of its own.
    - type dom / uia_name -> label/name; type selector ->
      selector; type ocr / mark -> a clear fail, never a
      guessed fill.
    - press needs no locator: the key in `text` maps straight
      onto the add-on's key dispatch (any non-point `by`).
    - navigate -> tabs.update(url=target): the target IS the
      URL. An empty target is a clear fail, never a call with
      an empty URL. A navigate to a site with no per-site grant
      asks first (plain words), it does not silently act.
    - read -> page text ("text") or a find for that text
      ("find"). A find with no hits is a completed read, not
      a failure.

    Confirm: only the raw point rung reads click_anywhere's
    confirm (C4) — every other rung passes the funnel's
    confirm gate first and the browser trust gates second.
    A result that did not land fails with the add-on's own
    words.

    Reliability (click-anywhere-vision): a click or type first
    sends a scroll command for the same element (scroll-into-
    view before acting — a failed scroll fails the act, it
    never acts blind), and a click then runs the verify loop
    (page-text signature before and after, one retry with a
    fresh resolution when nothing changed; the landed click
    still reports as landed, with ``effect_seen``)."""
    by = str(by or "dom").strip().lower()
    confirm_yes = str(confirm).strip().lower() in ("true", "1", "yes", "on")
    if by == "point":
        if action == "click" and confirm_yes:
            try:
                x_text, y_text = str(target or "").split(",", 1)
                px, py = int(x_text), int(y_text)
            except (ValueError, TypeError):
                return _fail("the raw-coordinates rung needs a "
                             "target of the form 'x,y'",
                             rule="raw-point-shape")
            # Tier 5 C-H5: the raw point is physical screen px;
            # the add-on resolves elementFromPoint in viewport
            # CSS px, so convert at this seam and carry the
            # frame explicitly in the payload.
            converted = _physical_to_viewport(px, py)
            if not converted["ok"]:
                return _fail(converted["reason"],
                             rule="point-conversion-failed")
            vx, vy = converted["point"]
            point = {"x": vx, "y": vy, "frame": converted["frame"]}
            return _extension_click_with_verify(
                {"action": "click", "by": "point", "point": point},
                None, action=action, target=target, by=by,
                state_change=_click_is_state_change(name, text, role),
                download=_click_is_download(name, text, target),
                consequential=_click_is_consequential(name, text, target))
        return _ok({"action": action, "target": target,
                    "route": "extension", "status": "ask",
                    "announce": RAW_COORDINATE_ANNOUNCE,
                    "report": (RAW_COORDINATE_ANNOUNCE + ": the "
                               "only coordinate is a raw screen "
                               "point - confirm before I click it: say yes to "
                               "confirm it in VYUK's window")})
    if action == "click":
        if by == "mark":
            return _fail("a grounding mark needs a fresh observation "
                         "first — click by the element's name, by "
                         "text, or by its ref on the extension route",
                         rule="extension-mark-needs-observation")
        element = (str(target or "").strip()
                   or str(name or "").strip()
                   or str(text or "").strip())
        if by == "ref":
            descriptor = {"ref": element}
        elif by == "selector":
            descriptor = {"selector": element}
        elif by in ("dom", "uia_name", "ocr"):
            descriptor = {"name": element, "role": role, "text": text}
        else:
            return _fail("unknown locator %r for an extension click" % by,
                         rule="extension-unknown-by")
        descriptor["action"] = "click"
        descriptor["by"] = by
        if confirm_yes:
            descriptor["confirmed"] = True
        # Scroll-into-view first: the element is scrolled to the
        # centre of the viewport before anything clicks it, so a
        # below-fold target is never clicked blind. A failed
        # scroll fails the click — it means the element is not
        # there to act on.
        scrolled = _extension_scroll_first(
            descriptor, by, action=action, target=target)
        if scrolled is not None:
            return scrolled
        return _extension_click_with_verify(
            descriptor, _extension_scroll_descriptor(descriptor, by),
            action=action, target=target, by=by,
            state_change=_click_is_state_change(name, text, role),
            download=_click_is_download(name, text, target),
                consequential=_click_is_consequential(name, text, target))
    if action == "type":
        if by in ("dom", "uia_name"):
            descriptor = {"name": (str(target or "").strip()
                                   or str(name or "").strip()),
                          "role": role}
        elif by == "selector":
            descriptor = {"selector": str(target or "").strip()}
        elif by == "ref":
            descriptor = {"ref": str(target or "").strip()}
        else:
            return _fail("a %s type has no clean mapping onto "
                         "the add-on (it types by name or "
                         "selector) — type by the field's name or "
                         "selector on the extension route" % by,
                         rule="extension-type-unmapped-by")
        descriptor["action"] = "type"
        descriptor["by"] = by
        # Scroll-into-view first, same as a click: a below-fold
        # field is scrolled to the centre before typing into it.
        scrolled = _extension_scroll_first(
            descriptor, by, action=action, target=target)
        if scrolled is not None:
            return scrolled
        descriptor["text"] = text
        return _extension_act_result(
            _extension_send(descriptor),
            action=action, target=target, by=by)
    if action == "press":
        return _extension_act_result(
            _extension_send({"action": "press", "key": text, "by": by}),
            action=action, target=target, by=by)
    if action == "navigate":
        url = str(target or "").strip()
        if not url:
            return _fail("a navigate needs a URL to go to — "
                         "refusing without one",
                         rule="extension-navigate-needs-url")
        try:
            from . import browser_scope as _scope
        except Exception:  # noqa: BLE001 — dual-import trap
            from core import browser_scope as _scope
        host = _scope.host_of(url)
        # Tier 5 C-M12: a "detection-only" host (e.g.
        # gymkhana.iitb.ac.in) may not be navigated to under plan
        # cover — ask, exactly as for an unlisted host.
        if host and not _scope.site_allowed_for_navigation(host):
            try:
                from .browser import site_grants as _grants
            except Exception:  # noqa: BLE001 — dual-import trap
                from core.browser import site_grants as _grants
            prompt = _grants.site_grant_prompt(host)
            return _ok({"action": action, "target": target, "by": by,
                        "route": "extension", "status": "ask",
                        "announce": prompt,
                        "report": (prompt + " (say yes and I will "
                                   "ask the browser for that site, "
                                   "then open the page)")})
        return _extension_act_result(
            _extension_send({"action": "navigate", "url": url, "by": by}),
            action=action, target=target, by=by)
    if action == "read":
        return _extension_act_result(
            _extension_send({"action": "read", "query": target, "by": by}),
            action=action, target=target, by=by)
    return _fail("unknown action %r for the extension route" % action,
                 rule="extension-unknown-action")


# ---------------------------------------------------------------------------
# Click reliability (2026-12-03, click-anywhere-vision branch)
#
# Four pieces, all on the existing seams — nothing here invents a
# new transport, a new route, or a new tool parameter:
#
# 1. Per-monitor DPI (``resolve_click_point``): every visible
#    click resolves its point to physical pixels through the
#    CURRENT monitor table (core/desktop/monitors.py) before the
#    cursor moves. The module's own rules apply: a point outside
#    every monitor refuses, a monitor whose scale cannot be read
#    refuses, and a point is never silently moved onto another
#    monitor. Norm1000 coordinates are virtual-desktop space
#    (the virtual frame IS physical pixels under per-monitor DPI
#    awareness), so the norm1000 mapping is not multiplied by
#    scale — scale enters only as the readability gate and in
#    logical_to_physical, exactly as monitors.py states.
# 2. Bring-to-front (``bring_window_at_point_to_front``): the
#    topmost window containing the click point is activated
#    before the click lands, so a click never lands on the window
#    covering the target. Unavailable off Windows — the caller
#    proceeds and the click fails honestly downstream, as before.
# 3. Verify-once (``_extension_click_with_verify`` /
#    ``_cdp_click_with_verify`` / ``_visible_click_with_verify``):
#    after a click, re-check the result (page text for browser
#    routes, foreground window for desktop) and retry ONCE with a
#    fresh resolution when nothing visibly changed. A landed
#    click is never re-reported as a failure — the result carries
#    ``effect_seen`` (True / False / None-when-unknown) and the
#    report says so in plain words.
# 4. Vision grounding (``vision_ground_pick``): the pickers'
#    last rung — a screenshot through Gemini, only when signed
#    in (see the function: the sign-in gate runs BEFORE any
#    capture, so a signed-out run takes and sends no screenshot
#    at all). On-device detection always runs first.
# ---------------------------------------------------------------------------

# A tie at the top of the ladder: candidates this close in
# confidence have no clear winner, so the ladder asks.
_TIE_CONF_EPSILON = 0.05

# Vision grounding: the flash-tier model with vision, called over
# the existing free-tier Gemini OAuth (Bearer token, stdlib
# urllib) — never an API key, never a paid call.
_VISION_MODEL = "gemini-2.0-flash"
_VISION_MAX_DIM = 1024
_VISION_TIMEOUT_S = 30.0
_VISION_MAX_BODY_BYTES = 1 * 1024 * 1024


def _default_monitor_table():
    """The current monitor table via core/desktop/monitors.py, or
    ([], note) when it cannot be read. Never raises — a missing
    table means the point passes through unvalidated, and the
    click fails honestly downstream."""
    try:
        from .desktop import monitors as _mon
    except Exception:  # noqa: BLE001 — dual-import trap
        try:
            from core.desktop import monitors as _mon
        except Exception:  # noqa: BLE001 — no engine: empty table
            return [], "no monitor table"
    try:
        return _mon.read_table()
    except Exception:  # noqa: BLE001 — read_table never raises, but
        return [], "monitor table unreadable"


def _monitor_id(mon):
    """The identity of a monitor-table entry: device name, never
    the transient index alone."""
    if not isinstance(mon, dict):
        return "?"
    return str(mon.get("monitor_id") or mon.get("device")
               or ("monitor %s" % mon.get("index", "?")))


def _scale_readable(mon):
    """True when a monitor's scale can be read (both axes
    positive numbers). Mirrors monitors._scale_pair's read: a
    missing scale_x falls back to "scale", an explicit None
    stays unreadable."""
    if not isinstance(mon, dict):
        return False
    sx = _finite_coord(mon.get("scale_x", mon.get("scale")))
    sy = _finite_coord(mon.get("scale_y", mon.get("scale")))
    return sx is not None and sy is not None \
        and 0.1 <= sx <= 10 and 0.1 <= sy <= 10


def _validate_physical(px, py, table):
    """A physical point against the current table: the containing
    monitor's bounds (monitors.validate_on_monitor) AND its
    scale readability gate. Returns {"ok", "point", "monitor"}
    or {"ok": False, "reason"}. A point outside every monitor
    refuses — it is never moved onto another monitor."""
    pair = _coord_pair(px, py)
    if pair is None:
        return {"ok": False,
                "reason": "the point is not a coordinate pair"}
    px, py = pair
    for mon in table:
        try:
            from .desktop import monitors as _mon
        except Exception:  # noqa: BLE001 — dual-import trap
            from core.desktop import monitors as _mon
        ok, refusal = _mon.validate_on_monitor(px, py, mon)
        if not ok:
            continue
        if not _scale_readable(mon):
            return {"ok": False,
                    "reason": ("monitor %s has an unreadable scale, "
                               "so the click refuses rather than "
                               "risking a scaled-wrong click"
                               % _monitor_id(mon))}
        return {"ok": True, "point": (px, py),
                "monitor": _monitor_id(mon)}
    return {"ok": False,
            "reason": ("point (%d, %d) is outside every monitor — "
                       "refusing rather than clicking blind"
                       % (px, py))}


def _physical_to_viewport(x, y, conversion=None):
    """Convert a physical screen point to viewport CSS px (Tier 5
    C-H5): the inverse of the viewport->screen formula in
    ``core/browser/viewport_convert.py`` —

        dom_x = (screen_x - client_left
                 - left_border_css * s_window) / dpr_page
        dom_y = (screen_y - client_top
                 - top_chrome_css * s_window) / dpr_page

    (DPR_el is dpr_page itself: DPR_el = S_el * Z with
    Z = dpr_page / s_window, and S_el is s_window here; iframe
    offsets are 0 — this converts for the top frame only.)
    ``conversion`` is the last-measured terms when omitted
    (``browser_observe`` records them). Returns
    ``{"ok": True, "point": (vx, vy), "converted": bool,
    "frame": "viewport"|"physical"}``. With NO terms measured,
    the point passes through unconverted (``converted`` False,
    frame "physical") — the pinned CDP/extension point tests
    run with no terms, and refusing there would break a flow
    that has no better answer on a term-less machine; the
    frame tag makes the fallback explicit instead of silent.
    With terms that are present but unreadable/invalid, the
    conversion refuses (a wrong conversion is worse than none)."""
    pair = _coord_pair(x, y)
    if pair is None:
        return {"ok": False,
                "reason": "the point is not a coordinate pair"}
    if conversion is not None and not isinstance(conversion, dict):
        return {"ok": False,
                "reason": ("viewport conversion terms are unreadable "
                           "— re-observe before clicking a point")}
    terms = dict(conversion) if conversion is not None \
        else get_last_conversion_terms()
    if not terms:
        return {"ok": True, "point": pair,
                "converted": False, "frame": "physical",
                "note": ("no viewport conversion terms measured — "
                         "point passes through unconverted; "
                         "re-observe to measure them")}
    client_rect = terms.get("client_rect") or (0, 0, 0, 0)
    try:
        left = _finite_coord(client_rect[0])
        top = _finite_coord(client_rect[1])
    except (TypeError, IndexError, KeyError):
        left = top = None
    dpr_raw = terms.get("dpr_page")
    if dpr_raw is None:
        dpr_raw = terms.get("dpr")
    if dpr_raw is None:
        dpr_raw = 1.0
    s_raw = terms.get("s_window")
    if s_raw is None:
        s_raw = 1.0
    dpr = _finite_coord(dpr_raw)
    s_window = _finite_coord(s_raw)
    left_border = _finite_coord(terms.get("left_border_css") or 0.0)
    top_chrome = _finite_coord(terms.get("top_chrome_css") or 0.0)
    if None in (left, top, dpr, s_window, left_border, top_chrome):
        return {"ok": False,
                "reason": ("viewport conversion terms are unreadable "
                           "— re-observe before clicking a point")}
    if not 0.1 <= dpr <= 10 or not 0.1 <= s_window <= 10:
        return {"ok": False,
                "reason": ("viewport conversion terms are invalid "
                           "(scale out of range) — re-observe before "
                           "clicking a point")}
    vx = (pair[0] - left - left_border * s_window) / dpr
    vy = (pair[1] - top - top_chrome * s_window) / dpr
    if not (math.isfinite(vx) and math.isfinite(vy)):
        return {"ok": False,
                "reason": ("viewport conversion produced no usable "
                           "point — re-observe before clicking")}
    return {"ok": True, "point": (vx, vy), "converted": True,
            "frame": "viewport"}


# Toggle / state-change clicks (Tier 5 C-M1): controls whose
# legitimate effect is invisible — a checkbox, a Like/Follow,
# a play/pause button. Retrying one on "nothing visibly
# changed" UNDOES the first click, so the verify loop never
# retries them; it reports effect_seen False after the first
# click instead. Deliberately narrow: "Save"/submit/pay stay
# in the retry loop — their effect should be visible, and the
# retry behaviour for them is pinned by existing tests.
_TOGGLE_ROLES = ("checkbox", "radio", "switch")
_TOGGLE_WORDS = ("like", "unlike", "follow", "unfollow", "star",
                 "unstar", "subscribe", "unsubscribe", "play",
                 "pause", "mute", "unmute", "toggle", "check",
                 "uncheck", "enable", "disable")


def _click_is_state_change(name="", text="", role=""):
    """True when a click toggles state with no visible page
    change (a toggle-role control, or a toggle word in its
    name/text)."""
    if str(role or "").strip().lower() in _TOGGLE_ROLES:
        return True
    hay = " ".join(str(v or "") for v in (name, text))
    return bool(re.search(
        r"\b(" + "|".join(_TOGGLE_WORDS) + r")\b", hay, re.IGNORECASE))


_DOWNLOAD_EXTS = (".exe", ".msi", ".dmg", ".pkg", ".zip", ".tgz",
                  ".gz", ".pdf", ".apk", ".whl", ".iso", ".rar",
                  ".7z", ".doc", ".docx", ".xls", ".xlsx", ".ppt",
                  ".pptx", ".mp3", ".mp4", ".mov")


def _click_is_consequential(name="", text="", target=""):
    hay = " ".join(str(v or "") for v in (name, text, target))
    try:
        from .desktop.browser_gates import _dangerous_text
    except Exception:
        try:
            from core.desktop.browser_gates import _dangerous_text
        except Exception:
            return True
    return _dangerous_text(hay)


def _click_is_download(name="", text="", target=""):
    hay = " ".join(str(v or "") for v in (name, text, target))
    if re.search(r"\bdownload\b", hay, re.IGNORECASE):
        return True
    lowered = hay.lower()
    return any(re.search(re.escape(ext) + r"(?![a-z0-9])", lowered)
               for ext in _DOWNLOAD_EXTS)


def _downloads_dir():
    if sys.platform.startswith("win"):
        base = os.environ.get("USERPROFILE", "")
        if base:
            return Path(base) / "Downloads"
    return Path.home() / "Downloads"


def _downloads_snapshot(directory):
    try:
        entries = {}
        for entry in Path(directory).iterdir():
            try:
                stat = entry.stat()
                entries[entry.name] = (stat.st_size, stat.st_mtime_ns)
            except OSError:
                continue
        return entries
    except OSError:
        return None


def _downloads_new_files(before, after):
    if not isinstance(before, dict) or not isinstance(after, dict):
        return []
    return sorted(
        name for name, sig in after.items()
        if name not in before or before[name] != sig)


_PARTIAL_DOWNLOAD_SUFFIXES = (
    ".crdownload", ".part", ".partial", ".download", ".tmp")


def _is_partial_download(name):
    return str(name or "").lower().endswith(
        _PARTIAL_DOWNLOAD_SUFFIXES)


def _downloads_wait_for_new(before, directory, timeout_s=2.0):
    if isinstance(timeout_s, bool) \
            or not isinstance(timeout_s, (int, float)) \
            or timeout_s != timeout_s \
            or timeout_s in (float("inf"), float("-inf")) \
            or timeout_s < 0 or timeout_s > 30:
        timeout_s = 2.0
    deadline = time.monotonic() + timeout_s
    while True:
        new = _downloads_new_files(
            before, _downloads_snapshot(directory))
        complete = [n for n in new if not _is_partial_download(n)]
        if complete:
            return complete
        if time.monotonic() >= deadline:
            return new
        time.sleep(0.25)


def _download_outcome(result, before, directory):
    if not isinstance(result, dict):
        result = {"report": "clicked it"}
    if not isinstance(result.get("report"), str) \
            or not result.get("report"):
        result["report"] = "clicked it"
    new = _downloads_wait_for_new(before, directory)
    complete = [n for n in new if not _is_partial_download(n)]
    if complete:
        result["effect_seen"] = True
        result["download"] = True
        result["downloaded_file"] = complete[0]
        result["report"] = (
            (result.get("report") or "clicked it")
            + " — the download finished: "
            + _clean_echo(complete[0], 120))
        return result
    if new:
        result["effect_seen"] = True
        result["download"] = True
        result["download_partial"] = new[0]
        result["report"] = (
            (result.get("report") or "clicked it")
            + " — the download started but has not finished "
              "yet (" + _clean_echo(new[0], 120)
              + " is still downloading), so "
              "the file is not ready to use")
        return result
    result["effect_seen"] = None
    result["download"] = True
    result["report"] = (
        (result.get("report") or "clicked it")
        + " — the page looks unchanged, which is expected for "
          "a download; the file should appear in your Downloads "
          "folder")
    return result


def resolve_click_point(x, y, *, space="physical", table_fn=None):
    """Resolve a click point to physical screen pixels.

    ``space`` names the frame the point arrives in:
    - "physical": already physical pixels — validated against
      the current monitor table (bounds + scale gate).
    - "logical": the containing monitor's logical frame —
      converted with that monitor's scale
      (monitors.logical_to_physical).
    - "norm1000": 0..1000 over the virtual desktop — mapped
      through the virtual bounds (the virtual frame IS physical
      pixels, so no scale multiplication; the containing
      monitor's scale gate still applies).

    Returns {"ok": True, "point": (px, py), "monitor": id-or-None}
    or {"ok": False, "reason": ...}. With no readable monitor
    table (Linux, offscreen runs) the point passes through
    unvalidated with a note — refusing there would turn every
    non-Windows run into a DPI refusal instead of the real
    reason, and the click still fails honestly downstream.
    """
    pair = _coord_pair(x, y)
    if pair is None:
        return {"ok": False,
                "reason": "the point is not a coordinate pair"}
    x, y = pair
    if space not in ("physical", "logical", "norm1000"):
        return {"ok": False,
                "reason": ("the point's coordinate space %r is not "
                           "one I can place — refusing rather than "
                           "treating it as physical pixels"
                           % _clean_echo(space, 40))}
    if table_fn is None:
        table, _note = _default_monitor_table()
    else:
        try:
            table, _note = table_fn()
        except Exception:  # noqa: BLE001 — unreadable: unvalidated
            table = []
        if not isinstance(table, (list, tuple)):
            table = []
    if not table:
        return {"ok": True, "point": (x, y), "monitor": None,
                "note": "no monitor table — point unvalidated"}
    if space == "norm1000":
        try:
            from .desktop import monitors as _mon
        except Exception:  # noqa: BLE001 — dual-import trap
            from core.desktop import monitors as _mon
        vbounds = _mon.virtual_bounds(table)
        if vbounds is None:
            return {"ok": False,
                    "reason": ("the virtual desktop bounds could not "
                               "be read, so a 0–1000 point cannot be "
                               "placed")}
        if not (0 <= x <= 1000 and 0 <= y <= 1000):
            return {"ok": False,
                    "reason": ("the 0-1000 point (%d, %d) is outside "
                               "that frame — refusing rather than "
                               "clamping it onto a screen edge"
                               % (x, y))}
        left, top, right, bottom = vbounds
        w = max(1, right - left + 1)
        h = max(1, bottom - top + 1)
        fx = float(x) / 1000.0
        fy = float(y) / 1000.0
        px = left + round(fx * (w - 1))
        py = top + round(fy * (h - 1))
        return _validate_physical(px, py, table)
    if space == "logical":
        try:
            from .desktop import monitors as _mon
        except Exception:  # noqa: BLE001 — dual-import trap
            from core.desktop import monitors as _mon
        for mon in table:
            if not _scale_readable(mon):
                continue  # logical points cannot sit on this monitor
            try:
                sx = float(mon.get("scale_x", mon.get("scale")))
                sy = float(mon.get("scale_y", mon.get("scale")))
                left = int(mon["left"])
                top = int(mon["top"])
                right = left + round(int(mon["width"]) / sx)
                bottom = top + round(int(mon["height"]) / sy)
            except (KeyError, TypeError, ValueError):
                continue
            if left <= x < right and top <= y < bottom:
                point, refusal = _mon.logical_to_physical(x, y, mon)
                if point is None:
                    return {"ok": False, "reason": refusal}
                return _validate_physical(point[0], point[1], table)
        return {"ok": False,
                "reason": ("logical point (%d, %d) is on no monitor "
                           "— refusing rather than clicking blind"
                           % (x, y))}
    return _validate_physical(x, y, table)


def _darwin_backend():
    """The serving platform backend when it is the macOS one (a
    real Mac, or VYUK_PLATFORM=darwin under test), else None.
    Never raises — a missing backend is 'no Mac engine', not an
    error."""
    try:
        from .platform import get_backend as _get_backend
    except Exception:  # noqa: BLE001 — dual-import trap
        try:
            from core.platform import get_backend as _get_backend
        except Exception:  # noqa: BLE001 — no backend here
            return None
    try:
        backend = _get_backend()
    except Exception:  # noqa: BLE001 — seam failure: no backend
        return None
    if backend is None or getattr(backend, "name", "") != "darwin":
        return None
    return backend


def _mac_list_windows():
    """The Mac window list for bring-to-front: [{handle, title,
    left, top, width, height}] from the platform backend's
    enum_window_rects (CG window numbers as handles, rects in
    true pixels, frontmost first). Returns the {"ok",
    "windows", "reason"} shape pywinctl_wrapper.list_windows
    returns, so bring_window_at_point_to_front reads it the
    same way on both platforms. Never raises."""
    backend = _darwin_backend()
    if backend is None:
        return {"ok": False, "windows": [],
                "reason": "no platform backend on this machine"}
    try:
        rects = backend.enum_window_rects()
    except Exception as exc:  # noqa: BLE001 — list failure: no list
        return {"ok": False, "windows": [],
                "reason": ("the window list could not be read (%s)"
                           % exc)}
    if rects is None:
        return {"ok": False, "windows": [],
                "reason": ("the window list is not available on "
                           "this system")}
    windows = []
    for row in rects or []:
        try:
            hwnd, title, left, top, right, bottom = row
            windows.append({
                "handle": hwnd, "title": title,
                "left": int(left), "top": int(top),
                "width": int(right) - int(left),
                "height": int(bottom) - int(top),
            })
        except (TypeError, ValueError):
            continue
    return {"ok": True, "windows": windows, "reason": ""}


def _mac_focus_window(handle):
    """Focus a Mac window by CG window number: re-list rects,
    find the handle, focus by title through the backend's
    window_control (which verifies by reading the foreground
    back), and return the {"ok", "reason"} shape
    pywinctl_wrapper.focus returns. A window that died between
    list and focus is a named failure, never a focus at a stale
    handle. Never raises."""
    backend = _darwin_backend()
    if backend is None:
        return {"ok": False,
                "reason": "no platform backend on this machine"}
    try:
        rects = backend.enum_window_rects()
    except Exception as exc:  # noqa: BLE001 — list failure: no focus
        return {"ok": False,
                "reason": ("the window list could not be read (%s)"
                           % exc)}
    title = None
    for row in rects or []:
        try:
            if int(row[0]) == int(handle):
                title = row[1]
                break
        except (TypeError, ValueError, IndexError):
            continue
    if title is None:
        return {"ok": False,
                "reason": ("window_disappeared: the window no "
                           "longer exists")}
    try:
        receipt = backend.window_control("focus", title)
    except Exception as exc:  # noqa: BLE001 — focus failure: no click
        return {"ok": False,
                "reason": ("the window could not be brought forward "
                           "(%s)" % exc)}
    if isinstance(receipt, str) and receipt.startswith("Focused window:"):
        return {"ok": True, "reason": ""}
    return {"ok": False,
            "reason": str(receipt or "the window did not come forward")}


def bring_window_at_point_to_front(x, y, *, list_fn=None, focus_fn=None):
    """Bring the topmost window containing (x, y) to the front,
    before a visible click lands. The window list is
    topmost-first, so the first containing window is the one the
    user sees; its handle is activated and the activation is
    read back (pywinctl_wrapper.focus refuses when Windows
    refuses the activation; on Mac the backend's window_control
    verifies the same way).

    Returns (attempted, ok, detail). ``attempted`` is False when
    no window engine is available (Linux, offscreen) or no
    window contains the point — the caller proceeds and the
    click fails honestly downstream, exactly as before. When
    attempted and not ok, the caller must NOT click: the target
    is covered and the click would land on the wrong window.
    """
    if list_fn is None:
        if _darwin_backend() is not None:
            list_fn = _mac_list_windows
        else:
            try:
                from .desktop.pywinctl_wrapper import (
                    list_windows as _list)
            except Exception:  # noqa: BLE001 — dual-import trap
                try:
                    from core.desktop.pywinctl_wrapper import (
                        list_windows as _list)
                except Exception:  # noqa: BLE001 — no engine here
                    return False, False, {
                        "reason": "no window engine on this machine"}
            list_fn = _list
    try:
        listed = list_fn()
    except Exception as exc:  # noqa: BLE001 — list failure: skip
        return False, False, {
            "reason": "the window list could not be read (%s)" % exc}
    if not isinstance(listed, dict) or not listed.get("ok"):
        return False, False, {
            "reason": str((listed or {}).get("reason")
                          or "the window list could not be read")}
    target = None
    for win in listed.get("windows") or []:
        if not isinstance(win, dict):
            continue
        try:
            left = int(win["left"])
            top = int(win["top"])
            right = left + int(win["width"])
            bottom = top + int(win["height"])
        except (KeyError, TypeError, ValueError):
            continue
        if left <= int(x) < right and top <= int(y) < bottom:
            target = win
            break
    if target is None:
        return False, True, {
            "reason": "no window contains the point — nothing to "
                      "bring forward"}
    if focus_fn is None:
        if _darwin_backend() is not None:
            focus_fn = _mac_focus_window
        else:
            try:
                from .desktop.pywinctl_wrapper import focus as _focus
            except Exception:  # noqa: BLE001 — dual-import trap
                try:
                    from core.desktop.pywinctl_wrapper import (
                        focus as _focus)
                except Exception:  # noqa: BLE001 — no engine here
                    return False, False, {
                        "reason": "no window engine on this machine"}
            focus_fn = _focus
    try:
        focused = focus_fn(target["handle"])
    except Exception as exc:  # noqa: BLE001 — focus failure: no click
        return True, False, {
            "reason": "the window could not be brought forward "
                      "(%s)" % exc}
    if not isinstance(focused, dict) or not focused.get("ok"):
        return True, False, {
            "reason": str((focused or {}).get("reason")
                          or "the window did not come forward")}
    return True, True, {"window": target.get("title"),
                        "handle": target.get("handle")}


def _foreground_title(*, title_fn=None):
    """The current foreground window title, or None when it
    cannot be read (off Windows, no probe). Never raises — the
    verify loop treats None as "unknown", never as a change."""
    if title_fn is None:
        try:
            from .desktop.uia_discover import (
                foreground_title as _fg)
        except Exception:  # noqa: BLE001 — dual-import trap
            try:
                from core.desktop.uia_discover import (
                    foreground_title as _fg)
            except Exception:  # noqa: BLE001 — no probe here
                return None
        title_fn = _fg
    try:
        return title_fn()
    except Exception:  # noqa: BLE001 — unreadable: unknown
        return None


def _titles_differ(before, after):
    """The foreground-title probe, tri-state: True when the
    window changed, False when it provably did not, None when
    either side could not be read. A None is "could not tell",
    never evidence of a change or of none."""
    if before is None or after is None:
        return None
    return str(before) != str(after)


def _page_text_signature(read_fn):
    """sha256 of the page text a zero-arg read function returns,
    or None when the read fails. The signature is the verify
    loop's cheap "did the page change" probe — the text itself
    is hashed and discarded, never stored or reported."""
    import hashlib

    try:
        text = read_fn()
    except Exception:  # noqa: BLE001 — unreadable: unknown
        return None
    if not isinstance(text, str):
        return None
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _extension_page_signature():
    """The current page-text signature over the extension route
    (a plain ``read`` with no query). None when the add-on does
    not answer."""
    def _read():
        result = _extension_send({"action": "read", "query": "",
                                  "by": "dom"})
        if not isinstance(result, dict) \
                or result.get("ok") is not True:
            raise RuntimeError(str((result or {}).get("error")
                                   or "the read failed"))
        report = result.get("report")
        if not isinstance(report, str):
            raise RuntimeError("the read returned no page text")
        return report

    return _page_text_signature(_read)


def _cdp_page_signature():
    """The current page-text signature over the CDP route
    (browser_read "text"). None when the read fails — and a
    read that returns a known failure shape is a failed read,
    not page text: hashing the no-session diagnostic would
    make every no-browser run look "unchanged" and retry a
    landed click for nothing (the same failure shapes
    ``_cdp_read_outcome`` already recognises). The attach
    bootstrap note is stripped before hashing, so the first
    read attaching does not fake a page change."""
    def _read():
        text = _strip_bootstrap_note(_cdp_result_text(_cdp_read("")))
        body = text.strip()
        if (body.startswith("Browser action failed")
                or body.startswith(
                    "No controllable browser session is active.")):
            raise RuntimeError("the page could not be read")
        return text

    return _page_text_signature(_read)


def _extension_click_with_verify(descriptor, scroll_descriptor, *,
                                 action, target, by, state_change=False,
                                 download=False, downloads_dir=None,
                                 consequential=False):
    """An extension click with the verify loop: click, then check
    the page text changed. When the page provably did not change,
    retry ONCE with a fresh scroll + fresh live resolution (the
    add-on re-resolves the element at click time, so a moved
    element gets its new position — the adjustment is a fresh
    resolution, never a blind coordinate nudge). A landed click
    is never re-reported as a failure: the result carries
    ``effect_seen`` (True / False / None-when-unknown) and the
    report says so in plain words when nothing visibly changed.
    Tier 5 C-M1: a toggle/state-change click (``state_change``)
    is NEVER retried — a second click would undo the first —
    so it reports effect_seen False after the first click.
    A download click is never retried either — a second click
    would start the download twice — and the Downloads folder
    is checked for the new file instead, so the download is
    tracked rather than reported as no effect.
    """
    before = _extension_page_signature()
    downloads_before = _downloads_snapshot(
        downloads_dir or _downloads_dir())
    result = _extension_act_result(
        _extension_send(descriptor), action=action, target=target, by=by)
    if not result.get("ok") or result.get("status") != "clicked":
        return result
    if result.get("download"):
        download = True
    after = _extension_page_signature()
    if before is None or after is None:
        if download:
            return _download_outcome(
                result, downloads_before,
                downloads_dir or _downloads_dir())
        result["effect_seen"] = None
        return result
    if after != before:
        result["effect_seen"] = True
        return result
    if state_change:
        result["effect_seen"] = False
        result["report"] = (
            (result.get("report") or "clicked it in your browser")
            + " — the page looks unchanged, which is expected "
              "for a toggle/state-change control, so it was not "
              "clicked again")
        return result
    if download:
        return _download_outcome(
            result, downloads_before, downloads_dir or _downloads_dir())
    if consequential:
        result["effect_seen"] = False
        result["report"] = (
            (result.get("report") or "clicked it")
            + " — the page looks unchanged, but that click was "
              "consequential, so it was not clicked again; a "
              "second click could repeat the action")
        return result
    if scroll_descriptor is not None:
        _extension_send(scroll_descriptor)
    retry = _extension_act_result(
        _extension_send(descriptor), action=action, target=target, by=by)
    if not retry.get("ok") or retry.get("status") != "clicked":
        retry["effect_seen"] = False
        return retry
    after2 = _extension_page_signature()
    if after2 is None:
        retry["effect_seen"] = None
        return retry
    retry["effect_seen"] = after2 != before
    if not retry["effect_seen"]:
        if retry.get("download"):
            return _download_outcome(
                retry, downloads_before,
                downloads_dir or _downloads_dir())
        retry["report"] = (
            (retry.get("report") or "clicked it in your browser")
            + " — but the page looks unchanged after two tries, "
              "so say the word if that wasn't it")
    return retry


def _cdp_click_with_verify(element, click_by, *, action, target, by,
                           confirm=False, state_change=False,
                           download=False, downloads_dir=None,
                           consequential=False):
    """A CDP click with the verify loop, same shape as the
    extension one: page-text signature before and after, one
    retry with a fresh resolution when nothing changed, and the
    landed click is never re-reported as a failure (see
    ``effect_seen``). Tier 5 C-M1: a toggle/state-change click
    is never retried — the second click would undo the first.
    A download click is never retried either — a second click
    would start the download twice — and the Downloads folder
    is checked for the new file instead."""
    before = _cdp_page_signature()
    downloads_before = _downloads_snapshot(
        downloads_dir or _downloads_dir())
    result = _cdp_click_outcome(
        _cdp_click(element, click_by, bool(confirm)),
        action=action, target=target, by=by)
    if not result.get("ok") or result.get("status") != "clicked":
        return result
    after = _cdp_page_signature()
    if before is None or after is None:
        if download:
            return _download_outcome(
                result, downloads_before,
                downloads_dir or _downloads_dir())
        result["effect_seen"] = None
        return result
    if after != before:
        result["effect_seen"] = True
        return result
    if state_change:
        result["effect_seen"] = False
        result["report"] = (
            (result.get("report") or "clicked it")
            + " — the page looks unchanged, which is expected "
              "for a toggle/state-change control, so it was not "
              "clicked again")
        return result
    if download:
        return _download_outcome(
            result, downloads_before, downloads_dir or _downloads_dir())
    if consequential:
        result["effect_seen"] = False
        result["report"] = (
            (result.get("report") or "clicked it")
            + " — the page looks unchanged, but that click was "
              "consequential, so it was not clicked again; a "
              "second click could repeat the action")
        return result
    retry = _cdp_click_outcome(
        _cdp_click(element, click_by, bool(confirm)),
        action=action, target=target, by=by)
    if not retry.get("ok") or retry.get("status") != "clicked":
        retry["effect_seen"] = False
        return retry
    after2 = _cdp_page_signature()
    if after2 is None:
        retry["effect_seen"] = None
        return retry
    retry["effect_seen"] = after2 != before
    if not retry["effect_seen"]:
        retry["report"] = (
            (retry.get("report") or "clicked it")
            + " — but the page looks unchanged after two tries, "
              "so say the word if that wasn't it")
    return retry


_VERIFY_REGION_HALF_W = 80
_VERIFY_REGION_HALF_H = 60


def _verify_region_hash(x, y):
    """sha256 of a small region around (x, y), or None when the
    region cannot be grabbed. Phase 10a (D6): the
    predicted-changed rect for a visible click — a cheap pixel
    read of what the click should have changed, not the whole
    screen. The frame is downsampled 8x before hashing, so the
    hash answers "did this area change" without retaining
    pixels. None is never evidence either way — the caller
    falls back to the title check exactly as before."""
    pair = _coord_pair(x, y)
    if pair is None or abs(pair[0]) > 100000 \
            or abs(pair[1]) > 100000:
        return None
    x, y = pair
    try:
        from .desktop import screen_capture as _sc
        import hashlib

        frame = _sc.grab_virtual(bbox=(
            x - _VERIFY_REGION_HALF_W, y - _VERIFY_REGION_HALF_H,
            x + _VERIFY_REGION_HALF_W, y + _VERIFY_REGION_HALF_H))
    except Exception:  # noqa: BLE001 — an ungrabbable region
        return None  # is "unknown", never a failure
    if not isinstance(frame, dict) or frame.get("ok") is not True:
        return None
    try:
        arr = frame.get("frame")
        if arr is None:
            return None
        return hashlib.sha256(arr[::8, ::8].tobytes()).hexdigest()
    except Exception:  # noqa: BLE001 — an unhashable frame
        return None


def _visible_click_with_verify(x, y, *, route, target, download=False,
                               downloads_dir=None, consequential=False,
                               state_change=False):
    """The sight/desktop visible click with the reliability
    loop, in order: DPI-resolve the point, bring its window
    forward, click, check the foreground window changed, retry
    once on no change (foreground re-asserted, same point).
    Returns a click_anywhere result dict. A landed click is
    never re-reported as a failure — when the window provably
    did not change, the result stays ok with ``effect_seen``
    False and the report says so. The foreground-title probe
    detects window/focus changes, not in-window changes: a
    click that acts inside the same window reads as no change
    even when it worked, and the report says "looks unchanged",
    never "did not work".

    Phase 10a (D6): the title check stays as the cheap
    pre-check, but a title that did not change (or could not
    be read) no longer ends the story — the predicted-changed
    rect around the click point is hashed before the click
    and re-hashed after it. A changed rect is evidence the
    click had an in-window effect (reported as exactly that —
    "the area around the click changed", never "the click
    worked"), and it skips the retry click a successful
    in-window click must not receive twice."""
    resolved = resolve_click_point(x, y, space="physical")
    if not resolved["ok"]:
        return _fail(resolved["reason"],
                     rule="point-outside-monitors")
    px, py = resolved["point"]
    attempted, brought, detail = bring_window_at_point_to_front(px, py)
    if attempted and not brought:
        return _fail(detail.get("reason",
                                "the window could not be brought "
                                "forward"),
                     rule="bring-to-front-failed")
    before = _foreground_title()
    before_hash = _verify_region_hash(px, py)
    downloads_before = _downloads_snapshot(
        downloads_dir or _downloads_dir())
    ok, click_detail = visible_click(px, py)
    if not ok:
        return _fail(click_detail.get("reason",
                                      "the visible click failed"),
                     rule="visible-click-failed")
    report = ("clicked the raw point (%d, %d) visibly via the %s "
              "route" % (px, py, route))
    after = _foreground_title()
    effect = _titles_differ(before, after)
    if effect is True:
        return _ok({"action": "click", "target": target,
                    "route": route, "status": "clicked",
                    "point": (px, py), "effect_seen": effect,
                    "report": report})
    if effect is None and before_hash is not None:
        # Title unreadable: the pixel rect is the only evidence.
        after_hash = _verify_region_hash(px, py)
        if after_hash is not None and after_hash != before_hash:
            return _ok({"action": "click", "target": target,
                        "route": route, "status": "clicked",
                        "point": (px, py), "effect_seen": True,
                        "report": (report + " — the area around "
                                   "the click changed")})
        return _ok({"action": "click", "target": target,
                    "route": route, "status": "clicked",
                    "point": (px, py), "effect_seen": effect,
                    "report": report})
    if effect is None:
        return _ok({"action": "click", "target": target,
                    "route": route, "status": "clicked",
                    "point": (px, py), "effect_seen": effect,
                    "report": report})
    # Title unchanged: check the predicted rect before
    # retrying — a changed rect means the click already had
    # its in-window effect, and a second click would be a
    # double action, not a verification.
    if before_hash is not None:
        after_hash = _verify_region_hash(px, py)
        if after_hash is not None and after_hash != before_hash:
            return _ok({"action": "click", "target": target,
                        "route": route, "status": "clicked",
                        "point": (px, py), "effect_seen": True,
                        "report": (report + " — the area around "
                                   "the click changed")})
    if download:
        outcome = {"action": "click", "target": target,
                   "route": route, "status": "clicked",
                   "point": (px, py), "report": report}
        return _ok(_download_outcome(
            outcome, downloads_before, downloads_dir or _downloads_dir()))
    if state_change:
        return _ok({"action": "click", "target": target,
                    "route": route, "status": "clicked",
                    "point": (px, py), "effect_seen": False,
                    "report": (report + " - nothing visibly changed, "
                               "which is expected for a "
                               "toggle/state-change control, so it "
                               "was not clicked again; a second "
                               "click would undo the first")})
    if consequential:
        return _ok({"action": "click", "target": target,
                    "route": route, "status": "clicked",
                    "point": (px, py), "effect_seen": False,
                    "report": (report + " - nothing visibly changed, "
                               "but that click was consequential, "
                               "so it was not clicked again; a "
                               "second click could repeat the action")})
    attempted, brought, detail = bring_window_at_point_to_front(px, py)
    if attempted and not brought:
        return _ok({"action": "click", "target": target,
                    "route": route, "status": "clicked",
                    "point": (px, py), "effect_seen": False,
                    "report": (report + " — but nothing visibly "
                               "changed, and the window could not "
                               "be brought forward for a retry")})
    ok, click_detail = visible_click(px, py)
    if not ok:
        return _ok({"action": "click", "target": target,
                    "route": route, "status": "clicked",
                    "point": (px, py), "effect_seen": False,
                    "report": (report + " — but nothing visibly "
                               "changed and the retry click did not "
                               "land (%s)"
                               % click_detail.get("reason", ""))})
    after2 = _foreground_title()
    effect2 = _titles_differ(before, after2)
    if effect2 is False:
        pixel_changed = False
        if before_hash is not None:
            after2_hash = _verify_region_hash(px, py)
            pixel_changed = (after2_hash is not None
                             and after2_hash != before_hash)
        if pixel_changed:
            return _ok({"action": "click", "target": target,
                        "route": route, "status": "clicked",
                        "point": (px, py), "effect_seen": True,
                        "report": (report + " — the area around "
                                   "the click changed")})
        report += (" — but nothing visibly changed after two "
                   "tries, so say the word if that wasn't it")
    return _ok({"action": "click", "target": target,
                "route": route, "status": "clicked",
                "point": (px, py), "effect_seen": effect2,
                "report": report})


# ---------------------------------------------------------------------------
# Vision grounding (screenshot -> Gemini -> coordinates)
#
# When the screenshot is taken, and where it goes — stated here
# because it is the privacy contract, not an implementation
# detail:
# - A screenshot is captured ONLY inside
#   :func:`capture_grounding_shot`, which runs ONLY from
#   :func:`vision_ground_pick`, which runs ONLY as the pickers'
#   last rung — after on-device detection (DOM box / UIA name /
#   mark / OCR) found nothing confident. A successful on-device
#   pick takes no screenshot at all.
# - The sign-in gate runs BEFORE any capture: when Google
#   sign-in is not active, ``vision_ground_pick`` returns
#   "unavailable" without taking a screenshot and without any
#   network call. Local-only or signed-out runs never send a
#   screenshot anywhere — there is no continuous screen stream
#   and no background capture in this module at all.
# - When signed in, the one screenshot (JPEG, longest side
#   1024 px) goes to Gemini's generateContent endpoint over
#   the existing free-tier OAuth (Authorization: Bearer, the
#   VYUK OAuth client) — the same project and the same free
#   tier the cloud brain already uses. No API key is involved
#   and no other service receives it. The image is never
#   stored, never logged, and never enters any history: only
#   the returned coordinates survive the call.
# ---------------------------------------------------------------------------

def capture_grounding_shot(*, max_dim=_VISION_MAX_DIM, capture_fn=None):
    """One fresh screenshot for vision grounding. Returns
    (jpeg_bytes, width, height, region) — the region is the
    virtual-desktop bbox the shot covers — or (None, reason).
    The production path grabs the whole virtual desktop
    (screen_capture.grab_virtual, the entry every caller in the
    tree uses) and encodes it JPEG at quality 80, longest side
    capped at ``max_dim``. A ``capture_fn`` seam (tests) returns
    the same tuple directly. Never raises: a failed capture is
    (None, reason), never pixels.

    The sensitive-window denylist is checked FIRST, before any
    capture — including before a ``capture_fn`` seam. The
    desktop observation gates its own capture (perception
    adapter), but the foreground can change between that
    observation and this vision rung; a later capture of a
    password manager, authenticator or banking window must
    still be refused. On Mac the probe runs through the Phase 3
    backend (Phase 4c: process from foreground_process_name,
    title from foreground_title). An unknown foreground is NOT
    blocked — the guard says so, not this function."""
    try:
        from . import capture_guard as _guard
    except Exception:  # noqa: BLE001 — dual-import trap
        from core import capture_guard as _guard
    try:
        blocked = _guard.foreground_capture_block()
    except Exception:  # noqa: BLE001 — guard must not sink vision
        blocked = None
    if blocked:
        return None, blocked
    # Mac Phase 6 (Group C): Screen Recording is a first-use TCC
    # grant — the vision rung asks once, with the plain-words
    # explanation, and a remembered denial degrades here instead
    # of re-prompting or shipping a wallpaper frame. Off macOS
    # this is a no-op; a flow fault falls through to the capture,
    # whose own probe still refuses honestly.
    try:
        from . import macos_permissions as _mp
        ok, why = _mp.ensure_permission(
            "screen_recording",
            "read the screen to find what you named")
        if not ok:
            return None, why
    except Exception:  # noqa: BLE001 — flow fault never sinks vision
        pass
    if capture_fn is not None:
        try:
            return capture_fn()
        except Exception as exc:  # noqa: BLE001 — capture failed
            return None, "the screenshot could not be taken (%s)" % exc
    try:
        from .desktop.screen_capture import (
            grab_virtual as _grab, frame_to_pil as _to_pil)
    except Exception:  # noqa: BLE001 — dual-import trap
        try:
            from core.desktop.screen_capture import (
                grab_virtual as _grab, frame_to_pil as _to_pil)
        except Exception:  # noqa: BLE001 — no capture stack
            return None, ("no screen capture stack on this machine "
                          "— the screenshot could not be taken")
    try:
        frame = _grab()
    except Exception as exc:  # noqa: BLE001 — grab failed
        return None, "the screenshot failed (%s)" % exc
    if not isinstance(frame, dict) or frame.get("ok") is not True:
        reason = (frame.get("reason") if isinstance(frame, dict)
                  else "no frame")
        return None, "the screenshot failed (%s)" % reason
    try:
        image = _to_pil(frame)
    except Exception as exc:  # noqa: BLE001 — unreadable frame
        return None, "the screenshot could not be read (%s)" % exc
    try:
        import io

        from PIL import Image as _Image

        if max(image.width, image.height) > max_dim:
            # 10g (F2): BILINEAR — ~3x faster than LANCZOS at
            # 1024-wide; legibility checked headless, real
            # Gemini-pick confirmation field-check-owed.
            image.thumbnail((max_dim, max_dim),
                            _Image.Resampling.BILINEAR)
        buf = io.BytesIO()
        image.save(buf, format="JPEG", quality=80)
        return (buf.getvalue(), int(image.width), int(image.height),
                frame.get("region"))
    except Exception as exc:  # noqa: BLE001 — encode failed
        return None, "the screenshot could not be encoded (%s)" % exc


def _gemini_vision_text(image_bytes, prompt, *, opener=None,
                        purpose="last vision rung"):
    """One Gemini generateContent call with an image + text
    prompt. Returns (text, error-or-None): the model's raw reply
    text (fences stripped), or (None, error). The shared HTTP
    shape behind gemini_ground_call and gemini_understand_call —
    same auth (free-tier OAuth, Bearer header only), same model,
    same 30 s timeout, same 1 MB answer cap, same privacy-ledger
    egress record at the call site that sent the JPEG. A
    transport failure records no egress (the send may never have
    happened). The opener is injectable so tests never touch the
    network (the prompt_tune._lm_call shape)."""
    import base64
    import json
    import urllib.error
    import urllib.parse
    import urllib.request

    try:
        from . import gemini_oauth as _oauth
    except Exception:  # noqa: BLE001 — dual-import trap
        from core import gemini_oauth as _oauth
    token = _oauth.get_access_token()
    if not token:
        return None, ("not signed in with Google — no screenshot "
                      "was sent")
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           "%s:generateContent"
           % urllib.parse.quote(_VISION_MODEL, safe=""))
    body = json.dumps({
        "contents": [{"parts": [
            {"text": prompt},
            {"inline_data": {
                "mime_type": "image/jpeg",
                "data": base64.b64encode(image_bytes).decode("ascii")}}]}],
        "generationConfig": {"temperature": 0.0},
    }, sort_keys=True).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer %s" % token,
    }, method="POST")
    try:
        from .cost_ledger import pool_call_gate
    except Exception:
        from core.cost_ledger import pool_call_gate
    try:
        gate = (pool_call_gate("vision") if opener is None
                else {"allowed": True})
    except Exception:
        return None, ("the shared cloud limit could not be "
                      "checked - no screenshot was sent")
    if not gate.get("allowed"):
        return None, str(gate.get("warning") or "")
    opener = opener or urllib.request.urlopen
    try:
        with opener(req, timeout=_VISION_TIMEOUT_S) as resp:
            raw = resp.read(_VISION_MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return None, ("Gemini refused the vision call "
                      "(HTTP %s)" % exc.code)
    except Exception as exc:  # noqa: BLE001 — network faults
        return None, ("Gemini vision call failed (%s)"
                      % type(exc).__name__)
    # Phase 18 §1 (D-LED-1): the JPEG left the machine with the
    # request — one ledger entry at the call site that sent it.
    # (Recorded on any response, even an over-large one: the
    # send happened. A transport failure above records nothing
    # — the send may never have happened, and the ledger must
    # not claim an egress it cannot prove.)
    try:
        from . import privacy_copy as _pc
        from . import record_family as _rf

        _rf.record_egress(
            "gemini-vision", "screenshot",
            purpose=purpose,
            bytes_band=_pc.egress_bytes_band(len(image_bytes)))
    except Exception:  # noqa: BLE001 — ledger never breaks vision
        pass
    if len(raw) > _VISION_MAX_BODY_BYTES:
        return None, "refused: the Gemini answer exceeded the 1 MB cap"
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None, "Gemini returned an unreadable vision answer"
    text = ""
    try:
        text = (parsed["candidates"][0]["content"]["parts"][0]["text"]
                or "")
    except (KeyError, IndexError, TypeError, AttributeError):
        text = ""
    text = str(text).strip()
    if text.startswith("```"):
        text = text.strip("`").strip()
        if text.lower().startswith("json"):
            text = text[4:].strip()
    if not text:
        return None, "Gemini returned no vision answer"
    return text, None


def gemini_ground_call(image_bytes, target_text, *, opener=None):
    """One Gemini generateContent call grounding ``target_text``
    in a screenshot. Returns ({"x": 0..1000, "y": 0..1000} or
    None, error-or-None). The prompt asks for the element's
    centre as strict JSON, or {"x": -1, "y": -1} when it is not
    visible — that answer is (None, None): "not visible", not an
    error. Auth is the existing free-tier OAuth: the access
    token from gemini_oauth (refreshing first), sent only as an
    Authorization: Bearer header — the token never appears in a
    URL, a body, or any answer, and it is never logged. The
    opener is injectable so tests never touch the network (the
    prompt_tune._lm_call shape)."""
    import json

    prompt = (
        "Locate the on-screen user-interface element described as "
        "'%s'. Reply with ONLY a JSON object {\"x\": <0-1000>, "
        "\"y\": <0-1000>} for the centre of that element in this "
        "screenshot (x grows left to right, y grows top to "
        "bottom). If the element is not visible, reply "
        "{\"x\": -1, \"y\": -1}." % _clean_echo(target_text, 120))
    text, error = _gemini_vision_text(
        image_bytes, prompt, opener=opener,
        purpose="last vision rung — to find what you asked for")
    if error is not None:
        return None, error
    def _no_duplicates(pairs):
        out = {}
        for key, value in pairs:
            if key in out:
                raise ValueError("duplicate key")
            out[key] = value
        return out

    try:
        point = json.loads(text, object_pairs_hook=_no_duplicates)
    except ValueError:
        return None, ("Gemini returned grounding that is not JSON "
                      "(%s)" % _clean_echo(text, 120))
    if not isinstance(point, dict):
        return None, "Gemini returned grounding that is not an object"
    if isinstance(point.get("x"), bool) or \
            isinstance(point.get("y"), bool):
        return None, ("Gemini returned grounding without x/y "
                      "(%s)" % _clean_echo(text, 120))
    raw_x, raw_y = point.get("x"), point.get("y")
    if isinstance(raw_x, float) and raw_x.is_integer():
        raw_x = int(raw_x)
    if isinstance(raw_y, float) and raw_y.is_integer():
        raw_y = int(raw_y)
    if not isinstance(raw_x, int) or not isinstance(raw_y, int):
        return None, ("Gemini returned grounding without x/y "
                      "(%s)" % _clean_echo(text, 120))
    try:
        x = int(raw_x)
        y = int(raw_y)
    except (KeyError, TypeError, ValueError, OverflowError):
        return None, ("Gemini returned grounding without x/y "
                      "(%s)" % _clean_echo(text, 120))
    if x == -1 and y == -1:
        return None, None  # not visible — an answer, not an error
    if not (0 <= x <= 1000 and 0 <= y <= 1000):
        return None, ("Gemini returned grounding outside 0–1000 "
                      "(%d, %d)" % (x, y))
    return {"x": x, "y": y}, None


def gemini_understand_call(image_bytes, prompt, *, opener=None):
    """Phase 17.1 — the cloud MEANING rung: one Gemini
    generateContent call asking what an image MEANS (not where
    something is). Returns (text, error-or-None): the model's
    plain-text answer, or (None, error). Same call shape as
    gemini_ground_call (same auth, model, timeout, 1 MB cap,
    ledger record) with an understanding prompt instead of a
    grounding prompt — no new network path, no new model. The
    caller (the describe_image seam) grounds the answer against
    the OCR text before it is spoken. The opener is injectable
    so tests never touch the network."""
    text, error = _gemini_vision_text(
        image_bytes,
        str(prompt or "").strip() or
        "Describe what this image shows, factually and plainly. "
        "Quote any visible text exactly; do not invent details.",
        opener=opener,
        purpose="last vision rung — to say what this means")
    if error is not None:
        return None, error
    return text, None


def vision_ground_pick(target_text, *, capture_fn=None, call_fn=None,
                       signed_in_fn=None):
    """Ground a target with cloud vision, the pickers' last rung.
    Returns {"status": "pick", "rung": "vision", "candidate": ...}
    or {"status": "unavailable", "reason": ...}.

    Gate order, deliberate: (1) sign-in first — when Google
    sign-in is not active, this returns "unavailable" BEFORE
    any screenshot is taken, so a signed-out run captures
    nothing and sends nothing; (2) one fresh screenshot;
    (3) one Gemini call; (4) the norm1000 point mapped to
    physical pixels through the current monitor table
    (resolve_click_point, space="norm1000" — the virtual frame
    IS physical pixels, so no scale multiplication). The
    candidate's action class comes from the same classifier the
    other rungs use, run on the target words — a vision pick
    never silently tiers itself read-only."""
    target = str(target_text or "").strip()
    if not target:
        return {"status": "unavailable",
                "reason": "no target named — vision grounding needs one"}
    if signed_in_fn is None:
        try:
            from . import gemini_oauth as _oauth
        except Exception:  # noqa: BLE001 — dual-import trap
            from core import gemini_oauth as _oauth
        signed_in_fn = _oauth.is_signed_in
    try:
        signed_in = signed_in_fn() is True
    except Exception:  # noqa: BLE001 — unreadable: treat as signed out
        signed_in = False
    if not signed_in:
        return {"status": "unavailable",
                "reason": ("not signed in with Google — vision "
                           "grounding is off, so no screenshot was "
                           "taken or sent; the on-device pick is all "
                           "there is")}
    # capture_grounding_shot returns (jpeg, width, height, region)
    # on success and (None, reason) on failure — one tuple in
    # both cases, told apart by its first element.
    shot = capture_grounding_shot(capture_fn=capture_fn)
    if not isinstance(shot, (list, tuple)) or not shot \
            or shot[0] is None:
        reason = shot[1] if isinstance(shot, (list, tuple)) \
            and len(shot) > 1 else "the screenshot could not be taken"
        return {"status": "unavailable",
                "reason": _clean_echo(reason)}
    if len(shot) < 4 or not isinstance(shot[0], (bytes, bytearray)) \
            or not shot[0]:
        return {"status": "unavailable",
                "reason": "the screenshot could not be taken"}
    image_bytes, _width, _height, _region = shot[:4]
    call = call_fn or gemini_ground_call
    try:
        point, error = call(bytes(image_bytes), target)
    except Exception as exc:
        return {"status": "unavailable",
                "reason": "vision grounding failed (%s)"
                          % type(exc).__name__}
    if error is not None and not isinstance(error, str):
        error = "vision grounding unavailable"
    if point is not None and (
            not isinstance(point, dict)
            or isinstance(point.get("x"), bool)
            or isinstance(point.get("y"), bool)
            or not isinstance(point.get("x"), int)
            or not isinstance(point.get("y"), int)
            or not 0 <= point["x"] <= 1000
            or not 0 <= point["y"] <= 1000):
        return {"status": "unavailable",
                "reason": "vision grounding returned no usable point"}
    if error is not None:
        return {"status": "unavailable", "reason": error}
    if point is None:
        return {"status": "unavailable",
                "reason": ("Gemini could not see %r on screen"
                           % _clean_echo(target, 120))}
    resolved = resolve_click_point(point["x"], point["y"],
                                   space="norm1000")
    if not resolved["ok"]:
        return {"status": "unavailable", "reason": resolved["reason"]}
    px, py = resolved["point"]
    return {"status": "pick", "rung": "vision",
            "candidate": {"x": px, "y": py, "confidence": 0.75,
                          "label": target, "name": target, "role": ""},
            "action_class": classify_action_class(target, target, ""),
            "role": "", "name": target}


def _vision_fallback(target_text, vision_fn):
    """The pickers' vision fallback: run ``vision_fn`` (or the
    real :func:`vision_ground_pick` when None) and return
    (pick-or-None, note). The note is the disclosure the picker
    carries on its refusal — it says why vision did not run or
    did not pick, so a refusal never silently implies a
    screenshot was taken."""
    fn = vision_fn or vision_ground_pick
    try:
        result = fn(str(target_text or "").strip())
    except Exception as exc:  # noqa: BLE001 — vision must not sink
        return None, ("vision grounding failed (%s)"
                      % type(exc).__name__)
    if not isinstance(result, dict):
        return None, "vision grounding answered oddly"
    if result.get("status") == "pick":
        return result, ""
    return None, str(result.get("reason") or "vision grounding unavailable")


# ---------------------------------------------------------------------------
# The extension observe (Tier 5 C-H8: producer + consumer, one place)
# ---------------------------------------------------------------------------

def _flatten_observation_frame(frame):
    """The flat elements of one observation frame record, plus
    its nested frames' — the single flat list pick_browser
    consumes (H2)."""
    elements = []
    if not isinstance(frame, dict):
        return elements
    stack = [(frame, 0)]
    seen_ids = set()
    while stack and len(elements) < 20000:
        current, depth = stack.pop()
        if not isinstance(current, dict) or depth > 100 \
                or id(current) in seen_ids:
            continue
        seen_ids.add(id(current))
        raw_elements = current.get("elements")
        if isinstance(raw_elements, (list, tuple)):
            for el in raw_elements[:20000]:
                if isinstance(el, dict):
                    elements.append(el)
        raw_frames = current.get("frames")
        if isinstance(raw_frames, (list, tuple)):
            for sub in reversed(raw_frames[:20000]):
                stack.append((sub, depth + 1))
    return elements[:20000]


def _extension_observe():
    """The extension-route observe: queue one observe command
    (the producer — extension_route.request_observation, pinned
    tab), wait for the observation the channel stored (the
    consumer), flatten frames[].elements into the dom list, and
    return the browser_observe dict pick_browser consumes. A
    failed observe is an honest failure dict, never an empty
    observation that would read as "nothing here"."""
    try:
        from .browser import extension_route as _route
    except Exception:  # noqa: BLE001 — dual-import trap
        from core.browser import extension_route as _route
    observation, error = _route.request_observation()
    if error is not None or observation is None:
        return _fail(
            error or "the browser add-on did not answer the observe "
                     "command — nothing was observed",
            rule="extension-observe-failed")
    elements = []
    foreground = None
    for record in (observation.get("observations") or []):
        if not isinstance(record, dict):
            continue
        if foreground is None and record.get("url"):
            foreground = str(record.get("url"))
        for frame in (record.get("frames") or []):
            elements.extend(_flatten_observation_frame(frame))
    return _ok(browser_observe(
        dom_snapshot=elements, foreground=foreground,
        pass_id=observation.get("observation_pass_id")))


# ---------------------------------------------------------------------------
# The tool handler
# ---------------------------------------------------------------------------

def click_anywhere(action, target="", by="dom", action_class="",
                   role="", name="", text="", browser="chrome",
                   route=None, confirm=False):
    """The `click_anywhere` handler. One tool, all routes.

    observe -> the browser or desktop observe (route "desktop"
    observes the desktop; any other route observes the browser).
    click/type/press/navigate/read -> the guards run first
    (D-17, D-18 backstop, password rule), then the route
    resolves. A NAMED route that is dead pauses the goal (M-29)
    with the route-death reason and what he must do — never a
    silent fall-through. When NO route is named, the first live
    route in the documented order (extension, then CDP, then
    sight) is used instead — hunt #2: the old default named the
    extension route, which is dead, so every default click
    paused even with the browser connected. A click also needs
    the element's name (the gate-side backstop's input); a
    missing name refuses.
    """
    action = str(action or "").strip().lower()
    if action not in ACTIONS:
        return _fail("unknown action %r (expected one of %s)"
                     % (action, ", ".join(ACTIONS)))
    # Bug 1 (secondary half): the registry description the model
    # reads is probe-backed, and routes change after registration
    # (the add-on connects mid-session) — refresh it here so the
    # next turn's declarations carry the live answer, not the
    # startup one. Best-effort; a failed refresh never sinks a
    # click.
    refresh_tool_description()
    by = str(by or "dom").strip().lower()
    browser = str(browser or "chrome").strip().lower()
    route_given = route is not None and str(route).strip() != ""
    route = str(route or "").strip().lower() or None
    if action == "observe":
        if route == "desktop":
            return _ok(desktop_observe())
        # Tier 5 C-H8/H9: an extension-route observe goes
        # through the extension (the producer) and feeds the
        # flat observation into browser_observe (the consumer);
        # asking the extension also starts the browser goal, so
        # its alarm clearer answers "keep". Other live routes
        # observe locally, exactly as before.
        if route_given:
            live_route, death = resolve_route(route, browser=browser)
        else:
            live_route, death = resolve_default_route(browser=browser)
        if death is not None:
            return death
        if live_route == "extension":
            return _extension_observe()
        return _ok(browser_observe())
    if action == "click" and not str(name or "").strip() \
            and not str(text or "").strip():
        return _fail("a click needs the element's accessible name or "
                     "text (role + name/text are the gate-side "
                     "backstop's input) — refusing without it",
                     rule="Q-12-name-required")
    if action in ("click", "type", "press"):
        allowed, outcome = guard_click(
            name=name, text=text, role=role, action_class=action_class)
        if not allowed:
            return outcome
    if action == "type" and str(target or "").strip():
        # Password rule (M-38): the DOM type path checks
        # type=password via DOM before any DOM-set or type.
        # The funnel type dispatch routes through the same check
        # (core/desktop/uia_type.py:225,
        # core/desktop/control_input.py:42); here the target is
        # a DOM node dict when the picker supplies one.
        if isinstance(target, dict):
            try:
                from . import browser_scope as _scope
                if _scope.dom_input_is_password(target):
                    return _fail(
                        "that's a password field — passwords are "
                        "yours to type, I won't (M-38)",
                        rule="M-38-password")
            except Exception:  # noqa: BLE001 — unreadable: proceed
                pass
    if route_given:
        live_route, death = resolve_route(route, browser=browser)
    else:
        # Hunt #2: no route named — use the first live route in
        # the documented order instead of defaulting to the dead
        # extension route.
        live_route, death = resolve_default_route(browser=browser)
    if death is not None:
        return death
    if action in ("navigate", "read"):
        # Hunt fix #2c (2026-11-16): navigate/read ACT on a live
        # CDP route through browser_control("goto") / browser_read
        # instead of returning "routed" and doing nothing. Phase 3
        # wires the same acts on a live extension route through
        # the add-on (tabs.update / page read). Any other live
        # route has no navigate/read act wiring: refuse honestly
        # rather than returning a "routed" no-op — sight observes
        # the desktop, it cannot navigate a browser.
        if live_route == "extension":
            return _extension_act(action, target, by, role, name, text,
                                  confirm)
        if live_route == "cdp":
            return _cdp_act(action, target, by, role, name, text,
                            confirm)
        return _fail("the %s route is live but has no %s act wired "
                     "yet — nothing was done" % (live_route, action),
                     rule="route-act-unwired", route=live_route)
    # click / type / press on a live route: the act itself goes
    # through the visible click path (desktop) or the route's own
    # act (browser routes). The sight and desktop routes click
    # visibly; the CDP route acts at DOM level through
    # browser_click / browser_type / browser_press (hunt fix #2b);
    # the extension route acts at DOM level through the add-on
    # (Phase 3).
    if live_route in ("sight", "desktop") and action in (
            "click", "type", "press"):
        # Mac Phase 6 (Group C): Accessibility is a first-use TCC
        # grant — a visible click/type/press asks once, with the
        # plain-words explanation, and a remembered denial
        # degrades here instead of re-prompting or silently
        # dropping the input. Browser routes act at DOM level and
        # need no Accessibility, so they are not gated. Off macOS
        # this is a no-op; a flow fault falls through to the act,
        # whose own backend probe still refuses honestly.
        try:
            from . import macos_permissions as _mp
            ok, why = _mp.ensure_permission(
                "accessibility",
                "click and type on the desktop by voice")
            if not ok:
                return _fail(why, rule="mac-accessibility-denied")
        except Exception:  # noqa: BLE001 — flow fault never sinks the act
            pass
    if live_route == "extension":
        return _extension_act(action, target, by, role, name, text,
                              confirm)
    if live_route in ("sight", "desktop"):
        if action == "click" and by != "point":
            # Phase 17.5 (P3): shortcut-first — a named click on
            # a shortcut-backed control presses the hotkey instead
            # of observe -> pick -> click-by-point. The guards
            # above already ran; a pressed shortcut IS the act,
            # so the result is ok, not needs-observation. A failed
            # press, or no shortcut at all, falls through to the
            # pick-first path below — the ladder runs there.
            _shortcut_target = str(name or text or target or "").strip()
            if _shortcut_target:
                try:
                    _shortcut = try_adapter_shortcut(
                        None, _shortcut_target)
                except Exception:  # noqa: BLE001 — the attempt
                    _shortcut = None  # never breaks the click
                if isinstance(_shortcut, dict) and \
                        _shortcut.get("status") == "shortcut-ok":
                    return _ok({"action": "click", "target": target,
                                "route": live_route, "status": "ok",
                                "rung": "shortcut",
                                "shortcut": _shortcut.get("combos"),
                                "verified": bool(
                                    _shortcut.get("verified")),
                                "verification": _shortcut.get(
                                    "verification") or "",
                                "report": (
                                    "pressed %s for %r — no click "
                                    "needed (%s)"
                                    % (" then ".join(
                                        _shortcut.get("combos") or []),
                                       _shortcut_target,
                                       _shortcut.get("verification")
                                       or ""))})
        if by == "point":
            try:
                x_text, y_text = str(target or "").split(",", 1)
                picked = {"status": "pick", "rung": "raw",
                          "candidate": {"x": int(x_text),
                                        "y": int(y_text)}}
            except (ValueError, TypeError):
                return _fail("the raw-coordinates rung needs a "
                             "target of the form 'x,y'",
                             rule="raw-point-shape")
            if action == "click" and str(confirm).strip().lower() \
                    in ("true", "1", "yes", "on"):
                # Voice-control batch (2026-11-16, C4): the
                # confirm-first ask finally has a resolver — the
                # model re-issues with confirm=true after the
                # ask, exactly like browser_click's confirm
                # parameter, and the visible click runs HERE
                # (visible_click is the sight/desktop act path;
                # falling through would return needs-observation
                # and click nothing). The funnel's own confirm
                # gate still asks first for Tier-2 calls, so this
                # is the second, raw-point-specific yes. Only
                # clicks resolve here: a type/press at a raw
                # point needs its own act wiring, so those keep
                # asking rather than half-acting. Reliability
                # (click-anywhere-vision): the click runs through
                # the verify loop — DPI-resolve, bring-to-front,
                # click, foreground check, one retry on no change.
                return _visible_click_with_verify(
                    int(x_text), int(y_text),
                    route=live_route, target=target,
                    download=_click_is_download(name, text, target),
                    state_change=_click_is_state_change(
                        name, text, role),
                    consequential=_click_is_consequential(
                        name, text, target))
            return _ok({"action": action, "target": target,
                        "route": live_route, "status": "ask",
                        "announce": RAW_COORDINATE_ANNOUNCE,
                        "report": (RAW_COORDINATE_ANNOUNCE + ": the "
                                   "only coordinate is a raw screen "
                                   "point - confirm before I click it: say yes to "
                                   "confirm it in VYUK's window")})
        # Field check B2 (2026-11-17): a needs-observation
        # return clicked nothing, so it must NOT read as success
        # — a goal runner reading ok:true treats it as progress
        # and moves on with nothing clicked. The pick guidance
        # stays in the reason and report so the model knows the
        # next step (pick_browser / pick_desktop first); the
        # status stays needs-observation so the caller can tell
        # "pick first" apart from a hard failure.
        return _fail("the %s route is live — pick from a fresh "
                     "observation first (pick_browser / pick_desktop), "
                     "then click the picked point visibly"
                     % live_route,
                     status="needs-observation", action=action,
                     target=target, by=by, route=live_route,
                     report=("the %s route is live — pick from a "
                             "fresh observation first (pick_browser "
                             "/ pick_desktop), then click the "
                             "picked point visibly" % live_route))
    if live_route == "cdp":
        return _cdp_act(action, target, by, role, name, text, confirm)
    # Any other live route has no act wiring: refuse honestly
    # rather than returning a "routed" no-op.
    return _fail("the %s route is live but has no click act wired "
                 "yet — nothing was clicked" % live_route,
                 rule="route-act-unwired")


# ---------------------------------------------------------------------------
# VS Code test case (§6)
# ---------------------------------------------------------------------------

def rename_symbol_refusal() -> str:
    """The rename-symbol refusal, verbatim (M-48). Never a partial
    text rename (it corrupts references)."""
    return RENAME_SYMBOL_REFUSAL


def code_workspace_swap_warning(step) -> str:
    """The workspace-swap warning (N-22) for a plan step, or "".

    A `code -r` step carries it into the plan-approval dialog's
    covered-steps list before the first `code` call: "this will
    replace the current workspace in that window". The dialog
    renders it from preview()'s entry ("warning" key); the
    integration point is gui/plan_approval_dialog.py's
    build_plan_approval_dialog, which renders the covered-steps
    list from preview()."""
    tool = ""
    args = {}
    if isinstance(step, dict):
        tool = str(step.get("tool", "") or "")
        args = step.get("args") or {}
    else:
        tool = str(getattr(step, "tool", "") or "")
        args = getattr(step, "args", {}) or {}
    if tool.strip() != "run_command":
        return ""
    command = ""
    if isinstance(args, dict):
        command = str(args.get("command", "") or "")
    if command.strip().startswith("code -r"):
        return CODE_WORKSPACE_SWAP_WARNING
    return ""


def probe_code_install(runner=None):
    """The `code` probe (M-44): `where code` + `code --version`
    with full paths. Prefers the PATH-resolved install, else the
    user-level (%LOCALAPPDATA%) install over system. Records the
    choice in the returned record. Refuses only when the goal
    named an install that is absent.

    ``runner`` is an injectable (cmd -> {"ok", "out"}) for tests;
    the default runs the commands on this machine (Windows-only
    `where`; elsewhere the probe reports itself unavailable)."""
    import os
    import shutil
    import subprocess

    def _default_runner(cmd):
        try:
            done = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=15)
            return {"ok": done.returncode == 0,
                    "out": (done.stdout or "") + (done.stderr or "")}
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "out": str(exc)}

    run = runner or _default_runner
    found = []
    where = run(["where", "code"] if os.name == "nt" else ["which", "code"])
    if where.get("ok"):
        for line in str(where.get("out") or "").splitlines():
            path = line.strip()
            if path:
                found.append(path)
    if not found:
        resolved = shutil.which("code")
        if resolved:
            found.append(resolved)
    local_appdata = os.environ.get("LOCALAPPDATA", "")
    def _rank(path):
        lowered = str(path).lower()
        if local_appdata and lowered.startswith(
                local_appdata.lower()):
            return 1
        return 0 if found and path == found[0] else 2
    found = sorted(set(found), key=_rank)
    if not found:
        return {"ok": False, "installed": False,
                "reason": ("no `code` install found — refuse only "
                           "when the goal named an install that is "
                           "absent; no install was named here, so "
                           "this is the honest unavailability, not "
                           "a refusal of a named install")}
    version = run([found[0], "--version"])
    return {"ok": True, "installed": True, "path": found[0],
            "candidates": found,
            "version": str(version.get("out") or "").splitlines()[:1],
            "choice": ("PATH-resolved" if found[0] == (shutil.which("code") or "")
                       else "user-level (%LOCALAPPDATA%)"
                       if local_appdata and found[0].lower().startswith(
                           local_appdata.lower())
                       else "first found")}


def vscode_title_matches(title, target) -> bool:
    """The title rule (Q-3): the OS title must end with
    " - Visual Studio Code" AND contain the target file/folder
    name as a substring (the OS title is "<file> - <folder> -
    Visual Studio Code"; exact equality would never match).
    An empty title never matches (R-25)."""
    if not isinstance(title, str) or not title.strip():
        return False
    if not title.endswith(" - Visual Studio Code"):
        return False
    if not isinstance(target, str) or not target.strip():
        return False
    return target.strip() in title


def discover_vscode_window(list_windows, target, *, settle_s=1.0,
                           retries=3, sleep=None):
    """Post-`code` window discovery (R-18): after a `code` call,
    wait a settle delay of 1 s, then retry the window-list match
    up to 3 times at 1 s intervals before refusing with "VS Code
    window not found". ``list_windows`` returns [{title, proc,
    hwnd}]; an empty title refuses with "tab title empty — cannot
    identify the window" (R-25); ambiguous (two windows with the
    same folder open) refuses + asks with the candidates named.
    ``sleep`` is injectable for tests (defaults to time.sleep)."""
    import time as _time
    _sleep = sleep or _time.sleep
    _sleep(settle_s)
    last_error = None
    for _attempt in range(max(1, retries)):
        try:
            windows = list_windows() or []
        except Exception as exc:  # noqa: BLE001
            windows = []
            last_error = str(exc)
        matches = []
        empty_title = False
        for window in windows:
            if not isinstance(window, dict):
                continue
            title = window.get("title")
            if not isinstance(title, str) or not title.strip():
                empty_title = True
                continue
            if str(window.get("proc") or "") not in ("Code.exe", "code"):
                if window.get("proc"):
                    continue
            if vscode_title_matches(title, target):
                matches.append(window)
        if len(matches) == 1:
            return {"ok": True, "window": matches[0],
                    "hwnd": matches[0].get("hwnd")}
        if len(matches) > 1:
            return {"ok": False, "status": "ask",
                    "reason": ("ambiguous: two VS Code windows match "
                               "%r — which one? %s"
                               % (target, "; ".join(
                                   str(w.get("title")) for w in matches))),
                    "candidates": matches}
        if empty_title:
            return {"ok": False, "status": "refused",
                    "reason": "tab title empty — cannot identify the "
                              "window"}
        last_error = "VS Code window not found"
        _sleep(1.0)
    return {"ok": False, "status": "refused",
            "reason": last_error or "VS Code window not found"}


def check_pinned_window(pinned_hwnd, current_hwnd):
    """Window pinning (M-42/M-43): before each `code` call the
    last-active window must still be the pinned one (the handle
    discovered after the `code` call). A mismatch refuses + asks."""
    if pinned_hwnd is None or current_hwnd is None:
        return {"ok": False, "status": "refused",
                "reason": "no pinned window to check against — "
                          "pin the window first"}
    # Tier 5 C-L3: window handles may be hex strings ("0x000A0B12")
    # — int(x, 0) parses both decimal and hex.
    try:
        pinned = int(str(pinned_hwnd).strip(), 0)
        current = int(str(current_hwnd).strip(), 0)
    except (TypeError, ValueError):
        return {"ok": False, "status": "refused",
                "reason": ("the pinned window handle (%r) is not a "
                           "usable handle — refusing rather than "
                           "comparing it blind" % (pinned_hwnd,))}
    if pinned != current:
        return {"ok": False, "status": "ask",
                "reason": ("the active window (%s) is no longer the "
                           "pinned VS Code window (%s) — refuse + ask"
                           % (current_hwnd, pinned_hwnd))}
    return {"ok": True}


def vscode_action_requires_confirm(action_name) -> bool:
    """True when a VS Code adapter action is confirm-gated at
    dispatch (M-55): "delete file" and "close without saving"
    are confirm-gated in the adapter's own record AND enforced
    at dispatch by app_adapters.resolve() (confirm_actions;
    unconfirmed resolve stops with needs_confirmation=True).
    No "format document" or "rename symbol" exists in the
    vocabulary at all."""
    try:
        from .desktop.vscode_adapter import vscode_adapter_record as _rec
        record = _rec()
    except Exception:  # noqa: BLE001
        try:
            from core.desktop.vscode_adapter import (
                vscode_adapter_record as _rec)
            record = _rec()
        except Exception:  # noqa: BLE001 — unreadable: ask
            return True
    confirm = record.get("confirm_actions") or []
    vocab = record.get("vocabulary") or {}
    wanted = str(action_name or "").strip().lower()
    for entry in confirm:
        if str(entry).strip().lower().endswith(wanted):
            return True
    for key, value in vocab.items():
        if str(key).strip().lower() != wanted:
            continue
        if isinstance(value, dict):
            kind = str(value.get("kind") or "")
            name = str(value.get("name") or key)
            label = "%s:%s" % (kind, name)
            if label in [str(c) for c in confirm]:
                return True
    return False


# ---------------------------------------------------------------------------
# Two-sided verify (P-14) + tolerant read-back (M-47)
# ---------------------------------------------------------------------------

def tolerant_readback_equal(expected: bytes, actual: bytes) -> bool:
    """The post-hoc READ-BACK verify (M-47, tolerant): line
    endings normalised to LF, trailing whitespace stripped per
    line, at most one trailing-newline difference at EOF
    tolerated; anything else must match exactly."""
    def _norm(data: bytes):
        text = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        lines = [line.rstrip() for line in text.split(b"\n")]
        while lines and lines[-1] == b"":
            lines.pop()
        return lines
    return _norm(expected) == _norm(actual)


def verify_write_two_sided(path, expected_bytes):
    """The two-sided verify (P-14): the byte-exact write verify
    FIRST, then the tolerant read-back (M-47). A line-ending
    change from the write fails byte-exact before the tolerant
    check ever runs; the tolerant check only absorbs
    editor-induced normalisation between the write and the
    read-back (format-on-save). Returns {"byte_exact": bool,
    "tolerant": bool, "verdict": ...}."""
    import pathlib
    try:
        actual = pathlib.Path(path).read_bytes()
    except Exception as exc:  # noqa: BLE001 — unreadable: fail both
        return {"byte_exact": False, "tolerant": False,
                "verdict": "failed", "reason": "cannot read back %s: %s"
                           % (path, exc)}
    byte_exact = actual == expected_bytes
    if not byte_exact:
        return {"byte_exact": False,
                "tolerant": tolerant_readback_equal(expected_bytes, actual),
                "verdict": "failed",
                "reason": ("byte-exact write verify failed — a "
                           "line-ending change from the write fails "
                           "here, before the tolerant check runs")}
    return {"byte_exact": True,
            "tolerant": tolerant_readback_equal(expected_bytes, actual),
            "verdict": "passed"}


# ---------------------------------------------------------------------------
# Funnel registration (social_send pattern)
# ---------------------------------------------------------------------------

def register_all(registry):
    """Register click_anywhere with the funnel. The registry record
    carries ``playbook_opt_out: True`` (M-24): run_goal's
    playbook-match step checks the record before any replayed step
    runs, and the lesson filter excludes this tool's args entirely.
    """
    registry.register(
        name="click_anywhere",
        description=click_tool_description(),
        parameters=_PARAMETERS,
        handler=click_anywhere,
    )
    try:
        record = registry._tools.get("click_anywhere")
        if isinstance(record, dict):
            record["playbook_opt_out"] = True
    except Exception:  # noqa: BLE001 — a registry that cannot
        # carry the flag still has the tool; is_playbook_opted_out
        # falls back to the module-level opt-out set.
        pass
