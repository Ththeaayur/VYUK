"""Window-manipulation implementations for the hands3 skills pack.

Split out of core/skills_window_control.py by SKILLS SPLIT PHASE A BATCH 1
(window-manip + window-focus). Same functions, verbatim — only the
module-level import block is new. The capture-scroll helpers this
module calls (_input_blocked, _drag_hold, _NOT_WINDOWS) live in the
capture-scroll module (SKILLS SPLIT PHASE A BATCH 2); the cross-import
sits at the bottom, after all definitions, so this module imports
cleanly in any order — facade-first or standalone.
"""

import subprocess
import sys
import time
from pathlib import Path


_HIDDEN_CHARS = frozenset(chr(c) for c in (0x00ad, 0x061c, 0x180e, 0x200b, 0x200c, 0x200d, 0x200e, 0x200f, 0x202a, 0x202b, 0x202c, 0x202d, 0x202e, 0x2060, 0x2061, 0x2062, 0x2063, 0x2064, 0x2066, 0x2067, 0x2068, 0x2069, 0xfeff))


def _is_windows() -> bool:
    return sys.platform.startswith("win")


def _win32_flag(value):
    if value is True or (type(value) is int and value != 0):
        return True
    if value is False or (type(value) is int and value == 0):
        return False
    return None


def _win32_ok(value) -> bool:
    return _win32_flag(value) is True


# ---------------------------------------------------------------------------
# Small OS helpers — every risky call lives behind one of these
# ---------------------------------------------------------------------------


def _user32():
    """ctypes user32 (Windows only), with the cursor module's
    DPI-awareness applied first so rectangles are true pixels.
    Raises RuntimeError (honest Windows-only refusal) on non-Windows —
    callers guard with _is_windows()."""
    if not _is_windows():
        raise RuntimeError(
            "Windows user32 APIs are only available on Windows — "
            "this system is not Windows.")
    import ctypes

    try:
        from .desktop import cursor  # Phase 3 D4d: cursor hub moved to core/desktop/

        cursor._ensure_dpi_aware()
    except Exception:  # noqa: BLE001 — awareness is best-effort
        pass
    return ctypes.windll.user32


def _foreground_hwnd():
    """Handle of the foreground window, or None."""
    if not _is_windows():
        return None
    try:
        hwnd = _user32().GetForegroundWindow()
    except Exception:  # noqa: BLE001
        return None
    if type(hwnd) is int and hwnd > 0:
        return hwnd
    return None


def _title_of(hwnd) -> str:
    """Best-effort window title via control.py's reader."""
    try:
        from .desktop.control import _window_title  # Phase 3 D4a: control hub moved to core/desktop/

        raw = _window_title(_user32(), hwnd) or ""
        text = "".join(
            ch if ord(ch) >= 32 and ord(ch) != 127 and not 128 <= ord(ch) <= 159 and ch not in _HIDDEN_CHARS else " "
            for ch in str(raw))
        return " ".join(text.split())[:200]
    except Exception:  # noqa: BLE001
        return ""


def _window_rect(hwnd):
    """(left, top, right, bottom) of a window, or None."""
    if not _is_windows() or type(hwnd) is not int or hwnd <= 0:
        return None
    try:
        import ctypes
        from ctypes import wintypes

        rect = wintypes.RECT()
        if not _win32_ok(
                _user32().GetWindowRect(hwnd, ctypes.byref(rect))):
            return None
        result = (int(rect.left), int(rect.top),
                  int(rect.right), int(rect.bottom))
        if result[2] <= result[0] or result[3] <= result[1]:
            return None
        return result
    except Exception:  # noqa: BLE001
        return None


def _centre(rect):
    left, top, right, bottom = rect
    return (left + right) // 2, (top + bottom) // 2


def _monitors() -> list[dict]:
    """Monitors as dicts (index from 1, primary first): device name,
    full rect and work-area rect. Windows only; [] on any failure."""
    if not _is_windows():
        return []
    try:
        import ctypes
        from ctypes import wintypes

        user32 = _user32()

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                        ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class MONITORINFOEX(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT),
                        ("rcWork", RECT), ("dwFlags", wintypes.DWORD),
                        ("szDevice", wintypes.WCHAR * 32)]

        found: list[dict] = []
        callback_type = ctypes.WINFUNCTYPE(
            ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong,
            ctypes.POINTER(RECT), ctypes.c_double)

        def _collect(hmonitor, _hdc, _rect, _data):
            info = MONITORINFOEX()
            info.cbSize = ctypes.sizeof(MONITORINFOEX)
            if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
                r, w = info.rcMonitor, info.rcWork
                found.append({
                    "device": info.szDevice,
                    "primary": bool(info.dwFlags & 1),
                    "left": r.left, "top": r.top,
                    "right": r.right, "bottom": r.bottom,
                    "width": r.right - r.left, "height": r.bottom - r.top,
                    "work_left": w.left, "work_top": w.top,
                    "work_right": w.right, "work_bottom": w.bottom,
                })
            return 1

        user32.EnumDisplayMonitors(0, None, callback_type(_collect), 0)
        found.sort(key=lambda m: (not m["primary"], m["left"], m["top"]))
        for i, m in enumerate(found, start=1):
            m["index"] = i
        return found
    except Exception:  # noqa: BLE001
        return []


def _monitor_for_window(hwnd, monitors):
    """The monitor a window sits on: user32's own answer first
    (MonitorFromWindow), then centre containment, then primary."""
    if not monitors:
        return None
    try:
        import ctypes

        user32 = _user32()
        hmon = user32.MonitorFromWindow(hwnd, 2)  # DEFAULTTONEAREST
        if hmon:
            from ctypes import wintypes

            class RECT(ctypes.Structure):
                _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                            ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

            class MONITORINFOEX(ctypes.Structure):
                _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT),
                            ("rcWork", RECT), ("dwFlags", wintypes.DWORD),
                            ("szDevice", wintypes.WCHAR * 32)]

            info = MONITORINFOEX()
            info.cbSize = ctypes.sizeof(MONITORINFOEX)
            if user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
                for m in monitors:
                    if not isinstance(m, dict):
                        continue
                    if (m.get("device") == info.szDevice
                            and m.get("left") == info.rcMonitor.left
                            and m.get("top") == info.rcMonitor.top
                            and m.get("right") == info.rcMonitor.right
                            and m.get("bottom")
                            == info.rcMonitor.bottom):
                        return m
    except Exception:  # noqa: BLE001 — fall through to containment
        pass
    usable = [m for m in monitors if isinstance(m, dict)
              and all(type(m.get(k)) is int for k in
                      ("left", "top", "right", "bottom"))
              and m["right"] > m["left"]
              and m["bottom"] > m["top"]]
    if not usable:
        return None
    rect = _window_rect(hwnd)
    if rect is not None:
        cx, cy = _centre(rect)
        for m in usable:
            if m["left"] <= cx < m["right"] and m["top"] <= cy < m["bottom"]:
                return m
    for m in usable:
        if m.get("primary") is True:
            return m
    return usable[0]


def _pick_window(title_substring: str):
    """Identify-first window picking (the window_control discipline):
    (hwnd, title) for a unique match — an exact title beats substring
    matches — or (None, refusal) listing the candidates."""
    from .desktop.control import _enum_windows  # Phase 3 D4a: control hub moved to core/desktop/

    if title_substring is not None and not isinstance(
            title_substring, str):
        return None, ("Give part of the window's title as text so "
                      "I know which window to use.")
    needle = _match_key(title_substring)
    if not needle:
        return None, "Give part of the window's title so I know which window to use."
    raw_windows = _enum_windows()
    windows = []
    seen_hwnds = set()
    if isinstance(raw_windows, (list, tuple)):
        for entry in raw_windows:
            try:
                entry_hwnd, entry_title = entry
            except Exception:
                continue
            if type(entry_hwnd) is not int or entry_hwnd <= 0:
                continue
            if not isinstance(entry_title, str):
                continue
            if entry_hwnd in seen_hwnds:
                continue
            seen_hwnds.add(entry_hwnd)
            windows.append((entry_hwnd, entry_title))
    exact = [(h, t) for h, t in windows
             if _match_key(t) == needle]
    partial = [(h, t) for h, t in windows
               if needle in _match_key(t)]
    candidates = exact if exact else partial
    if not candidates:
        return None, (f"No window found with title containing "
                      f"'{_clean_spec(title_substring)}'.")
    if len(candidates) > 1:
        def _clean(t):
            text = "".join(
                ch if ord(ch) >= 32 and ord(ch) != 127 and not 128 <= ord(ch) <= 159 and ch not in _HIDDEN_CHARS else " "
                for ch in str(t or ""))
            return " ".join(text.split())[:200]

        listing = "; ".join(f"'{_clean(t)}'" for _h, t in candidates[:8])
        extra = f" (and {len(candidates) - 8} more)" if len(candidates) > 8 else ""
        return None, (f"'{_clean_spec(title_substring)}' matches {len(candidates)} windows: "
                      f"{listing}{extra}. Say the exact title so the wrong "
                      "window is never used.")
    return candidates[0], ""


# ---------------------------------------------------------------------------
# WINDOW SNAP — exact halves/quarters of the active window's monitor
# ---------------------------------------------------------------------------

_SNAP_POSITIONS = ("left", "right", "top-left", "top-right",
                   "bottom-left", "bottom-right", "maximise")


def _valid_monitor(mon) -> bool:
    if not isinstance(mon, dict):
        return False
    if type(mon.get("index")) is not int or mon["index"] < 1:
        return False
    if not isinstance(mon.get("device"), str):
        return False
    fields = ("left", "top", "right", "bottom", "width", "height",
              "work_left", "work_top", "work_right", "work_bottom")
    if not all(type(mon.get(k)) is int
               and abs(mon[k]) <= 1000000 for k in fields):
        return False
    return (mon["right"] > mon["left"]
            and mon["bottom"] > mon["top"]
            and mon["width"] > 0 and mon["height"] > 0
            and mon["left"] - 16 <= mon["work_left"]
            < mon["work_right"] <= mon["right"] + 16
            and mon["top"] - 16 <= mon["work_top"]
            < mon["work_bottom"] <= mon["bottom"] + 16)


def _snap_rect(position: str, mon: dict):
    """Target (left, top, right, bottom) inside the monitor's work
    area (the part of the screen the taskbar doesn't cover)."""
    wl, wt = mon["work_left"], mon["work_top"]
    wr, wb = mon["work_right"], mon["work_bottom"]
    mid_x, mid_y = (wl + wr) // 2, (wt + wb) // 2
    table = {
        "left": (wl, wt, mid_x, wb),
        "right": (mid_x, wt, wr, wb),
        "top-left": (wl, wt, mid_x, mid_y),
        "top-right": (mid_x, wt, wr, mid_y),
        "bottom-left": (wl, mid_y, mid_x, wb),
        "bottom-right": (mid_x, mid_y, wr, wb),
    }
    return table[position]


def window_snap(position: str) -> str:
    """Snap the active window to a half/quarter of its screen, or maximise it."""
    pos = position.strip().lower() if isinstance(position, str) else ""
    if pos == "maximize":  # accept the US spelling for the same slot
        pos = "maximise"
    if pos not in _SNAP_POSITIONS:
        shown = _clean_spec(position) if position is not None else "None"
        return (f"Unknown snap position: '{shown}'. Use one of: "
                f"{', '.join(_SNAP_POSITIONS)}.")
    if not _is_windows():
        return f"Snapping windows uses Windows window APIs — {_NOT_WINDOWS}"
    blocked = _input_blocked()
    if blocked:
        return blocked
    try:
        user32 = _user32()
        hwnd = _foreground_hwnd()
        if not hwnd:
            return "No window is currently in focus, so there's nothing to snap."
        title = _clean_spec(_title_of(hwnd)) or "(untitled window)"
        monitors = _monitors()
        if not monitors:
            return "Could not read the monitor list, so I can't place the window exactly."
        mon = _monitor_for_window(hwnd, monitors)
        if not _valid_monitor(mon):
            return "Could not tell which monitor the window is on, or read its geometry, so it was not snapped."
        SW_MAXIMIZE, SW_RESTORE = 3, 9
        if pos == "maximise":
            try:
                if _win32_flag(user32.IsIconic(hwnd)) is True:
                    user32.ShowWindow(hwnd, SW_RESTORE)
            except Exception:  # noqa: BLE001
                pass
            user32.ShowWindow(hwnd, SW_MAXIMIZE)
            zoomed = None
            iconic = None
            try:
                zoomed = _win32_flag(user32.IsZoomed(hwnd))
            except Exception:  # noqa: BLE001
                zoomed = None
            try:
                iconic = _win32_flag(user32.IsIconic(hwnd))
            except Exception:  # noqa: BLE001
                iconic = None
            if zoomed is False or iconic is True:
                return (f"Sent maximise to '{title}', but it does not "
                        "appear maximised — the app may refuse resizing.")
            if zoomed is None or iconic is None:
                # B-04: the old code only treated False as failure,
                # so a verification that never ran (None) fell
                # through to "Maximised ..." — success requires the
                # read-back to actually say True.
                return (f"Sent maximise to '{title}', but the "
                        "maximised state couldn't be read back to "
                        "confirm it took — check the window before "
                        "relying on it.")
            return (f"Maximised '{title}' on monitor {mon['index']} "
                    f"({mon['width']}×{mon['height']}).")
        left, top, right, bottom = _snap_rect(pos, mon)
        if right - left < 80 or bottom - top < 60:
            return (f"Monitor {mon['index']} is too small to snap "
                    f"'{title}' to the {pos} at a usable size, so "
                    "it was not snapped.")
        # A maximised or minimised window must be restored before
        # SetWindowPos geometry means anything.
        try:
            zoomed = _win32_flag(user32.IsZoomed(hwnd))
            iconic = _win32_flag(user32.IsIconic(hwnd))
            if zoomed is None or iconic is None:
                return (f"Could not read whether '{title}' is "
                        "minimised or maximised, so it was not "
                        "snapped.")
            if zoomed or iconic:
                user32.ShowWindow(hwnd, SW_RESTORE)
                zoomed = _win32_flag(user32.IsZoomed(hwnd))
                iconic = _win32_flag(user32.IsIconic(hwnd))
                if zoomed is not False or iconic is not False:
                    return (f"'{title}' could not be restored "
                            "from its minimised or maximised "
                            "state, so it was not snapped.")
        except Exception:  # noqa: BLE001
            return (f"Could not read whether '{title}' is "
                    "minimised or maximised, so it was not "
                    "snapped.")
        SWP_NOZORDER = 0x0004
        if not _win32_ok(user32.SetWindowPos(
                hwnd, 0, left, top, right - left, bottom - top,
                SWP_NOZORDER)):
            return f"Windows refused to move '{title}'."
        try:
            if _win32_flag(user32.IsIconic(hwnd)) is not False:
                return (f"I asked Windows to snap '{title}' to "
                        f"the {pos} of monitor {mon['index']}, "
                        "but it is still minimised, so the snap "
                        "did not take.")
        except Exception:  # noqa: BLE001
            return (f"I asked Windows to snap '{title}' to the "
                    f"{pos} of monitor {mon['index']}, but its "
                    "minimised state could not be read back.")
        actual = _window_rect(hwnd)
        if actual is None:
            # B-05: the old code skipped the mismatch check entirely
            # when the read-back failed, then claimed the exact
            # target coordinates — a failed read-back is unconfirmed,
            # never a success.
            return (f"I asked Windows to snap '{title}' to the {pos} "
                    f"of monitor {mon['index']}, but its position "
                    "couldn't be read back to confirm it landed "
                    "there — check the window before relying on it.")
        al, at, ar, ab = actual
        if (abs(al - left) > 2 or abs(at - top) > 2
                or abs(ar - right) > 2 or abs(ab - bottom) > 2):
            return (f"I asked Windows to snap '{title}' to the {pos} "
                    f"of monitor {mon['index']}, but it actually sits "
                    f"at ({al}, {at})–({ar}, {ab}) instead of "
                    f"({left}, {top})–({right}, {bottom}) — the app "
                    "may enforce its own size or position.")
        where = "left half" if pos == "left" else \
            "right half" if pos == "right" else f"{pos} quarter"
        return (f"Snapped '{title}' to the {where} of monitor "
                f"{mon['index']} — it now covers ({left}, {top}) to "
                f"({right}, {bottom}) on the {mon['width']}×{mon['height']} "
                "screen.")
    except Exception as e:  # noqa: BLE001
        return f"Could not snap the window: {_clean_spec(e)}"


# ---------------------------------------------------------------------------
# MOVE WINDOW TO MONITOR — the active window, keeping its relative
# place and size, the way Shift+Win+arrow behaves
# ---------------------------------------------------------------------------


def _match_key(text) -> str:
    import unicodedata

    cleaned = "".join(
        ch if ord(ch) >= 32 and ord(ch) != 127
        and not 128 <= ord(ch) <= 159
        and ch not in _HIDDEN_CHARS else " "
        for ch in str(text or ""))
    return " ".join(
        unicodedata.normalize("NFC", cleaned).casefold().split())


def _clean_spec(spec) -> str:
    text = "".join(
        ch if ord(ch) >= 32 and ord(ch) != 127 and not 128 <= ord(ch) <= 159 and ch not in _HIDDEN_CHARS else " "
        for ch in str(spec or ""))
    return " ".join(text.split())[:200]


def _resolve_monitor(spec: str, monitors, current):
    """(monitor, error): 'next' cycles, a number picks by index,
    'main'/'primary' picks the main screen, anything else is a
    fragment matched against device names."""
    text = _match_key(spec) if isinstance(spec, str) else ""
    usable = []
    used_indices = set()
    if isinstance(monitors, (list, tuple)):
        for entry in monitors:
            if not isinstance(entry, dict):
                continue
            if not isinstance(entry.get("device"), str):
                continue
            if not all(type(entry.get(k)) is int for k in
                       ("width", "height")):
                continue
            if entry["width"] <= 0 or entry["height"] <= 0:
                continue
            index = entry.get("index")
            if type(index) is not int or index < 1 \
                    or index in used_indices:
                index = 1
                while index in used_indices:
                    index += 1
            used_indices.add(index)
            usable.append({**entry, "index": index})
    if not usable:
        return None, "Could not read the monitor list."
    monitors = usable
    current_index = current.get("index") if isinstance(
        current, dict) else None
    positions = [m["index"] for m in monitors]
    if current_index not in positions:
        current_pos = 0
    else:
        current_pos = positions.index(current_index)
    if isinstance(spec, str) and spec.strip() and not text:
        return None, ("That monitor name has no visible "
                      "characters, so nothing was moved.")
    if not text or text == "next":
        return monitors[(current_pos + 1) % len(monitors)], ""
    if text in ("previous", "prev", "back"):
        return monitors[(current_pos - 1) % len(monitors)], ""
    if text in ("main", "primary"):
        for m in monitors:
            if m.get("primary") is True:
                return m, ""
        return monitors[0], ""
    listing = "; ".join(
        f"{m['index']}: {_clean_spec(m['device'])} "
        f"({m['width']}x{m['height']})"
        for m in monitors[:20])
    if len(monitors) > 20:
        listing += f"; and {len(monitors) - 20} more"
    if text.isascii() and text.isdigit() and len(text) <= 9:
        idx = int(text)
        for m in monitors:
            if m["index"] == idx:
                return m, ""
        return None, (f"There is no monitor {idx} — this PC has "
                      f"{len(monitors)} monitor(s): {listing}.")
    matches = [m for m in monitors
               if text in _match_key(m["device"])
               or text == f"monitor {m['index']}"]
    if len(matches) == 1:
        return matches[0], ""
    if not matches:
        return None, (f"No monitor matches "
                      f"'{_clean_spec(spec)}'. Monitors: {listing}.")
    return None, (f"'{_clean_spec(spec)}' matches more than one monitor. "
                  f"Monitors: {listing}.")


def move_window_to_monitor(monitor: str = "next") -> str:
    """Move the active window to another monitor ('next', a number, or a name)."""
    if monitor is not None and not isinstance(monitor, str):
        return ("Which monitor? Give 'next', a monitor number, "
                "'main', or part of its name — nothing was moved.")
    if not _is_windows():
        return f"Moving windows between monitors uses Windows APIs — {_NOT_WINDOWS}"
    blocked = _input_blocked()
    if blocked:
        return blocked
    try:
        user32 = _user32()
        hwnd = _foreground_hwnd()
        if not hwnd:
            return "No window is currently in focus, so there's nothing to move."
        title = _clean_spec(_title_of(hwnd)) or "(untitled window)"
        monitors = _monitors()
        if not monitors:
            return "Could not read the monitor list, so the window was not moved."
        if len(monitors) < 2:
            m = monitors[0]
            if not _valid_monitor(m):
                return "Could not tell which monitor the window is on, or read its geometry, so it was not moved."
            return (f"There's only one monitor connected ({_clean_spec(m['device'])}, "
                    f"{m['width']}×{m['height']}), so '{title}' has "
                    "nowhere to move to.")
        current = _monitor_for_window(hwnd, monitors)
        if not _valid_monitor(current):
            return "Could not tell which monitor the window is on, or read its geometry, so it was not moved."
        target, err = _resolve_monitor(monitor, monitors, current)
        if target is None:
            return err
        if not _valid_monitor(target):
            return "Could not tell which monitor the window is on, or read its geometry, so it was not moved."
        if target["index"] == current["index"]:
            return f"'{title}' is already on monitor {target['index']} ({_clean_spec(target['device'])})."
        rect = _window_rect(hwnd)
        if rect is None:
            return f"Could not read the position of '{title}', so it was not moved."
        was_zoomed = False
        try:
            zoomed = _win32_flag(user32.IsZoomed(hwnd))
            iconic = _win32_flag(user32.IsIconic(hwnd))
            if zoomed is None or iconic is None:
                return (f"Could not read whether '{title}' is "
                        "minimised or maximised, so it was not "
                        "moved.")
            was_zoomed = zoomed
            if was_zoomed or iconic:
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                if (_win32_flag(user32.IsZoomed(hwnd)) is not False
                        or _win32_flag(user32.IsIconic(hwnd))
                        is not False):
                    return (f"'{title}' could not be restored "
                            "from its minimised or maximised "
                            "state, so it was not moved.")
                rect = _window_rect(hwnd) or rect
        except Exception:  # noqa: BLE001
            return (f"Could not read whether '{title}' is "
                    "minimised or maximised, so it was not moved.")
        wl, wt, wr, wb = rect
        win_w, win_h = max(40, wr - wl), max(40, wb - wt)
        cur_w = max(1, current["work_right"] - current["work_left"])
        cur_h = max(1, current["work_bottom"] - current["work_top"])
        tgt_w = target["work_right"] - target["work_left"]
        tgt_h = target["work_bottom"] - target["work_top"]
        new_w = min(tgt_w, max(80, round(win_w * tgt_w / cur_w)))
        new_h = min(tgt_h, max(60, round(win_h * tgt_h / cur_h)))
        rel_x = (wl - current["work_left"]) / cur_w
        rel_y = (wt - current["work_top"]) / cur_h
        new_l = target["work_left"] + round(rel_x * max(0, tgt_w - new_w))
        new_t = target["work_top"] + round(rel_y * max(0, tgt_h - new_h))
        new_l = min(max(new_l, target["work_left"]),
                    target["work_right"] - new_w)
        new_t = min(max(new_t, target["work_top"]),
                    target["work_bottom"] - new_h)
        SWP_NOZORDER = 0x0004
        if not _win32_ok(user32.SetWindowPos(
                hwnd, 0, new_l, new_t, new_w, new_h,
                SWP_NOZORDER)):
            return f"Windows refused to move '{title}'."
        maximised_there = False
        if was_zoomed:
            user32.ShowWindow(hwnd, 3)  # SW_MAXIMIZE on the new screen
            try:
                maximised_there = (
                    _win32_flag(user32.IsZoomed(hwnd)) is True
                    and _win32_flag(user32.IsIconic(hwnd)) is False)
            except Exception:  # noqa: BLE001
                maximised_there = False
        actual = _window_rect(hwnd)
        if actual is None:
            # B-05: same shape as the snap branch — a failed
            # read-back used to fall through to "Moved ...", claiming
            # a landing that was never observed.
            return (f"I asked Windows to move '{title}' to monitor "
                    f"{target['index']}, but its position couldn't be "
                    "read back to confirm it landed there — check the "
                    "window before relying on it.")
        try:
            if _win32_flag(user32.IsIconic(hwnd)) is not False:
                return (f"I asked Windows to move '{title}' to "
                        f"monitor {target['index']}, but it is "
                        "still minimised, so the move did not "
                        "take.")
        except Exception:  # noqa: BLE001
            return (f"I asked Windows to move '{title}' to "
                    f"monitor {target['index']}, but its "
                    "minimised state could not be read back.")
        acx, acy = _centre(actual)
        if not (target["left"] <= acx < target["right"]
                and target["top"] <= acy < target["bottom"]):
            al, at, ar, ab = actual
            return (f"I asked Windows to move '{title}' to monitor "
                    f"{target['index']}, but it actually sits at "
                    f"({al}, {at})–({ar}, {ab}), which is not on "
                    "that screen — the move did not take.")
        note = (" and maximised there" if maximised_there
                else " but it could not be maximised there again"
                if was_zoomed else "")
        return (f"Moved '{title}' from monitor {current['index']} to "
                f"monitor {target['index']} ({_clean_spec(target['device'])}, "
                f"{target['width']}×{target['height']}){note}.")
    except Exception as e:  # noqa: BLE001
        return f"Could not move the window: {_clean_spec(e)}"


# ---------------------------------------------------------------------------
# WINDOW PIN TOGGLE ALL — unpin every always-on-top window at once
# ---------------------------------------------------------------------------

_GWL_EXSTYLE = -20
_WS_EX_TOPMOST = 0x00000008
_HWND_NOTOPMOST = -2


def window_pin_toggle_all() -> str:
    """Unpin every always-on-top window in one call."""
    if not _is_windows():
        return f"Window layering uses Windows APIs — {_NOT_WINDOWS}"
    blocked = _input_blocked()
    if blocked:
        return blocked
    try:
        import ctypes

        from .desktop.control import _enum_windows  # Phase 3 D4a: control hub moved to core/desktop/

        user32 = _user32()
        try:
            user32.GetWindowLongW.restype = ctypes.c_long
        except Exception:  # noqa: BLE001
            pass
        SWP_FLAGS = 0x0002 | 0x0001 | 0x0010  # NOMOVE | NOSIZE | NOACTIVATE
        pinned = []
        unreadable = []
        raw_windows = _enum_windows()
        entries = []
        seen_hwnds = set()
        if isinstance(raw_windows, (list, tuple)):
            for entry in raw_windows:
                try:
                    entry_hwnd, entry_title = entry
                except Exception:
                    continue
                if type(entry_hwnd) is not int or entry_hwnd <= 0:
                    continue
                if entry_hwnd in seen_hwnds:
                    continue
                seen_hwnds.add(entry_hwnd)
                entries.append((entry_hwnd, entry_title))
        for hwnd, title in entries:
            try:
                style = user32.GetWindowLongW(hwnd, _GWL_EXSTYLE)
                if type(style) is not int:
                    raise RuntimeError("window style unreadable")
                if not style and not _win32_ok(
                        user32.IsWindow(hwnd)):
                    raise RuntimeError("window gone")
            except Exception:  # noqa: BLE001
                unreadable.append(title)
                continue
            if style & _WS_EX_TOPMOST:
                pinned.append((hwnd, title))
        if not pinned:
            if unreadable:
                return (f"No always-on-top windows could be "
                        f"confirmed, and {len(unreadable)} "
                        "window(s) could not be read at all, so "
                        "a pinned window may still be there - "
                        "check before relying on it.")
            return ("No always-on-top windows right now — nothing is "
                    "pinned above the other windows.")
        def _clean(t):
            text = "".join(
                ch if ord(ch) >= 32 and ord(ch) != 127 and not 128 <= ord(ch) <= 159 and ch not in _HIDDEN_CHARS else " "
                for ch in str(t or ""))
            return " ".join(text.split())[:200]

        unpinned, refused, unconfirmed = [], [], []
        for hwnd, title in pinned:
            title = _clean(title)
            try:
                ok = _win32_ok(user32.SetWindowPos(
                    hwnd, _HWND_NOTOPMOST, 0, 0, 0, 0, SWP_FLAGS))
            except Exception:
                refused.append(title)
                continue
            still = None
            try:
                style_now = user32.GetWindowLongW(
                    hwnd, _GWL_EXSTYLE)
                if type(style_now) is int:
                    still = bool(style_now & _WS_EX_TOPMOST)
            except Exception:  # noqa: BLE001
                still = None
            if ok and still is False:
                unpinned.append(title)
            elif still is None:
                # B-06: the old code counted an unreadable window
                # (still is None) as unpinned — a read-back that
                # never ran proves nothing. It is unconfirmed, not
                # unpinned and not refused.
                unconfirmed.append(title)
            else:
                refused.append(title)
        lines = []
        if unpinned:
            shown = ", ".join(f"'{t}'" for t in unpinned[:10])
            extra = (f" and {len(unpinned) - 10} more"
                     if len(unpinned) > 10 else "")
            lines.append(f"Unpinned {len(unpinned)} always-on-top "
                         f"window(s): {shown}{extra}. They'll now "
                         "layer like normal windows.")
        if unconfirmed:
            shown = ", ".join(f"'{t}'" for t in unconfirmed[:10])
            extra = (f" and {len(unconfirmed) - 10} more"
                     if len(unconfirmed) > 10 else "")
            lines.append(f"Couldn't confirm whether these "
                         f"{len(unconfirmed)} unpinned: "
                         f"{shown}{extra} — their state couldn't be "
                         "read back, so check them before relying "
                         "on it.")
        if refused:
            shown = ", ".join(f"'{t}'" for t in refused[:10])
            extra = (f" and {len(refused) - 10} more"
                     if len(refused) > 10 else "")
            lines.append(f"Windows refused to unpin "
                         f"{len(refused)}: {shown}{extra}.")
        if unreadable:
            lines.append(
                f"{len(unreadable)} window(s) could not be read "
                "at all, so a pinned window may still be there.")
        if not lines:
            return "No always-on-top windows could be unpinned."
        return " ".join(lines)
    except Exception as e:  # noqa: BLE001
        return f"Could not unpin the windows: {_clean_spec(e)}"


# ---------------------------------------------------------------------------
# DRAG FILE ONTO — from the file's Explorer folder onto a named window
# ---------------------------------------------------------------------------


def _root_window_at(x: int, y: int):
    """Root window handle owning the screen point, or None."""
    if not _is_windows():
        return None
    try:
        import ctypes
        from ctypes import wintypes

        user32 = _user32()
        hwnd = user32.WindowFromPoint(wintypes.POINT(int(x), int(y)))
        if not hwnd:
            return None
        root = user32.GetAncestor(hwnd, 2)  # GA_ROOT
        return root or hwnd
    except Exception:  # noqa: BLE001
        return None


def _find_item_centre(explorer_hwnd, names):
    """(centre, error): find an Explorer item by display name via
    UI Automation. Names are tried in order (full file name first,
    then the name without its extension — Explorer can show either).
    (None, None) means the scan ran and found nothing."""
    try:
        from pywinauto import Desktop
    except ImportError:
        return None, ("Finding the file's icon isn't available in this build "
                      "of VYUK — the UI Automation part didn't make "
                      "it into the package.")
    except Exception as e:  # noqa: BLE001
        return None, f"UI Automation could not be loaded ({e})."
    try:
        win = Desktop(backend="uia").window(handle=explorer_hwnd)
        elements = win.descendants()
    except Exception as e:  # noqa: BLE001
        return None, (f"Could not read the Explorer window's contents "
                      f"({e}) — it may have closed.")
    wanted = [n.lower() for n in names if n]
    for el in elements:
        try:
            info = el.element_info
            name = (info.name or "").strip().lower()
            if name not in wanted:
                continue
            rect = info.rectangle
            if rect is None:
                continue
            return ((int(rect.left) + int(rect.right)) // 2,
                    (int(rect.top) + int(rect.bottom)) // 2), None
        except Exception:  # noqa: BLE001 — element died mid-walk
            continue
    return None, None


def _pick_explorer_window(folder_name, target_names, enum_windows=None,
                          find_centre=None, deadline_s=3.0,
                          sleep_s=0.3):
    """(hwnd, centre, err, saw_window): the Explorer window VERIFIED
    to show the folder's target item — never a title-substring
    guess.

    Desktop programme D-08: the old code bound the FIRST window
    whose title merely contained the folder's leaf name, so two
    folders sharing a leaf name ("Reports" in two places) collided
    silently. Now every title candidate is checked for the target
    item itself — exact-title candidates before substring ones —
    and exactly one verified window binds. More than one verified
    window (the same file name in both same-named folders) refuses
    as ambiguous instead of guessing. A UIA error with no verified
    window surfaces at once (no pointless repoll); a window that
    died mid-scan never sinks a good binding found in the same
    pass. The seams default to control._enum_windows and this
    module's _find_item_centre, resolved at call time so tests can
    stub them. Never raises."""
    if enum_windows is None:
        try:
            from .desktop.control import _enum_windows as enum_windows  # Phase 3 D4a: control hub moved to core/desktop/
        except Exception:  # noqa: BLE001 — listing is best-effort
            return None, None, "Could not list windows.", False
    if find_centre is None:
        find_centre = _find_item_centre
    deadline = time.time() + deadline_s
    saw_window = False
    while True:
        candidates = []  # (priority, hwnd): exact titles first
        seen = set()
        try:
            windows = enum_windows()
        except Exception:  # noqa: BLE001 — a dead enumeration
            windows = []  # is "no window came up", not a crash
        for h, t in windows:
            if h in seen:
                continue
            if t == folder_name:
                candidates.append((0, h))
                seen.add(h)
            elif folder_name in t:
                candidates.append((1, h))
                seen.add(h)
        if candidates:
            saw_window = True
        candidates.sort(key=lambda c: c[0])  # stable: keeps
        # enumeration order within a priority tier
        verified = []
        first_err = None
        for _prio, h in candidates:
            try:
                centre, err = find_centre(h, target_names)
            except Exception:  # noqa: BLE001 — a dead window
                continue  # never sinks a good binding
            if err is not None:
                if first_err is None:
                    first_err = err
                continue
            if centre is not None:
                verified.append((h, centre))
        if len(verified) == 1:
            return verified[0][0], verified[0][1], None, True
        if len(verified) > 1:
            return (None, None,
                    f"More than one Explorer window shows a folder "
                    f"named '{folder_name}' containing an item named "
                    f"'{target_names[0] if target_names else ''}', so "
                    f"I won't guess which one holds the file — open "
                    f"the right folder yourself and ask again.",
                    True)
        if first_err is not None:
            return None, None, first_err, True
        if time.time() >= deadline:
            break
        time.sleep(sleep_s)
    return None, None, None, saw_window


def drag_file_onto(path: str, window: str) -> str:
    """Drag a file from its folder onto a named window/app."""
    if not path or not str(path).strip():
        return "No file path given."
    target_path = Path(str(path)).expanduser()
    if not target_path.exists():
        return f"That path doesn't exist: {target_path}"
    if not _is_windows():
        return f"Dragging files between windows uses Windows APIs — {_NOT_WINDOWS}"
    blocked = _input_blocked()
    if blocked:
        return blocked
    try:
        user32 = _user32()
        picked, err = _pick_window(window)
        if picked is None:
            return err
        hwnd, title = picked
        try:
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                time.sleep(0.3)
        except Exception:  # noqa: BLE001
            pass
        rect = _window_rect(hwnd)
        if rect is None:
            return f"Could not read the position of '{title}', so nothing was dragged."
        drop_x, drop_y = _centre(rect)
        folder = target_path.parent
        try:
            subprocess.Popen(["explorer.exe", f"/select,{target_path}"])
        except Exception as e:  # noqa: BLE001
            return f"Could not open Explorer at '{folder}': {e}"
        # Bind the Explorer window showing this folder — verified
        # by the target item itself, never by title alone (D-08:
        # same-leaf-name folders used to collide silently).
        explorer_hwnd, centre, err, saw_window = _pick_explorer_window(
            folder.name, [target_path.name, target_path.stem])
        if err:
            return err
        if explorer_hwnd is None:
            if not saw_window:
                return (f"I opened Explorer at '{folder}', but its window "
                        "didn't come up, so I couldn't find the file's "
                        "icon to drag.")
            return (f"Explorer is showing '{folder}', but I couldn't "
                    f"find an item named '{target_path.name}' in it — "
                    "the view may still be loading, or the name may "
                    "display differently.")
        item_x, item_y = centre
        covering = _root_window_at(drop_x, drop_y)
        if covering is not None and covering != hwnd:
            cover_title = _title_of(covering) or "another window"
            return (f"The middle of '{title}' is covered by "
                    f"'{cover_title}', so a drop there would land on "
                    "the wrong window. Arrange the two windows side "
                    "by side — the file and the target both visible — "
                    "and ask again.")
        abort = _drag_hold([(item_x, item_y), (drop_x, drop_y)], 1.2)
        if abort:
            if "aborted" in abort.lower():
                return f"{abort} (The file was released where the drag stopped.)"
            return abort
        # B13: the vision landing check asks the B5 backend whether
        # the dropped file is now open in the target window. Where
        # vision cannot read, the honestly-unverified return stands
        # exactly as before (same message) — the check costs nothing
        # in the lab, where no weights exist.
        from . import tool_outcome as _outcome  # B13: seam wiring

        return _outcome.hands_landing_check(
            "drag_file",
            f"the file '{target_path.name}' open in the '{title}' window",
            f"Dragged '{target_path.name}' from '{folder}' onto "
            f"'{title}' (dropped at ({drop_x}, {drop_y}), the "
            "middle of that window). Whether that app opened or "
            "imported the file is up to the app — check it to "
            "confirm.")
    except Exception as e:  # noqa: BLE001
        return f"Could not drag the file: {e}"


# SKILLS SPLIT PHASE A BATCH 2 INTENTIONAL (cycle-free cross-import):
# manip and capture import each other, so every module's own definitions
# precede its sibling imports — this import sits at the bottom, after all
# definitions, so importing in any order (facade-first or standalone) works.
from .skills_hands3_capture_scroll import _NOT_WINDOWS, _drag_hold, _input_blocked
