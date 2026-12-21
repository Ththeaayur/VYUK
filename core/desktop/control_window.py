"""control_window concern extracted from core/control.py (refactor Phase 1 step 4). Behaviour identical; every name here stays importable from core/control."""

from .control_base import (_DATA_DIR, _is_windows, _routed_backend, _truncate, _input_blocked)
from .control_gesture import (_GESTURE_TAKEOVER_PX, _GESTURE_POLL_S, _GESTURE_REASON, _gesture_lock, _gesture_depth, _gesture_expected, _gesture_watcher, _gesture_position_reader, _gesture_trip_fn, _read_gesture_mouse_pos, _trip_for_gesture, gesture_active, _note_synthetic_mouse_pos, check_gesture_takeover, _gesture_watch_loop, _begin_assistant_gesture, _end_assistant_gesture, assistant_gesture, _foreground_title, _foreground_elevated, _foreground_is_shell, _note_input_pressed, _note_input_released, _expected_lock, _expected_foreground, _foreground_identity_fn, _foreground_identity, note_expected_foreground, get_expected_foreground, clear_expected_foreground, set_expected_foreground, _foreground_label, _foreground_matches, _expectation_refusal, _last_input_tick, _tick_is_newer)


_HIDDEN_CHARS = frozenset(chr(c) for c in (0x00ad, 0x061c, 0x180e, 0x200b, 0x200c, 0x200d, 0x200e, 0x200f, 0x202a, 0x202b, 0x202c, 0x202d, 0x202e, 0x2060, 0x2061, 0x2062, 0x2063, 0x2064, 0x2066, 0x2067, 0x2068, 0x2069, 0xfeff))


def _win32_flag(value):
    if value is True or (type(value) is int and value != 0):
        return True
    if value is False or (type(value) is int and value == 0):
        return False
    return None


def _is_listable_window(user32, dwmapi, hwnd) -> bool:
    try:
        visible = user32.IsWindowVisible(hwnd)
        if visible is not True and not (
                type(visible) is int and visible != 0):
            return False
    except Exception:
        return False
    try:
        exstyle = user32.GetWindowLongW(hwnd, -20)
        if type(exstyle) is not int:
            return False
        if exstyle & 0x00000080 and not exstyle & 0x00040000:
            return False
    except Exception:
        pass
    if dwmapi is not None:
        try:
            import ctypes

            cloaked = ctypes.c_int(0)
            result = dwmapi.DwmGetWindowAttribute(
                hwnd, 14, ctypes.byref(cloaked),
                ctypes.sizeof(cloaked))
            if type(result) is int and result == 0 and cloaked.value:
                return False
        except Exception:
            pass
    return True


def _enum_windows():
    """Return [(hwnd, title)] for visible titled windows. Windows only.

    Mac Phase 1: the platform backend serves darwin/linux above, so
    this body only runs on Windows — or when the backend seam itself
    fails, in which case refuse honestly instead of raising a bare
    AttributeError for ctypes.windll. Windows behaviour is unchanged.
    """
    _backend = _routed_backend()  # v5.50 (items 41/42)
    if _backend is not None:
        return _backend.enum_windows()
    if not _is_windows():
        raise RuntimeError(
            "Window listing uses Windows display APIs — "
            "this system is not Windows.")
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    try:
        dwmapi = ctypes.windll.dwmapi
    except Exception:
        dwmapi = None
    results = []
    seen = set()
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lparam):
        if hwnd in seen:
            return True
        if _is_listable_window(user32, dwmapi, hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            if length:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                if buf.value:
                    seen.add(hwnd)
                    results.append((hwnd, buf.value))
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return results


def _window_title(user32, hwnd) -> str:
    """Best-effort title lookup for one hwnd via user32 ("" on any
    failure). Used to name the window that actually holds focus when
    a focus request is refused (H2)."""
    try:
        import ctypes

        length = user32.GetWindowTextLengthW(hwnd)
        if not length:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value or ""
    except Exception:  # noqa: BLE001
        return ""


def _clean_title(title) -> str:
    text = "".join(
        ch if ord(ch) >= 32 and ord(ch) != 127 and not 128 <= ord(ch) <= 159 and ch not in _HIDDEN_CHARS else " "
        for ch in str(title or ""))
    return " ".join(text.split())[:200]

def _match_key(text) -> str:
    import unicodedata

    cleaned = "".join(
        ch if ord(ch) >= 32 and ord(ch) != 127
        and not 128 <= ord(ch) <= 159
        and ch not in _HIDDEN_CHARS else " "
        for ch in str(text or ""))
    return " ".join(
        unicodedata.normalize("NFC", cleaned).casefold().split())


def virtual_desktop(action: str, title_substring: str = "") -> str:
    """Virtual-desktop verbs (v5.59, HA-5, pyvda — MIT, lazy,
    optional) through core/desktop/desktop.py's dispatch.

    This is the plain-Python entry point for the desktop verbs;
    window_control below routes its desktop_* actions here, so
    the model reaches them through that existing tool (and
    through use_toolbox's call to it) once the shipped
    window_control enum names the desktop actions — see
    desktop.py's docstring for why the enum step is the
    coordinator's, not this wave's. Actions: desktop_list,
    desktop_switch (title_substring = a desktop number or name),
    desktop_move ("Window title @2" / "Window title @Name"),
    desktop_pin, desktop_unpin. Never raises."""
    try:
        from . import desktop as _desktop_v559  # Phase 3 D2b: file now in core/desktop/ — . import binds the same desktop module (desktop_action lives on the module)

        return _desktop_v559.desktop_action(action, title_substring)
    except Exception as e:  # noqa: BLE001
        return f"Virtual desktop control failed: {_clean_title(e)}"


def _window_geometry_args(action, left, top, width, height):
    """Validate move/resize geometry args.

    Returns (geometry dict, None) or (None, refusal string).
    Move needs left + top (width/height optional, for a
    move-and-resize in one call); resize needs width + height.
    A half-given pair is refused — the wrapper must never be
    asked to move a window to a half-specified place."""
    def _as_int(name, value):
        if isinstance(value, bool):
            return None, (f"Window '{action}' needs whole-number "
                          f"coordinates — {name} is not a number.")
        if isinstance(value, int):
            if abs(value) > 65536:
                return None, (f"Window '{action}' {name} must be "
                              "between -65536 and 65536.")
            return value, None
        if isinstance(value, float) and value.is_integer() \
                and abs(value) <= 65536:
            return int(value), None
        return None, (f"Window '{action}' needs whole-number "
                      f"coordinates — {name} "
                      f"{_clean_title(value)!r} is not a number.")

    left_v, top_v, width_v, height_v = None, None, None, None
    if action == "move":
        if left is None or top is None:
            return None, (f"Window 'move' needs left and top "
                          "(and optionally width and height) — "
                          "give them as numbers.")
        left_v, err = _as_int("left", left)
        if err:
            return None, err
        top_v, err = _as_int("top", top)
        if err:
            return None, err
    if action in ("move", "resize"):
        if (width is None) != (height is None):
            return None, (f"Window '{action}' needs both width and "
                          "height together — give both, or neither.")
        if width is not None:
            width_v, err = _as_int("width", width)
            if err:
                return None, err
            height_v, err = _as_int("height", height)
            if err:
                return None, err
            if width_v <= 0 or height_v <= 0:
                return None, (f"Window '{action}' needs a positive "
                              f"width and height (got {width_v}x"
                              f"{height_v}).")
            if width_v > 65536 or height_v > 65536:
                return None, (f"Window '{action}' width and height "
                              "must be at most 65536 pixels "
                              f"(got {width_v}x{height_v}).")
    if left_v is not None and not -65536 <= left_v <= 65536:
        return None, (f"Window '{action}' left must be between "
                      f"-65536 and 65536 (got {left_v}).")
    if top_v is not None and not -65536 <= top_v <= 65536:
        return None, (f"Window '{action}' top must be between "
                      f"-65536 and 65536 (got {top_v}).")
    if action == "resize" and (width_v is None or height_v is None):
        return None, ("Window 'resize' needs width and height — "
                      "give them as numbers.")
    return {"left": left_v, "top": top_v,
            "width": width_v, "height": height_v}, None


def window_control(action: str, title_substring: str = "",
                     left=None, top=None, width=None, height=None) -> str:
    """List/focus/minimize/maximize/close/move/resize windows by title substring. Windows only.

    v5.59 (HA-5): desktop_list / desktop_switch / desktop_move /
    desktop_pin / desktop_unpin ride this same dispatcher (their
    implementation is core/desktop/desktop.py, pyvda, MIT, lazy and
    optional).

    Phase 9a: move / resize ride the same dispatcher, routed to
    the existing pywinctl_wrapper.move / resize (which read the
    geometry back — no move claims success without it). Move
    needs left + top (width/height optional, to move-and-
    resize in one call); resize needs width + height.

    Acting actions follow the identify-first discipline (H1):
    matches are enumerated before anything is touched, an exact
    title match beats substring matches, and several matches mean a
    refusal listing the candidates — never a silent first match.
    Receipts are verified against the OS where a check exists (H2):
    focus is read back with GetForegroundWindow, minimize/maximize
    with IsIconic/IsZoomed, and close polls IsWindow because
    WM_CLOSE is only a request the app may defer."""
    if not isinstance(action, str):
        return ("Unknown window action. Use one of: list, focus, "
                "minimize, maximize, close, move, resize.")
    if title_substring is not None and not isinstance(
            title_substring, str):
        return ("Window title match must be text — nothing was "
                "changed.")
    _backend = _routed_backend()  # v5.50 (items 41/42)
    if _backend is not None:
        if action.strip().lower() in (
                "move", "resize", "desktop_list", "desktop_switch",
                "desktop_move", "desktop_pin", "desktop_unpin"):
            return (
                f"Window '{action.strip().lower()}' is only "
                "available on Windows — this system is not "
                "Windows, so no windows were touched.")
        return _backend.window_control(action, title_substring=title_substring)
    action = action.strip().lower()
    valid = ("list", "focus", "minimize", "maximize", "close",
             "move", "resize",
             "desktop_list", "desktop_switch", "desktop_move",
             "desktop_pin", "desktop_unpin")
    if action not in valid:
        return (f"Unknown window action: '{_clean_title(action)}'. "
                f"Use one of: {', '.join(valid)}.")
    if action.startswith("desktop_"):
        # HA-5 branch: desktop_list is a read (no failsafe gate,
        # like list); the acting desktop verbs stop when the
        # failsafe has tripped, like every other acting hand.
        if action != "desktop_list":
            blocked = _input_blocked()
            if blocked:
                return blocked
        return virtual_desktop(action, title_substring)
    if not _is_windows():
        return "Window control is only available on Windows — this system is not Windows, so no windows were touched."
    try:
        import ctypes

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
        if action == "list":
            if not windows:
                return "No visible windows with titles were found."
            try:
                list_user32 = ctypes.windll.user32
            except Exception:
                list_user32 = None
            list_fg = None
            try:
                if list_user32 is not None:
                    list_fg = list_user32.GetForegroundWindow()
            except Exception:
                list_fg = None
            lines = []
            for _hwnd, title in windows[:50]:
                marks = []
                if type(list_fg) is int and _hwnd == list_fg:
                    marks.append("currently focused")
                try:
                    if list_user32 is not None and _win32_flag(list_user32.IsIconic(_hwnd)) is True:
                        marks.append("minimized")
                except Exception:
                    pass
                suffix = f" ({', '.join(marks)})" if marks else ""
                lines.append(f"• {_clean_title(title)}{suffix}")
            # H11: the 50-line cap is stated, like every sibling list.
            header = f"Open windows ({len(windows)}):"
            if len(windows) > 50:
                header = f"Open windows ({len(windows)}, showing first 50):"
            return (header + "\n" + "\n".join(lines)
                    + "\n(Windows on other virtual desktops "
                      "are not listed.)")

        # Acting actions stop when the failsafe has tripped (H12) —
        # the same rule the input hands in this module follow.
        blocked = _input_blocked()
        if blocked:
            return blocked

        needle = _match_key(title_substring)
        needle_echo = _clean_title(title_substring)
        if not needle:
            return f"Window '{action}' needs a title_substring to match a window."
        # user32 is fetched defensively: move/resize go through
        # the pywinctl wrapper and never touch it, so a missing
        # user32 must not sink them — but the focus/minimize/
        # maximize/close branches below still need it (on real
        # Windows it is always there).
        try:
            user32 = ctypes.windll.user32
        except Exception:  # noqa: BLE001 — non-Windows / headless
            user32 = None
        titles = {h: t for h, t in windows}
        fg_hwnd = None
        try:
            fg_hwnd = user32.GetForegroundWindow() if user32 else None
        except Exception:  # noqa: BLE001 — best-effort read-back
            fg_hwnd = None

        # H1: enumerate first. Exact-title matches win over substring
        # matches; anything beyond a single candidate is a refusal.
        exact = [(h, t) for h, t in windows if _match_key(t) == needle]
        partial = [(h, t) for h, t in windows if needle in _match_key(t)]
        candidates = exact if exact else partial
        if not candidates:
            return f"No window found with title containing '{needle_echo}'."
        if len(candidates) > 1:
            lines = []
            for i, (h, t) in enumerate(candidates[:20], 1):
                marks = []
                if type(fg_hwnd) is int and h == fg_hwnd:
                    marks.append("currently focused")
                try:
                    if user32 is not None and _win32_flag(user32.IsIconic(h)) is True:
                        marks.append("minimized")
                except Exception:
                    pass
                mark = f" ({', '.join(marks)})" if marks else ""
                lines.append(f"{i}. {_clean_title(t)}{mark}")
            if len(candidates) > 20:
                lines.append(
                    f"... and {len(candidates) - 20} more")
            kind = "with that exact title" if exact else "containing that text"
            if exact:
                advice = ("\nThose windows share the identical title, so "
                          "the title alone cannot tell them apart — focus "
                          "or minimize all but the right one yourself, "
                          "then ask again.")
            else:
                advice = ("\nAsk again with the exact full title of "
                          "the right window.")
            return (
                f"{len(candidates)} windows match '{needle_echo}' ({kind}) — "
                "I won't guess which one to act on. The rule: I act only on a "
                "unique match or a single exact-title match.\n"
                + "\n".join(lines)
                + advice
            )
        hwnd, title = candidates[0]
        title = _clean_title(title)
        if exact:
            match_note = " (exact title match)"
            if len(partial) > 1:
                match_note += (
                    f"; {len(partial) - 1} other window(s) also contain "
                    f"'{needle_echo}' and were left alone"
                )
        else:
            match_note = f" (only match for '{needle_echo}')"
        if action in ("move", "resize"):
            # Phase 9a: routed to the existing wrapper, which
            # reads the geometry back — the receipt is the
            # wrapper's, not a claim. Same identify-first
            # discipline as every acting verb above.
            geometry, problem = _window_geometry_args(
                action, left, top, width, height)
            if problem:
                return problem
            from . import pywinctl_wrapper as _pw

            if action == "move":
                result = _pw.move(hwnd, geometry["left"],
                                  geometry["top"],
                                  geometry["width"],
                                  geometry["height"])
            else:
                result = _pw.resize(hwnd, geometry["width"],
                                    geometry["height"])
            if not isinstance(result, dict) \
                    or result.get("ok") is not True:
                reason = (result.get("reason")
                          if isinstance(result, dict) else None)
                return (f"Could not {action} '{title}': "
                        f"{_clean_title(reason) or 'unknown error'}.")
            g = result.get("geometry")
            if not isinstance(g, dict) or not all(
                    type(g.get(k)) is int
                    and abs(g[k]) <= 1000000
                    for k in ("left", "top", "width", "height")):
                return (f"Sent {action} to '{title}', but its "
                        "position could not be read back to "
                        "confirm it landed there.")
            placed = (f"({g['left']}, {g['top']}, "
                      f"{g['width']}x{g['height']})")
            verb = "Moved" if action == "move" else "Resized"
            return f"{verb} window: {title}{match_note} — now at {placed}."
        SW_RESTORE, SW_MINIMIZE, SW_MAXIMIZE, WM_CLOSE = 9, 6, 3, 0x0010
        if action == "focus":
            was_iconic = None
            was_zoomed = None
            try:
                was_iconic = _win32_flag(user32.IsIconic(hwnd))
            except Exception:  # noqa: BLE001
                was_iconic = None
            try:
                was_zoomed = _win32_flag(user32.IsZoomed(hwnd))
            except Exception:  # noqa: BLE001
                was_zoomed = None
            if type(fg_hwnd) is int and fg_hwnd == hwnd \
                    and was_iconic is False:
                return (f"'{title}' is already the focused "
                        f"window{match_note}.")
            if was_iconic or (was_iconic is None
                              and was_zoomed is not True):
                user32.ShowWindow(hwnd, SW_RESTORE)
            sent = user32.SetForegroundWindow(hwnd)
            # H2: SetForegroundWindow routinely fails under Windows
            # foreground-lock rules (the taskbar button flashes
            # instead) — verify before claiming focus moved.
            now_fg = None
            try:
                now_fg = user32.GetForegroundWindow()
            except Exception:  # noqa: BLE001
                now_fg = None
            if now_fg is not None and now_fg != hwnd:
                if now_fg:
                    holder = _clean_title(
                        titles.get(now_fg)
                        or _window_title(user32, now_fg))
                    holder_txt = f"'{holder}'" if holder else "another window"
                else:
                    holder_txt = "no window at all"
                return (
                    "Focus was refused by Windows: "
                    f"'{title}' did not become the foreground window — focus "
                    f"is still on {holder_txt}. (Windows limits which apps "
                    "may steal focus; clicking the window or its taskbar "
                    "button will focus it.)"
                )
            if now_fg is None and not sent:
                return (
                    "Focus was refused by Windows: SetForegroundWindow "
                    f"reported failure for '{title}', and the foreground "
                    "window could not be read back to confirm otherwise."
                )
            # Tier 5 L16: an unreadable foreground is unverified,
            # not success — the old code fell through to "Focused
            # window" when GetForegroundWindow() returned None
            # and SetForegroundWindow had reported success.
            if now_fg is None:
                return (
                    f"Sent focus request to '{title}', but the "
                    "foreground window could not be read back to "
                    "confirm it landed there — focus is unverified, "
                    "not confirmed."
                )
            iconic_now = None
            try:
                iconic_now = _win32_flag(user32.IsIconic(hwnd))
            except Exception:  # noqa: BLE001
                iconic_now = None
            if iconic_now is True:
                return (
                    f"Focus was sent to '{title}', but it is "
                    "still minimized, so it is not in front of "
                    "you — clicking its taskbar button will "
                    "restore it.")
            if iconic_now is None:
                return (
                    f"Sent focus request to '{title}', but the "
                    "minimized state could not be read back to "
                    "confirm it is in front of you — focus is "
                    "unverified, not confirmed.")
            # v5.48 (programme item 22): focus is VERIFIED here —
            # record this foreground as the expectation the next
            # type_text / press_hotkey checks against.
            note_expected_foreground()
            restored = (" (restored from minimized)"
                        if was_iconic else "")
            return f"Focused window: {title}{match_note}{restored}"
        if action == "minimize":
            was_iconic = None
            try:
                was_iconic = _win32_flag(user32.IsIconic(hwnd))
            except Exception:  # noqa: BLE001
                was_iconic = None
            if was_iconic:
                return (f"'{title}' is already "
                        f"minimized{match_note}.")
            user32.ShowWindow(hwnd, SW_MINIMIZE)
            iconic = None
            try:
                iconic = _win32_flag(user32.IsIconic(hwnd))
            except Exception:  # noqa: BLE001
                iconic = None
            if iconic is False:
                return f"Sent minimize to '{title}', but it does not appear minimized."
            if iconic is None:
                return (f"Sent minimize to '{title}', but the "
                        "minimized state could not be read back "
                        "to confirm it took.")
            return f"Minimized window: {title}{match_note}"
        if action == "maximize":
            was_zoomed = None
            was_iconic = None
            try:
                was_zoomed = _win32_flag(user32.IsZoomed(hwnd))
            except Exception:  # noqa: BLE001
                was_zoomed = None
            try:
                was_iconic = _win32_flag(user32.IsIconic(hwnd))
            except Exception:  # noqa: BLE001
                was_iconic = None
            if was_zoomed and was_iconic is False:
                return (f"'{title}' is already "
                        f"maximized{match_note}.")
            if was_iconic:
                user32.ShowWindow(hwnd, SW_RESTORE)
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
                return f"Sent maximize to '{title}', but it does not appear maximized."
            if zoomed is None or iconic is None:
                return (f"Sent maximize to '{title}', but the "
                        "maximized state could not be read back "
                        "to confirm it took.")
            return f"Maximized window: {title}{match_note}"
        # close
        posted = user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        if _win32_flag(posted) is not True:
            return f"Could not send the close request to '{title}' — the window did not accept it."
        # H2: WM_CLOSE is a request, not a result — poll briefly to
        # learn whether the window actually went away.
        import time

        gone = False
        hidden = False
        try:
            for _ in range(12):
                if _win32_flag(user32.IsWindow(hwnd)) is False:
                    gone = True
                    break
                time.sleep(0.15)
            if not gone and _win32_flag(
                    user32.IsWindow(hwnd)) is True:
                try:
                    hidden = _win32_flag(user32.IsWindowVisible(hwnd)) is False
                except Exception:  # noqa: BLE001
                    hidden = False
        except Exception:  # noqa: BLE001 — unverifiable; say "sent"
            gone = False
            hidden = False
        if gone:
            return f"Closed window: {title}{match_note}"
        if hidden:
            return (
                f"Closed window: {title}{match_note} — it is no "
                "longer on screen, though the app itself may "
                "still be running in the background or tray.")
        return (
            f"Sent close request to window: {title}{match_note} — it is "
            "still open, so the app may be asking about unsaved changes."
        )
    except Exception as e:  # noqa: BLE001
        return f"Window control failed: {_clean_title(e)}"
