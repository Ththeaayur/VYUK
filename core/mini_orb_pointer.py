"""Mini orb — pointer (Wave 2, P-01/P-02).

Pure logic, no Qt: the vision target a dragged orb points at,
its REAL frame source, and "click there" through the
click-anywhere ladder.

Frame source (audit-4 D-22-1): Phase 22 practice mode claimed
"watching" with no frame source — ``_PHASE22_INJECT`` is {} and
nothing populates ``frame_source``. The orb's pointer does not
repeat that: :class:`OrbVisionTarget` owns a ``frame_source``
callable that grabs a FRESH frame of its rect through
``core.desktop.screen_capture.grab_virtual`` on every call, and
:func:`click_in_region` refuses outright when the region yields
no frames. A region with no frames is a refusal, never a
"watching" claim. ``has_frames()`` is the check the orb runs
before it ever says it is watching a window.

Clicks (P-02): with a target set, "click there" re-observes the
region fresh, picks through the click-anywhere ladder
(DOM > UIA > mark > OCR > raw point — ``pick_desktop`` +
``click_ladder_pick``), re-grounds a mark pick against the fresh
observation (stale mark -> re-observe once, never click blind),
fences the picked point inside the target rect, and only then
clicks through the visible click. The raw-coordinates rung
always asks first (its "raw coordinate" announce); a
consequential action class asks first too. Nothing here clicks
on a stale observation or a guessed point.
"""

from __future__ import annotations

import time

# The one active vision target, set by the orb's pointer (drag +
# confirm, or voice "there") and read by "click there". In-memory
# only, like the Phase 22 practice session — a target never
# survives a restart, and arming is always an explicit act.
_ACTIVE: dict = {"target": None}


def set_active_target(target) -> None:
    """Arm a vision target (or None to clear it)."""
    _ACTIVE["target"] = target


def get_active_target():
    """The armed vision target, or None."""
    return _ACTIVE.get("target")


def clear_active_target() -> None:
    _ACTIVE["target"] = None


# ---------------------------------------------------------------------------
# Window under a point
# ---------------------------------------------------------------------------

def _default_list_windows():
    """The topmost-first window list, or None when no engine exists.

    M3 (Mac catch-up): on darwin the list comes from the
    serving backend's enum_window_rects() — (hwnd, title,
    left, top, right, bottom) in true pixels — mapped into
    the pywinctl shape {"ok", "windows": [{handle, title,
    left, top, width, height}]} this module's callers expect.
    The pid is not carried: the Mac window list has no owner
    pid (same honest gap as skills_games._default_find_window)."""
    try:
        from .platform import get_backend as _get_backend

        _backend = _get_backend()
    except Exception:  # noqa: BLE001 — no backend here
        _backend = None
    if _backend is not None and getattr(_backend, "name", "") == "darwin":
        try:
            rects = _backend.enum_window_rects()
        except Exception:  # noqa: BLE001 — unknown list
            rects = None
        if rects is not None:
            return {"ok": True, "windows": [
                {"handle": h, "title": str(t or ""),
                 "left": int(l), "top": int(tp),
                 "width": int(r) - int(l),
                 "height": int(b) - int(tp)}
                for (h, t, l, tp, r, b) in rects]}
        # rects None (unknown): fall through to the pywinctl
        # path below, which returns None on Mac.
    try:
        from .desktop.pywinctl_wrapper import list_windows as _list
    except Exception:  # noqa: BLE001 — dual-import trap
        try:
            from core.desktop.pywinctl_wrapper import (
                list_windows as _list)
        except Exception:  # noqa: BLE001 — no engine here (Linux,
            # offscreen): no window can be resolved
            return None
    try:
        return _list()
    except Exception:  # noqa: BLE001 — list failure: no window
        return None


def window_at_point(x, y, *, list_fn=None, exclude_rect=None):
    """The topmost window containing (x, y), or None.

    Returns the window dict (title, left, top, width, height,
    handle) from the topmost-first list — the first containing
    window is the one the user sees. ``list_fn`` is the test seam
    (defaults to the real window list); None also when no engine
    exists or no window contains the point. ``exclude_rect`` is a
    (left, top, width, height) rect to skip — the mini orb passes
    its own geometry, so a point under the orb never resolves to
    the orb itself.
    """
    try:
        px, py = int(x), int(y)
    except (TypeError, ValueError):
        return None
    listed = list_fn() if list_fn is not None else _default_list_windows()
    if not isinstance(listed, dict) or not listed.get("ok"):
        return None
    for win in listed.get("windows") or []:
        if not isinstance(win, dict):
            continue
        try:
            left = int(win["left"])
            top = int(win["top"])
            width = int(win["width"])
            height = int(win["height"])
        except (KeyError, TypeError, ValueError):
            continue
        if exclude_rect is not None and (left, top, width, height) == tuple(
                int(v) for v in exclude_rect):
            continue
        if left <= px < left + width and top <= py < top + height:
            return win
    return None


def point_here(orb_centre, *, window_at_fn=None):
    """The vision target for voice "there": the window under the
    orb's current centre.

    Returns (target, "") when a window is under the orb, else
    (None, reason). The spoken command itself is the confirmation
    — "there" arms directly, unlike a drag-drop, which asks first.
    """
    if orb_centre is None:
        return None, "the orb has no position to point from"
    try:
        cx, cy = int(orb_centre[0]), int(orb_centre[1])
    except (TypeError, ValueError, IndexError):
        return None, "the orb has no position to point from"
    finder = window_at_fn or window_at_point
    try:
        win = finder(cx, cy)
    except Exception as exc:  # noqa: BLE001 — finder failure: no target
        return None, "the window under the orb could not be read (%s)" % exc
    if win is None:
        return None, ("no window is under the orb — drag it over a "
                      "window first, then say \"there\" again")
    return OrbVisionTarget.from_window(win), ""


# ---------------------------------------------------------------------------
# The vision target + its real frame source
# ---------------------------------------------------------------------------

class OrbVisionTarget:
    """One window, pointed at: its rect and its frame source.

    ``frame_source()`` grabs a FRESH frame of the rect on every
    call and returns a latest_frame-style dict (``{"frame": ...,
    "rect": (l, t, r, b), "at": monotonic}``) — or None when the
    grab fails. The source is populated by construction: a target
    whose rect cannot be grabbed refuses on first use, it never
    claims frames it does not have.
    """

    def __init__(self, rect, *, title="", handle=None, grab_fn=None):
        left, top, right, bottom = (int(v) for v in rect)
        if right <= left or bottom <= top:
            raise ValueError("vision target rect %r is empty" % (rect,))
        self.rect = (left, top, right, bottom)
        self.title = str(title or "")
        self.handle = handle
        self._grab_fn = grab_fn or _default_grab
        self.frames_seen = 0
        self.last_frame_at = None

    @classmethod
    def from_window(cls, win, *, grab_fn=None):
        """A target from a window dict (title/left/top/width/height)."""
        left = int(win["left"])
        top = int(win["top"])
        return cls((left, top, left + int(win["width"]),
                    top + int(win["height"])),
                   title=str(win.get("title") or ""),
                   handle=win.get("handle"), grab_fn=grab_fn)

    @property
    def bbox(self):
        """The grab bbox (left, top, right, bottom)."""
        return self.rect

    def frame_source(self):
        """One fresh frame, latest_frame-style — or None.

        The callable the vision loop consumes: it grabs, it does
        not replay a cached frame. A failed grab returns None so
        the loop skips the frame instead of watching stale pixels.
        """
        got, _reason = self.capture_frame()
        return got

    def capture_frame(self):
        """(frame_dict, "") on a real frame, (None, reason) otherwise.

        A frame dict carries ``frame`` (the pixel array), ``rect``
        and ``at``. A grab that yields no pixels is a refusal with
        the reason named — the caller must not claim to be watching.
        """
        try:
            got = self._grab_fn(self.bbox)
        except Exception as exc:  # noqa: BLE001 — grab failure: no frame
            return None, "the region could not be captured (%s)" % exc
        frame = None
        if isinstance(got, dict):
            frame = got.get("frame")
        elif got is not None:
            frame = got  # a bare array counts as a frame
        if frame is None:
            reason = ""
            if isinstance(got, dict):
                reason = str(got.get("reason") or "")
            return None, (reason or "the capture returned no pixels")
        self.frames_seen += 1
        self.last_frame_at = time.monotonic()
        return {"frame": frame, "rect": self.rect,
                "at": self.last_frame_at}, ""

    def has_frames(self):
        """(True, "", shape) when the region produces a real frame
        right now, else (False, reason, None). The D-22-1 check:
        run before ever claiming to watch this window."""
        got, reason = self.capture_frame()
        if got is None:
            return False, reason, None
        try:
            frame = got["frame"]
            shape = tuple(getattr(frame, "shape", ())) or None
        except Exception:  # noqa: BLE001 — shape unreadable: still a frame
            shape = None
        return True, "", shape

    def describe(self) -> str:
        """The target in words, for the orb's ask/confirm."""
        left, top, right, bottom = self.rect
        name = self.title or "an unnamed window"
        return "%s (%d×%d)" % (name, right - left, bottom - top)


def _default_grab(bbox):
    """One fresh grab through the screen-capture engine."""
    from .desktop.screen_capture import grab_virtual as _grab

    return _grab(bbox)


# ---------------------------------------------------------------------------
# "Click there" — the ladder, inside the region
# ---------------------------------------------------------------------------

def _default_observe(target):
    """A fresh desktop observation (the foreground + UIA tree +
    OCR words + marks, one stamp). The region constrains the pick
    afterwards — the observation itself is the desktop's, so the
    ladder sees the same controls the click-anywhere tool sees."""
    from .click_anywhere_tool import desktop_observe as _observe

    return _observe()


def _default_pick(observation, target_text):
    from .click_anywhere_tool import pick_desktop as _pick

    return _pick(observation, target_text)


def _default_click(x, y):
    from .click_anywhere_tool import visible_click as _click

    return _click(x, y)


def click_in_region(target_text, *, target=None, observe_fn=None,
                    pick_fn=None, click_fn=None, confirm=False) -> dict:
    """Click ``target_text`` inside the armed vision target.

    Steps, in order — each refuses honestly instead of guessing:
    1. No target -> refuse (drag the orb onto a window first).
    2. The region yields no frames -> refuse (never click blind
       on a region that cannot be seen — the D-22-1 rule).
    3. Fresh observation, then the ladder pick. A "re-observe"
       pick re-observes ONCE and re-picks; still stale -> refuse.
    4. A mark pick is re-grounded against the fresh observation
       (``re_ground_mark``) before the click.
    5. The raw-coordinates rung and any consequential action class
       ask first — without ``confirm=True`` the call returns
       ``{"status": "ask", "announce": ...}`` and clicks nothing.
    6. The picked point must sit inside the target rect (the
       fence) — a pick outside the region is refused, never clicked.
    7. The visible click runs; its own failure is reported, never
       claimed as a click.

    Returns ``{"status": "clicked" | "ask" | "refuse", ...}`` with
    ``rung``, ``point`` and ``label`` on a click or an ask.
    """
    target = target if target is not None else get_active_target()
    if target is None:
        return {"status": "refuse",
                "reason": ("no vision target is set — drag the orb "
                           "onto a window and confirm \"look here\", "
                           "or say \"there\" with the orb over a window")}
    frame, frame_reason = target.capture_frame()
    if frame is None:
        return {"status": "refuse",
                "reason": ("the vision target produced no frames "
                           "(%s) — I won't click what I can't see"
                           % frame_reason)}
    observe = observe_fn or _default_observe
    pick = pick_fn or _default_pick
    click = click_fn or _default_click
    try:
        observation = observe(target)
    except Exception as exc:  # noqa: BLE001 — observe failure: refuse
        return {"status": "refuse",
                "reason": "the region could not be observed (%s)" % exc}
    if not isinstance(observation, dict) or not observation:
        return {"status": "refuse",
                "reason": "the region observation came back empty"}
    picked = _pick_once(pick, observation, target_text)
    if isinstance(picked, dict) and picked.get("status") == "re-observe":
        # Stale observation -> re-observe ONCE, never click blind.
        try:
            observation = observe(target)
        except Exception as exc:  # noqa: BLE001 — re-observe failure
            return {"status": "refuse",
                    "reason": ("the region could not be re-observed "
                               "(%s)" % exc)}
        if not isinstance(observation, dict) or not observation:
            return {"status": "refuse",
                    "reason": "the re-observation came back empty"}
        picked = _pick_once(pick, observation, target_text)
        if isinstance(picked, dict) and picked.get("status") in (
                "re-observe",):
            return {"status": "refuse",
                    "reason": str(picked.get("reason") or
                                  "the observation is still stale")}
    if not isinstance(picked, dict):
        return {"status": "refuse",
                "reason": "the picker returned nothing usable"}
    if picked.get("status") == "refuse":
        return {"status": "refuse",
                "reason": str(picked.get("reason") or
                              "the ladder found nothing to click"),
                "rule": picked.get("rule", "")}
    if picked.get("status") == "ask":
        # The raw-coordinates rung: it announces "raw coordinate"
        # out loud BEFORE it asks, and only clicks on confirm.
        if not confirm:
            return {"status": "ask",
                    "rung": picked.get("rung", "raw"),
                    "candidate": picked.get("candidate"),
                    "announce": str(picked.get("announce") or
                                    "raw coordinate — confirm before "
                                    "I click it")}
        candidate = picked.get("candidate") or {}
        point = _candidate_point(candidate)
        if point is None:
            return {"status": "refuse",
                    "reason": "the raw-coordinate candidate carries "
                              "no point"}
        return _click_point(point, picked.get("rung", "raw"),
                            candidate, target, click, confirm=True)
    if picked.get("status") != "pick":
        return {"status": "refuse",
                "reason": "the picker returned an unknown status: %r"
                          % (picked.get("status"),)}
    candidate = picked.get("candidate") or {}
    rung = str(picked.get("rung") or "")
    if rung == "mark":
        # Re-ground the mark against the FRESH observation before
        # the click (L-40 — marks never carried across observations).
        mark = _mark_for_candidate(observation, candidate)
        if mark is not None:
            from .click_anywhere_tool import re_ground_mark as _reground

            grounded = _reground(mark, observation)
            if grounded.get("status") != "ok":
                return {"status": "refuse",
                        "reason": str(grounded.get("reason") or
                                      "the mark is stale — re-observe")}
            point = grounded.get("point")
        else:
            point = _candidate_point(candidate)
    else:
        point = _candidate_point(candidate)
    if point is None:
        return {"status": "refuse",
                "reason": "the picked %s candidate carries no point"
                          % (rung or "candidate")}
    if str(picked.get("action_class") or "") == "consequential" \
            and not confirm:
        # A consequential click (submit / pay / send / delete / a
        # state change) always asks first — D-18, via the ladder's
        # own classification.
        return {"status": "ask", "rung": rung, "candidate": candidate,
                "announce": ("that click is consequential — %s — "
                             "confirm before I click it"
                             % (candidate.get("label")
                                or candidate.get("name")
                                or target_text))}
    return _click_point(point, rung, candidate, target, click,
                        confirm=confirm)


def _pick_once(pick, observation, target_text):
    try:
        return pick(observation, target_text)
    except Exception as exc:  # noqa: BLE001 — picker failure: refuse
        return {"status": "refuse",
                "reason": "the picker failed (%s)" % exc}


def _candidate_point(candidate):
    try:
        x, y = int(candidate["x"]), int(candidate["y"])
    except (KeyError, TypeError, ValueError):
        return None
    return (x, y)


def _mark_for_candidate(observation, candidate):
    """The snapshot's mark dict for a mark-rung candidate, so
    re_ground_mark sees the real stamp. None when the snapshot
    carries no matching mark — the candidate's own point stands."""
    number = candidate.get("mark")
    if number is None:
        return None
    for mark in (observation or {}).get("marks") or []:
        if isinstance(mark, dict) and mark.get("number") == number:
            return mark
    return None


def _click_point(point, rung, candidate, target, click, *, confirm):
    """Fence the point inside the target rect, then click it."""
    from .click_anywhere_tool import desktop_point_fence as _fence

    left, top, right, bottom = target.rect
    inside, detail = _fence(point[0], point[1],
                            window_rect=(left, top, right, bottom))
    if not inside:
        return {"status": "refuse",
                "reason": str(detail.get("reason") or
                              "the picked point is outside the vision "
                              "target")}
    try:
        ok, click_detail = click(point[0], point[1])
    except Exception as exc:  # noqa: BLE001 — click failure: report it
        return {"status": "refuse", "rung": rung, "point": point,
                "reason": "the click failed (%s)" % exc}
    if not ok:
        return {"status": "refuse", "rung": rung, "point": point,
                "reason": str((click_detail or {}).get("reason") or
                              "the click did not land")}
    return {"status": "clicked", "rung": rung, "point": point,
            "label": (candidate.get("label") or candidate.get("name")
                      or ""),
            "detail": click_detail or {}}
