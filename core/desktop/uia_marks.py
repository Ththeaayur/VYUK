"""uia_marks concern extracted from core/desktop/uia.py (refactor Phase 1 step 4). Behaviour identical; every name here stays importable from core/desktop/uia."""

import threading
import time

from .uia_base import (_SCAN_CAP, _MATCH_CAP, _is_windows, _routed_backend, _truncate, _failsafe_block, _unavailable, _uia_window, _window_failure_text, _UIA_IS_PASSWORD_ID, _PASSWORD_NAME_RE, _password_name_re, _is_password_control, _control_usable, _TYPE_KEYS_SPECIALS, _escape_type_keys, _current_text, foreground_title, foreground_hwnd)
from .uia_discover import (_descendants, _element_facts, _find_matches, _format_facts, _point_element, describe_point, _focused_element, _focused_control_label, desktop_snapshot, _safe_snapshot, uia_find_control, uia_read_tree)


_INTERACTIVE_TYPES = frozenset({
    "Button", "CheckBox", "ComboBox", "DataItem", "Document",
    "Edit", "Hyperlink", "ListItem", "MenuItem", "RadioButton",
    "Slider", "Spinner", "SplitButton", "TabItem", "TreeItem",
})


_UNNAMED_MARK_TYPES = _INTERACTIVE_TYPES | {"Custom"}


_MARKS_CAP = 80


_last_marks: list = []


_last_marks_fg: str | None = None


_last_marks_hwnd: int | None = None


_KEEP = object()  # _set_last_marks sentinel: keep the stamped hwnd


def _element_rect(el):
    """(left, top, right, bottom) ints for one element, or None.

    Reads the rectangle object directly; falls back to parsing
    _element_facts' rect text ("(l,t)–(r,b)", en-dash) for
    wrappers that only surface the text form."""
    try:
        rect = el.element_info.rectangle
        if rect is not None:
            return (int(rect.left), int(rect.top),
                    int(rect.right), int(rect.bottom))
    except Exception:  # noqa: BLE001 — dead element mid-walk
        pass
    facts = _element_facts(el)
    if not facts:
        return None
    import re as _re

    m = _re.fullmatch(r"\((-?\d+),(-?\d+)\)\u2013\((-?\d+),(-?\d+)\)",
                      str(facts.get("rect") or ""))
    if not m:
        return None
    return tuple(int(g) for g in m.groups())


def _set_last_marks(marks, fg_title, fg_hwnd=_KEEP) -> None:
    """Record `marks` as the last grounding table (a copy), stamped
    with the foreground title they were observed under — and, since
    the desktop programme's F-07 fix, the foreground window's
    HANDLE too, so a same-title replacement window still reads as
    stale. Callers that re-stamp the same observation (vision's
    OCR-merge pass) omit fg_hwnd and keep the earlier stamp; a
    fresh observation passes foreground_hwnd() explicitly, and
    clearing passes None to wipe it."""
    global _last_marks, _last_marks_fg, _last_marks_hwnd
    raw = marks if isinstance(marks, (list, tuple)) else []
    _last_marks = [dict(m) for m in raw if isinstance(m, dict)]
    _last_marks_fg = fg_title if isinstance(fg_title, str) else None
    if fg_hwnd is not _KEEP:
        _last_marks_hwnd = fg_hwnd if isinstance(fg_hwnd, int) \
            and not isinstance(fg_hwnd, bool) else None


def last_marks() -> list:
    """A copy of the last grounding marks table ([] when no
    grounding observation has happened yet)."""
    return [dict(m) for m in _last_marks]


def last_marks_foreground() -> str | None:
    """The foreground title the last marks table was taken under,
    or None when unknown / no table exists."""
    return _last_marks_fg


def last_marks_foreground_hwnd() -> int | None:
    """The foreground window handle the last marks table was taken
    under, or None when unknown (F-07 stamp)."""
    return _last_marks_hwnd


def _clean_mark_echo(value, cap=120) -> str:
    text = value if isinstance(value, str) else str(value or "")
    text = "".join(ch for ch in text if ch.isprintable())
    return " ".join(text.split())[:cap]


def _marks_stale_reason(wanted) -> str | None:
    """Why the last grounding table must not be clicked, or None
    when it is still fresh. Desktop programme, F-07: freshness is
    no longer title-only. A foreground window HANDLE that differs
    from the stamped handle refuses even when the title matches
    (a replaced window with the same title); when either handle
    is unknown the title rule is the fallback, exactly as before
    (a different title refuses, an unreadable title never counts
    as a change). Pure — tests drive it directly."""
    try:
        fg_now = foreground_title()
    except Exception:  # noqa: BLE001
        fg_now = None
    try:
        hwnd_now = foreground_hwnd()
    except Exception:  # noqa: BLE001
        hwnd_now = None
    if (_last_marks_hwnd is not None and hwnd_now is not None
            and hwnd_now != _last_marks_hwnd):
        return (f"Not clicking mark {_clean_mark_echo(wanted, 40)}: "
                f"the grounding marks are "
                f"stale — they were drawn under a different window "
                f"than the one now in front (the foreground window "
                f"changed, even though its title is still "
                f"'{_clean_mark_echo(_last_marks_fg)}'). "
                f"Re-observe (take_screenshot "
                f"or screen_look) and pick a mark id from the fresh "
                f"table.")
    if _last_marks_fg and fg_now and fg_now != _last_marks_fg:
        return (f"Not clicking mark {_clean_mark_echo(wanted, 40)}: "
                f"the grounding marks are "
                f"stale — they were drawn under "
                f"'{_clean_mark_echo(_last_marks_fg)}' but "
                f"the foreground window is now "
                f"'{_clean_mark_echo(fg_now)}'. "
                "Re-observe (take_screenshot or screen_look) and "
                "pick a mark id from the fresh table.")
    return None


def clear_last_marks() -> None:
    """Forget the last grounding table (a blocked or failed
    observation must never leave a stale table clickable)."""
    _set_last_marks([], None, None)


def _marks_capture_block() -> str | None:
    """The Phase-3 capture denylist (core/capture_guard) applied
    to grounding: a denylisted foreground yields NO marks, exactly
    as it yields no frame. Reuses foreground_capture_block() —
    never a parallel check. None when capture may proceed (an
    unknown foreground is not blocked, matching the guard)."""
    try:
        from .. import capture_guard  # Phase 3 D2c: file now in core/desktop/

        return capture_guard.foreground_capture_block()
    except Exception:  # noqa: BLE001 — a broken guard must not
        return None  # invent marks OR block honest ones


def _word_rect(word):
    """(left, top, right, bottom) from one OCR word dict — the
    core/desktop/control.py _ocr_image_words shape {text, left, top,
    right, bottom} (true screen pixels), or a {rect: (l,t,r,b)}
    shape. None when the word carries no usable box."""
    if not isinstance(word, dict):
        return None
    conf = word.get("conf")
    if conf is not None:
        if isinstance(conf, bool) \
                or not isinstance(conf, (int, float)) \
                or conf != conf or conf in (float("inf"),
                                            float("-inf")) \
                or conf < 30 or conf > 100:
            return None
    rect = word.get("rect")
    if rect is not None:
        raw = rect
    else:
        raw = [word.get(k) for k in
               ("left", "top", "right", "bottom")]
    try:
        values = list(raw)
    except TypeError:
        return None
    if len(values) != 4:
        return None
    vals = []
    for value in values:
        if isinstance(value, bool) \
                or not isinstance(value, (int, float)) \
                or value != value \
                or value in (float("inf"), float("-inf")):
            return None
        if abs(value) > 100000:
            return None
        vals.append(round(value))
    return tuple(vals)


def merge_ocr_marks(marks, ocr_words, cap: int = _MARKS_CAP):
    """Merge OCR word boxes into a marks table (pure).

    An OCR box whose CENTRE falls inside an existing mark's rect
    is dropped — UIA already grounds that spot, and the OCR word
    there is the control's own label. Survivors are appended with
    continuing ids, control_type "OCRText", source "ocr" (their
    name is the word's text as OCR read it — the pipeline's word
    dicts carry it lowercased). Returns a NEW list; ids of the
    incoming marks are preserved."""
    if isinstance(cap, bool) or not isinstance(cap, int) or cap < 0:
        cap = _MARKS_CAP
    merged = [dict(m) for m in (marks or []) if isinstance(m, dict)]
    rects = []
    for m in merged:
        r = m.get("rect")
        if isinstance(r, (list, tuple)) and len(r) == 4 and all(
                isinstance(v, (int, float))
                and not isinstance(v, bool)
                and v == v and abs(v) != float("inf") for v in r):
            rects.append(tuple(r))
        else:
            rects.append(None)
    ids = [m.get("id") for m in merged]
    next_id = max((i for i in ids
                   if isinstance(i, int) and not isinstance(i, bool)),
                  default=0) + 1
    for word in (ocr_words or []):
        if len(merged) >= cap:
            break
        rect = _word_rect(word)
        if rect is None or rect[2] <= rect[0] or rect[3] <= rect[1]:
            continue
        raw_text = (word or {}).get("text")
        text = raw_text if isinstance(raw_text, str) else ""
        text = "".join(ch for ch in text if ch.isprintable())
        text = " ".join(text.split())[:200]
        if not text:
            continue
        cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
        if any(r is not None and r[0] <= cx <= r[2] and r[1] <= cy <= r[3]
               for r in rects):
            continue
        if any(m.get("source") == "ocr" and m.get("rect") == rect
               and m.get("name") == text for m in merged):
            continue
        merged.append({"id": next_id, "name": text,
                       "control_type": "OCRText", "rect": rect,
                       "source": "ocr"})
        rects.append(rect)
        next_id += 1
    return merged


def _flatten_tree_dicts(root):
    """[(name, control_type, rect, usable)] in walk order from a
    backend AX tree dict (the _common.py shape: rects are true
    pixels, enabled/visible are bools or unknown). Unknown
    enabled/visible reads as usable — only positively-known bad
    state skips a control, the same rule as _control_usable."""
    triples = []
    stack = [(root, 0)]
    while stack and len(triples) < 20000:
        node, depth = stack.pop()
        if not isinstance(node, dict) or depth > 200:
            continue
        raw_name = node.get("name")
        name = raw_name.strip() if isinstance(raw_name, str) else ""
        raw_type = node.get("control_type")
        ctype = raw_type.strip() if isinstance(raw_type, str) else ""
        rect = node.get("rect")
        if isinstance(rect, (list, tuple)) and len(rect) == 4 \
                and all(isinstance(v, (int, float))
                        and not isinstance(v, bool)
                        and v == v and abs(v) != float("inf")
                        and abs(v) <= 100000 for v in rect):
            rect = tuple(round(v) for v in rect)
        else:
            rect = None

        def _flag_off(value):
            if value is False:
                return True
            if isinstance(value, str):
                return value.strip().lower() in ("false", "no", "0")
            return isinstance(value, int) \
                and not isinstance(value, bool) and value == 0

        usable = (not _flag_off(node.get("enabled"))
                  and not _flag_off(node.get("visible")))
        triples.append((name, ctype, rect, usable))
        children = node.get("children")
        if isinstance(children, (list, tuple)):
            for child in reversed(children):
                stack.append((child, depth + 1))
    return triples


def _marks_from_triples(triples, cap: int = _MARKS_CAP):
    """Marks from normalized (name, control_type, rect, usable)
    triples in walk order — the named pass, then the unnamed
    pass, with the same dedupe, cap and id rules as the
    pywinauto walk. Pure: the walk source (pywinauto elements
    or a backend AX tree) only decides the triples."""
    if isinstance(cap, bool) or not isinstance(cap, int) or cap < 0:
        cap = _MARKS_CAP
    rows = []
    raw_triples = triples if isinstance(triples, (list, tuple)) else []
    for row in raw_triples[:20000]:
        try:
            name, ctype, rect, usable = row
        except (TypeError, ValueError):
            continue
        if not isinstance(name, str) or not isinstance(ctype, str):
            continue
        if isinstance(rect, (list, tuple)) and len(rect) == 4 \
                and all(isinstance(v, (int, float))
                        and not isinstance(v, bool)
                        and v == v and abs(v) != float("inf")
                        and abs(v) <= 100000 for v in rect):
            rect = tuple(round(v) for v in rect)
        elif rect is not None:
            continue
        if usable is False or (
                isinstance(usable, str)
                and usable.strip().lower() in ("false", "no", "0")):
            usable = False
        rows.append((name, ctype, rect, usable))
    triples = rows
    marks: list = []
    seen = set()
    for name, ctype, rect, usable in triples:
        if len(marks) >= cap:
            break
        if not name:
            continue
        if ctype not in _INTERACTIVE_TYPES:
            continue
        if rect is None or rect[2] <= rect[0] or rect[3] <= rect[1]:
            continue
        if not usable:
            continue
        key = (name, ctype, rect)
        if key in seen:
            continue
        seen.add(key)
        marks.append({
            "id": len(marks) + 1,
            "name": name,
            "control_type": ctype,
            "rect": rect,
            "source": "uia",
        })
    # Desktop programme, F-06 layer 3 — unnamed interactive
    # controls: a second pass over the SAME triples, so no new
    # scan is needed. A control qualifies only when it is
    # nameless AND usable AND bounded AND of an unnamed-mark
    # type (interactive + Custom); its rect must not already be
    # covered by a named mark, so one control never yields two
    # marks. Unnamed marks are appended AFTER the named pass
    # (named ids are untouched). Every unnamed mark discloses
    # its layer: source "uia_unnamed", key "layer" = "unnamed",
    # and a positional name ("Unnamed Button at (x,y)").
    # Non-interactive nameless elements (Pane, Text, Window)
    # earn nothing — and a surface with no UIA children at all
    # (a bare canvas, a game frame) earns no mark from this
    # layer either: that is the honest limit, not a fabricated
    # coordinate.
    named_rects = {m["rect"] for m in marks}
    unseen = set()
    for name, ctype, rect, usable in triples:
        if len(marks) >= cap:
            break
        if name:
            continue
        if ctype not in _UNNAMED_MARK_TYPES:
            continue
        if rect is None or rect[2] <= rect[0] or rect[3] <= rect[1]:
            continue
        if rect in named_rects:
            continue
        key = (ctype, rect)
        if key in unseen:
            continue
        if not usable:
            continue
        unseen.add(key)
        cx, cy = (rect[0] + rect[2]) // 2, (rect[1] + rect[3]) // 2
        marks.append({
            "id": len(marks) + 1,
            "name": (f"Unnamed {ctype} at ({cx},{cy})"),
            "control_type": ctype,
            "rect": rect,
            "source": "uia_unnamed",
            "layer": "unnamed",
        })
    return marks


def enumerate_marks(window_title: str = "", ocr_words=None,
                    cap: int = _MARKS_CAP):
    """Enumerate the visible interactive controls of a window as a
    marks table: (marks, note).

    marks is a list of {"id", "name", "control_type", "rect",
    "source"} dicts — id 1-based in walk order, rect a true-pixel
    (left, top, right, bottom) tuple, source "uia" (or "ocr" for
    merged OCR boxes, see merge_ocr_marks). On darwin the walk
    source is the platform backend's AX tree
    (uia_tree_dict) — the same triples, the same passes, the
    same mark shapes; on Windows it is this module's own
    descendant walk (_descendants / _element_facts /
    _control_usable). Desktop programme,
    F-06 layer 3: unnamed marks follow the named pass with
    continuing ids, source "uia_unnamed" and key "layer" =
    "unnamed" — a nameless, usable, bounded interactive-or-Custom
    control, named by position ("Unnamed Button at (x,y)").
    Non-interactive nameless elements earn no mark. Reuses this module's
    own descendant walk (_descendants / _element_facts /
    _control_usable): a control qualifies when it has a name, an
    interactive control type, a real on-screen rectangle, and is
    not positively disabled or hidden. The table (plus the current
    foreground title) is recorded as the last grounding table for
    click_by_mark. note is "" on a clean walk, else the honest
    reason the UIA half could not run (off-Windows, window gone) —
    OCR marks may still be returned alongside it.

    Phase-3 capture discipline: a denylisted foreground yields
    ([], block_reason) — NO marks at all, mirroring the frame
    rule in core/vision.py."""
    blocked = _marks_capture_block()
    if blocked is not None:
        clear_last_marks()
        return [], blocked
    marks: list = []
    note = ""
    backend = _routed_backend()
    served = False
    if backend is not None and getattr(backend, "name", "") == "darwin":
        # Mac Phase 4c: the AX tree is the marks source — the
        # pywinauto walk below cannot run here, and the
        # _unavailable() message would be wrong (UIA's Mac
        # equivalent is the backend's AX tree, and it is live).
        # The branch only activates when a tree dict is actually
        # served: None is ambiguous (frameworks absent, the
        # Accessibility grant missing, or an unreadable window),
        # and the legacy path below is the pre-Phase-4 answer
        # for all three — never worse than baseline. (A test
        # file that leaks VYUK_PLATFORM=darwin into the process
        # — test_mac_phase1_gui.py sets it at import time — is
        # why this guard matters: without it the leak alone
        # would route every marks walk at the backend and starve
        # the stubbed Windows path.)
        try:
            root = backend.uia_tree_dict(str(window_title or ""))
        except Exception:  # noqa: BLE001 — tree failure: legacy path
            root = None
        if isinstance(root, dict):
            served = True
            if root.get("truncated"):
                note = ("Partial tree — the window has more controls "
                        "than shown here; a control may be missing "
                        "from the marks table.")
            marks = _marks_from_triples(_flatten_tree_dicts(root), cap)
    if not served:
        unavailable = _unavailable()
        if unavailable:
            note = unavailable
        else:
            try:
                win, _desc = _uia_window(str(window_title or ""))
            except Exception as e:  # noqa: BLE001
                win, note = None, f"Could not connect to the target window: {e}"
            if win is not None:
                elements, failure = _descendants(win)
                if failure is not None:
                    note = failure
                else:
                    triples = []
                    for el in elements:
                        facts = _element_facts(el)
                        if facts is None:
                            continue
                        triples.append((
                            facts["name"], facts["control_type"],
                            _element_rect(el),
                            _control_usable(el, facts)[0]))
                    marks = _marks_from_triples(triples, cap)
    if ocr_words:
        marks = merge_ocr_marks(marks, ocr_words, cap=cap)
    try:
        fg = foreground_title()
    except Exception:  # noqa: BLE001 — the stamp is best-effort
        fg = None
    try:
        fg_hwnd = foreground_hwnd()
    except Exception:  # noqa: BLE001 — the stamp is best-effort
        fg_hwnd = None
    _set_last_marks(marks, fg, fg_hwnd)
    return marks, note


# ---------------------------------------------------------------------------
# Phase 17.5 (P2/P5) — layout cache + speculative prefetch
# ---------------------------------------------------------------------------
#
# The cache generalises the `_last_marks` stamp pattern (one table
# stamped with the foreground it was observed under) into a keyed
# store: (hwnd, title, window bounds). A foreground change or a
# resize is a different key, so a stale entry is simply never hit.
# Two honest limits, recorded not hidden:
#
# - The cache applies ONLY when the enumerated window IS the
#   foreground window. The key is built from cheap win32 reads
#   (foreground hwnd/title + the foreground rect) — no UIA walk,
#   no 5 s title wait — so a background window's layout is never
#   cached under the foreground's key. A named background window
#   bypasses the cache and walks fresh, as before.
# - A same-window content change inside the TTL (a dialog opening,
#   a tab switch) can serve a stale table: the key cannot see
#   content. The TTL (5 s) bounds the window, and the paths that
#   must never read stale — the verify re-read and enumerate_marks
#   itself — bypass the cache entirely. The click verify loop is
#   the backstop for a pick made from a stale table.

#: Seconds a cached layout stays usable.
_LAYOUT_CACHE_TTL_S = 5.0

#: Entries kept (oldest evicted first).
_LAYOUT_CACHE_MAX = 8

_layout_cache: dict = {}
_prefetch_state: dict = {}
_LAYOUT_CACHE_LOCK = threading.Lock()


def layout_cache_key(window_title: str = ""):
    """(hwnd, title, bounds) for the window
    ``control_list_snapshot`` would enumerate, or None when the
    key cannot be built or the enumerated window is not the
    foreground — the caller then bypasses the cache. A partial
    key would serve a layout for the wrong window, so any
    unreadable leg refuses the cache outright. Never raises."""
    try:
        from .vision_capture import foreground_window_rect as _rect

        fg_title = foreground_title()
        hwnd = foreground_hwnd()
        rect = _rect()
    except Exception:  # noqa: BLE001 — unreadable: no cache
        return None
    if hwnd is None or rect is None:
        return None
    try:
        rect = (int(rect[0]), int(rect[1]),
                int(rect[2]), int(rect[3]))
    except (TypeError, ValueError, IndexError):
        return None
    title = str(window_title or "").strip()
    if title:
        if not fg_title:
            return None  # cannot prove the named window is fore
        fg_lower = str(fg_title).lower()
        if (title.lower() not in fg_lower
                and fg_lower not in title.lower()):
            return None  # the named window is not the foreground
    return (hwnd, str(fg_title or title or ""), rect)


def _layout_cache_get(key, *, ttl_s=_LAYOUT_CACHE_TTL_S):
    """The cached table for ``key`` (copies), or None on a miss
    or an expired entry (expired entries are dropped)."""
    if key is None:
        return None
    with _LAYOUT_CACHE_LOCK:
        entry = _layout_cache.get(key)
        if entry is None:
            return None
        try:
            age = time.monotonic() - float(entry.get("stamped_at") or 0.0)
        except (TypeError, ValueError):
            age = ttl_s + 1.0
        if age > ttl_s:
            del _layout_cache[key]
            return None
        return {"controls": [dict(m) for m in entry["controls"]],
                "note": entry["note"]}


def _layout_cache_put(key, controls, note) -> None:
    """Store a fresh table under ``key`` (copies). Oldest entry
    is evicted first when the cache is full."""
    if key is None:
        return
    with _LAYOUT_CACHE_LOCK:
        if (len(_layout_cache) >= _LAYOUT_CACHE_MAX
                and key not in _layout_cache):
            oldest = min(_layout_cache,
                         key=lambda k: _layout_cache[k].get(
                             "stamped_at") or 0.0)
            del _layout_cache[oldest]
        _layout_cache[key] = {
            "controls": [dict(m) for m in (controls or [])],
            "note": str(note or ""),
            "stamped_at": time.monotonic(),
        }


def invalidate_layout_cache(key=None) -> None:
    """Drop one cached layout (a wrong prefetch prediction), or
    the whole cache when no key is given."""
    with _LAYOUT_CACHE_LOCK:
        if key is None:
            _layout_cache.clear()
        else:
            _layout_cache.pop(key, None)


def clear_layout_cache() -> None:
    """Forget every cached layout (tests + foreground changes)."""
    invalidate_layout_cache()


def _set_prefetch_state(key, status, reason) -> None:
    with _LAYOUT_CACHE_LOCK:
        _prefetch_state.pop(key, None)
        _prefetch_state[key] = {"status": status,
                                "reason": str(reason or ""),
                                "at": time.monotonic()}
        while len(_prefetch_state) > _LAYOUT_CACHE_MAX:
            _prefetch_state.pop(next(iter(_prefetch_state)))


def prefetch_layout(window_title: str = "", *, snapshot_fn=None) -> dict:
    """Warm the layout cache for a window on a background thread
    (Phase 17.5 P5): gate-checked — a denylisted foreground warms
    nothing — never acts, and a wrong prediction costs only the
    wasted walk (the caller drops the entry with
    ``invalidate_layout_cache(key)``). Returns {ok, warming,
    reason, key} immediately; the outcome lands in
    ``prefetch_layout_status``. Never raises."""
    try:
        blocked = _marks_capture_block()
    except Exception:  # noqa: BLE001 — a broken guard never warms
        blocked = None
    if blocked:
        return {"ok": False, "warming": False,
                "reason": "capture blocked: %s" % blocked,
                "key": None}
    try:
        key = layout_cache_key(window_title)
    except Exception:  # noqa: BLE001 — unidentifiable: no prefetch
        key = None
    if key is None:
        return {"ok": False, "warming": False,
                "reason": ("foreground window could not be "
                           "identified — nothing to prefetch"),
                "key": None}
    if _layout_cache_get(key) is not None:
        return {"ok": True, "warming": False,
                "reason": "layout already cached", "key": key}
    snap_fn = snapshot_fn or control_list_snapshot

    def _warm():
        try:
            snap_fn(window_title)
            _set_prefetch_state(key, "done", "")
        except Exception as exc:  # noqa: BLE001 — a failed warm is
            _set_prefetch_state(key, "failed", str(exc))

    _set_prefetch_state(key, "warming", "")
    try:
        thread = threading.Thread(target=_warm, daemon=True,
                                  name="vyuk-prefetch-layout")
        thread.start()
    except Exception:  # noqa: BLE001 — thread spawn failed: warm
        try:  # synchronously rather than lie about it
            snap_fn(window_title)
            _set_prefetch_state(key, "done", "")
        except Exception as exc:  # noqa: BLE001
            _set_prefetch_state(key, "failed", str(exc))
    return {"ok": True, "warming": True, "reason": "", "key": key}


def prefetch_layout_status(window_title: str = "") -> dict:
    """The last prefetch outcome for a window: {status, reason,
    at} — status is warming / done / failed / never / unknown."""
    try:
        key = layout_cache_key(window_title)
    except Exception:  # noqa: BLE001
        key = None
    if key is None:
        return {"status": "unknown",
                "reason": ("foreground window could not be "
                           "identified"),
                "at": None}
    with _LAYOUT_CACHE_LOCK:
        state = _prefetch_state.get(key)
    if state is None:
        return {"status": "never", "reason": "", "at": None}
    return dict(state)


def control_list_snapshot(window_title: str = "", *,
                          ttl_s: float = _LAYOUT_CACHE_TTL_S) -> dict:
    """The control-list snapshot source (wiring item 6, staged-module
    triage): the named snapshot of a window's visible interactive
    controls, built on enumerate_marks (the F-06 grounding walk).
    Returns {"controls": [...marks...], "note": ..., "cached":
    bool} — controls are the marks table ({id, name,
    control_type, rect, source}), note is "" on a clean walk else
    the honest reason the walk could not run (off-Windows,
    window gone, denylisted foreground). Never raises: an
    unobservable window yields an empty list with the reason in
    note, never a fabricated control. Live consumers of
    control-list enumeration: vision grounding (click_by_mark)
    and the get_window_controls tool; control-existence checks in
    the verification phase are the named follow-up consumer (they
    need a verifier-contract change, not a second enumerator).

    Phase 17.5 (P2): the layout cache is consulted first — a hit
    returns the cached table with "cached": True and costs ~0 ms.
    A miss walks fresh and stores the table. The cache key is
    (hwnd, title, bounds), so a foreground change or a resize
    misses; entries expire after ``ttl_s`` (default 5 s). The
    verify path and enumerate_marks itself bypass the cache.
    """
    key = None
    try:
        key = layout_cache_key(window_title)
    except Exception:  # noqa: BLE001 — unidentifiable: fresh walk
        key = None
    if key is not None:
        hit = _layout_cache_get(key, ttl_s=ttl_s)
        if hit is not None:
            hit["cached"] = True
            return hit
    try:
        marks, note = enumerate_marks(window_title)
    except Exception:  # noqa: BLE001 — snapshot never breaks a caller
        return {"controls": [], "note": "control enumeration unavailable",
                "cached": False}
    out = {"controls": marks, "note": note, "cached": False}
    if key is not None:
        try:
            _layout_cache_put(key, marks, note)
        except Exception:  # noqa: BLE001 — a failed store never
            pass  # breaks the snapshot
    return out
