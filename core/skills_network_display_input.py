"""Display, window layering and input — skills_network impl (A23).

Moved verbatim from core/skills_network.py (DISPLAY, WINDOWS and
INPUT sections). All platform imports here are function-local in the
original and stay function-local; only shared helpers are imported.
"""

# INTENTIONAL: shared names owned by skills_network_helpers (§2 P3(c)).
from .skills_network_helpers import _NOT_WINDOWS, _is_windows


def _monitor_details() -> list[dict]:
    """Enumerate monitors with rect/primary/device + current refresh rate.

    Local reimplementation (this module stays independent of
    skills_plus): EnumDisplayMonitors for geometry, EnumDisplaySettingsW
    per device for resolution + Hz. Caller must be on Windows.
    """
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                    ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    class MONITORINFOEX(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", RECT),
                    ("rcWork", RECT), ("dwFlags", wintypes.DWORD),
                    ("szDevice", wintypes.WCHAR * 32)]

    class DEVMODE(ctypes.Structure):
        _fields_ = [
            ("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
            ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
            ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
            ("dmPositionX", ctypes.c_long), ("dmPositionY", ctypes.c_long),
            ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
            ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
            ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
            ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
            ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD),
            ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
            ("dmDisplayFlags", wintypes.DWORD), ("dmDisplayFrequency", wintypes.DWORD),
            ("dmICMMethod", wintypes.DWORD), ("dmICMIntent", wintypes.DWORD),
            ("dmMediaType", wintypes.DWORD), ("dmDitherType", wintypes.DWORD),
            ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD),
            ("dmPanningWidth", wintypes.DWORD), ("dmPanningHeight", wintypes.DWORD),
        ]

    monitors: list[dict] = []
    callback_type = ctypes.WINFUNCTYPE(
        ctypes.c_int, ctypes.c_ulong, ctypes.c_ulong,
        ctypes.POINTER(RECT), ctypes.c_double)

    def _collect(hmonitor, _hdc, _rect, _data):
        info = MONITORINFOEX()
        info.cbSize = ctypes.sizeof(MONITORINFOEX)
        if user32.GetMonitorInfoW(hmonitor, ctypes.byref(info)):
            r = info.rcMonitor
            entry = {"left": r.left, "top": r.top,
                     "width": r.right - r.left, "height": r.bottom - r.top,
                     "primary": bool(info.dwFlags & 1), "device": info.szDevice,
                     "hz": None}
            dm = DEVMODE()
            dm.dmSize = ctypes.sizeof(DEVMODE)
            if user32.EnumDisplaySettingsW(info.szDevice, -1, ctypes.byref(dm)):
                entry["width"] = int(dm.dmPelsWidth) or entry["width"]
                entry["height"] = int(dm.dmPelsHeight) or entry["height"]
                if dm.dmDisplayFrequency and dm.dmDisplayFrequency > 1:
                    entry["hz"] = int(dm.dmDisplayFrequency)
            monitors.append(entry)
        return 1

    user32.EnumDisplayMonitors(0, None, callback_type(_collect), 0)
    monitors.sort(key=lambda m: (not m["primary"], m["left"], m["top"]))
    for i, m in enumerate(monitors, start=1):
        m["index"] = i
    return monitors


def display_details() -> str:
    """Per-monitor resolution, refresh rate, size and position."""
    if not _is_windows():
        return f"Detailed display info uses Windows display APIs — {_NOT_WINDOWS}"
    try:
        monitors = _monitor_details()
    except Exception as e:  # noqa: BLE001
        return f"Could not read display details: {e}"
    if not monitors:
        return "No monitors were reported by Windows."
    lines = [f"Displays ({len(monitors)}):"]
    for m in monitors:
        tag = " (main screen)" if m["primary"] else ""
        hz = f" at {m['hz']} Hz" if m["hz"] else ""
        lines.append(f"• Monitor {m['index']}{tag}: {m['width']}×{m['height']}{hz} "
                     f"at ({m['left']}, {m['top']}) — {m['device']}")
    return "\n".join(lines)


def set_resolution(monitor_index: int, width: int, height: int, confirm: bool = False) -> str:
    """Change a monitor's resolution — tested with Windows before applying."""
    if confirm is not True:
        return ("Changing the resolution rearranges the desktop and needs the user's OK in VYUK's window. "
                "Say yes to confirm it in VYUK's window.")
    from .number_parse import parse_whole_number

    idx = parse_whole_number(monitor_index)
    w = parse_whole_number(width)
    h = parse_whole_number(height)
    if idx is None or w is None or h is None:
        return "Resolution needs a monitor number and pixel width/height, e.g. monitor 1, 1920×1080."
    if w < 640 or h < 480 or w > 16384 or h > 16384:
        return f"{w}×{h} is outside the sane range for a display resolution."
    if not _is_windows():
        return f"Changing the resolution uses Windows display APIs — {_NOT_WINDOWS}"
    try:
        monitors = _monitor_details()
    except Exception as e:  # noqa: BLE001
        return f"Could not read the monitor list: {e}"
    if idx < 1 or idx > len(monitors):
        return (f"There is no monitor {monitor_index} — this PC has "
                f"{len(monitors)} monitor(s). Use display_details to see them.")
    device = monitors[idx - 1]["device"]
    try:
        import ctypes

        user32 = ctypes.windll.user32
        dm = _devmode_for(user32, device)
        if dm is None:
            return f"Could not read the current settings of monitor {idx}."
        # The pre-change size is already in hand (audit m13): keep
        # it, so the receipt can state old → new and the user has
        # the numbers needed to revert.
        old_w, old_h = int(dm.dmPelsWidth), int(dm.dmPelsHeight)
        if (old_w, old_h) == (w, h):
            return (f"Monitor {idx} is already at {w}x{h} - "
                    "nothing was changed.")
        dm.dmPelsWidth, dm.dmPelsHeight = w, h
        dm.dmFields = 0x80000 | 0x100000  # DM_PELSWIDTH | DM_PELSHEIGHT
        CDS_TEST, CDS_UPDATEREGISTRY = 0x00000002, 0x00000001
        test = user32.ChangeDisplaySettingsExW(device, ctypes.byref(dm), None, CDS_TEST, None)
        if test != 0:  # DISP_CHANGE_SUCCESSFUL
            return (f"Monitor {idx} refused {w}×{h} in the pre-change test "
                    f"(Windows code {test}) — nothing was changed. "
                    "Try a resolution the screen lists as supported.")
        applied = user32.ChangeDisplaySettingsExW(
            device, ctypes.byref(dm), None, CDS_UPDATEREGISTRY, None)
        if applied == 1:
            return (f"Windows says {w}x{h} on monitor {idx} needs a "
                    "restart before it takes effect, so the resolution "
                    f"is still {old_w}x{old_h} for now.")
        if applied != 0:
            return (f"Windows accepted the test but failed to apply {w}×{h} "
                    f"(code {applied}) — the resolution was not changed.")
    except Exception as e:  # noqa: BLE001
        return f"Could not change the resolution: {e}"
    confirm_note = (" Windows accepted the change, but the new size "
                    "could not be read back to confirm it stuck.")
    try:
        import ctypes

        now = _devmode_for(ctypes.windll.user32, device)
        if now is not None:
            rw, rh = int(now.dmPelsWidth), int(now.dmPelsHeight)
            if (rw, rh) == (w, h):
                confirm_note = " (Confirmed by read-back.)"
            else:
                revert_note = ""
                try:
                    back = _devmode_for(ctypes.windll.user32, device)
                    if back is not None:
                        back.dmPelsWidth, back.dmPelsHeight = old_w, old_h
                        back.dmFields = 0x80000 | 0x100000
                        code = ctypes.windll.user32.ChangeDisplaySettingsExW(
                            device, ctypes.byref(back), None, 0x00000001, None)
                        revert_note = (
                            f" VYUK put the previous {old_w}x{old_h} back."
                            if code == 0 else
                            f" VYUK also tried to put the previous "
                            f"{old_w}x{old_h} back, but Windows refused "
                            f"that too (code {code}).")
                except Exception:
                    revert_note = (" VYUK also tried to put the previous "
                                   f"{old_w}x{old_h} back, but that "
                                   "failed too.")
                confirm_note = (f" Windows accepted the change, but the "
                                f"read-back shows {rw}×{rh} — the new "
                                f"resolution may not have stuck."
                                f"{revert_note}")
    except Exception:  # noqa: BLE001
        pass
    return (f"Monitor {idx}: {old_w}×{old_h} → {w}×{h}.{confirm_note} "
            "Windows may have rearranged open windows — ask me to "
            "move one if it's stranded.")


def _devmode_for(user32, device: str):
    """Current DEVMODE for a device (struct defined here to keep the
    display helpers self-contained)."""
    import ctypes
    from ctypes import wintypes

    class DEVMODE(ctypes.Structure):
        _fields_ = [
            ("dmDeviceName", wintypes.WCHAR * 32), ("dmSpecVersion", wintypes.WORD),
            ("dmDriverVersion", wintypes.WORD), ("dmSize", wintypes.WORD),
            ("dmDriverExtra", wintypes.WORD), ("dmFields", wintypes.DWORD),
            ("dmPositionX", ctypes.c_long), ("dmPositionY", ctypes.c_long),
            ("dmDisplayOrientation", wintypes.DWORD), ("dmDisplayFixedOutput", wintypes.DWORD),
            ("dmColor", ctypes.c_short), ("dmDuplex", ctypes.c_short),
            ("dmYResolution", ctypes.c_short), ("dmTTOption", ctypes.c_short),
            ("dmCollate", ctypes.c_short), ("dmFormName", wintypes.WCHAR * 32),
            ("dmLogPixels", wintypes.WORD), ("dmBitsPerPel", wintypes.DWORD),
            ("dmPelsWidth", wintypes.DWORD), ("dmPelsHeight", wintypes.DWORD),
            ("dmDisplayFlags", wintypes.DWORD), ("dmDisplayFrequency", wintypes.DWORD),
            ("dmICMMethod", wintypes.DWORD), ("dmICMIntent", wintypes.DWORD),
            ("dmMediaType", wintypes.DWORD), ("dmDitherType", wintypes.DWORD),
            ("dmReserved1", wintypes.DWORD), ("dmReserved2", wintypes.DWORD),
            ("dmPanningWidth", wintypes.DWORD), ("dmPanningHeight", wintypes.DWORD),
        ]

    dm = DEVMODE()
    dm.dmSize = ctypes.sizeof(DEVMODE)
    if user32.EnumDisplaySettingsW(device, -1, ctypes.byref(dm)):
        return dm
    return None


def _find_windows(title_substring: str):
    """ALL (hwnd, title) pairs whose title contains the substring, or
    ([], msg) when the query is empty or nothing matches. Callers
    that act on a window must handle the multi-match case (audit
    m4): silently acting on the first of several windows is how the
    wrong window gets moved, pinned or faded."""
    if title_substring is not None and not isinstance(
            title_substring, str):
        return [], ("That needs part of a window's title as text, "
                    "e.g. 'Chrome' — nothing was changed.")
    needle = (title_substring or "").strip().lower()
    if not needle:
        return [], "That needs part of a window's title, e.g. 'Chrome'."
    from .desktop.control import _enum_windows  # Phase 3 D4a: control hub moved to core/desktop/

    raw_windows = _enum_windows()
    matches = []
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
            if needle in entry_title.lower():
                matches.append((entry_hwnd, entry_title))
    if not matches:
        return [], (f"No window found with title containing "
                    f"'{_clean_window_title(title_substring)}'.")
    return matches, ""


def _find_window(title_substring: str):
    """First (hwnd, title) whose title contains the substring, else (None, msg).

    Kept for compatibility; the acting tools use _pick_window, which
    refuses to guess between several matches."""
    matches, err = _find_windows(title_substring)
    if not matches:
        return None, err
    return matches[0], ""


def _pick_window(title_substring: str):
    """Resolve a title query to exactly ONE window, or explain why not.

    Returns ((hwnd, title), "") on success, else (None, message).
    A unique substring match proceeds; so does a single exact-title
    match among several substring matches; several matches with no
    exact one → refuse and list the titles, the uninstall_app
    multi-match posture."""
    matches, err = _find_windows(title_substring)
    if not matches:
        return None, err
    if len(matches) == 1:
        return matches[0], ""
    needle = (title_substring or "").strip().lower()
    exact = [m for m in matches if m[1].strip().lower() == needle]
    if len(exact) == 1:
        return exact[0], ""
    def _clean(t):
        text = "".join(
            ch if ord(ch) >= 32 and ord(ch) != 127 else " "
            for ch in str(t or ""))
        return " ".join(text.split())[:200]

    titles = "; ".join(f"'{_clean(t)}'" for _h, t in matches[:8])
    extra = f" (and {len(matches) - 8} more)" if len(matches) > 8 else ""
    return None, (f"'{_clean(title_substring)}' matches {len(matches)} windows: "
                  f"{titles}{extra}. Say the exact title so the wrong "
                  "window is never changed.")


def _clean_window_title(title) -> str:
    text = "".join(
        ch if ord(ch) >= 32 and ord(ch) != 127 else " "
        for ch in str(title or ""))
    return " ".join(text.split())[:200]


def window_always_on_top(title_substring: str, on: bool = True) -> str:
    """Pin a window above all others, or unpin it."""
    if on is not True and on is not False:
        return ("Always-on-top needs a plain yes or no — nothing "
                "was changed.")
    if not _is_windows():
        return f"Window layering uses Windows APIs — {_NOT_WINDOWS}"
    try:
        match, err = _pick_window(title_substring)
        if match is None:
            return err
        hwnd, title = match
        title = _clean_window_title(title)
        import ctypes

        user32 = ctypes.windll.user32
        insert_after = -1 if on else -2  # HWND_TOPMOST / HWND_NOTOPMOST
        SWP_NOMOVE, SWP_NOSIZE, SWP_NOACTIVATE = 0x0002, 0x0001, 0x0010
        changed = user32.SetWindowPos(
            hwnd, insert_after, 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)
        if changed is not True and not (
                type(changed) is int and changed != 0):
            return f"Windows refused to change the layering of '{title}'."
    except Exception as e:  # noqa: BLE001
        return (f"Could not change the window's layering: "
                f"{_clean_window_title(e)}")
    # R1b: read the topmost style back — the SetWindowPos call
    # succeeding does not prove the style took.
    from . import tool_outcome as _outcome  # R1b: seam wiring

    topmost, evidence = _outcome.window_topmost(hwnd)
    state = "pinned on top of" if on else "unpinned from the top of"
    if topmost is None:
        return _outcome.unverified(
            f"'{title}' was asked to be {state} the other windows, "
            "but the layering could not be read back.",
            evidence)
    if topmost != on:
        return (f"Windows did not keep the layering change for "
                f"'{title}' — it still reads "
                f"{'topmost' if topmost else 'not topmost'}.")
    return _outcome.verified(
        f"'{title}' is now {state} the other windows.",
        evidence)


def window_opacity(title_substring: str, percent: int) -> str:
    """Make a window see-through (30–100%); 100 restores it fully."""
    from .number_parse import parse_whole_number

    pct = parse_whole_number(percent)
    if pct is None:
        return "Opacity needs a whole percentage between 30 and 100."
    if pct < 30:
        return ("Below 30% a window is effectively invisible and unusable — "
                "30 is the minimum. Use 100 to restore a window fully.")
    if pct > 100:
        return "Opacity can't exceed 100%."
    if not _is_windows():
        return f"Window opacity uses Windows APIs — {_NOT_WINDOWS}"
    try:
        match, err = _pick_window(title_substring)
        if match is None:
            return err
        hwnd, title = match
        title = _clean_window_title(title)
        import ctypes

        user32 = ctypes.windll.user32
        GWL_EXSTYLE, WS_EX_LAYERED, LWA_ALPHA = -20, 0x00080000, 0x00000002
        if not user32.IsWindow(hwnd):
            return (f"Could not read the window style of "
                    f"'{title}', so its opacity was not changed.")
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if pct == 100:
            if style & WS_EX_LAYERED:
                if not user32.SetLayeredWindowAttributes(hwnd, 0, 255, LWA_ALPHA):
                    return (f"Windows refused to restore the opacity of "
                            f"'{title}'.")
                user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style & ~WS_EX_LAYERED)
            # R1b: the restore clears the layered style — verify
            # the style is gone, not the alpha.
            from . import tool_outcome as _outcome  # R1b: seam wiring

            try:
                after = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            except Exception as e:  # noqa: BLE001 — unreadable window
                return _outcome.unverified(
                    f"'{title}' was asked to go back to fully opaque, "
                    "but the window style could not be read back.",
                    "could not read the window style: %s" % e)
            if after & WS_EX_LAYERED:
                return (f"Windows did not restore the opacity of "
                        f"'{title}' — it still reads as a layered window.")
            return _outcome.verified(
                f"'{title}' is back to fully opaque.",
                "window style reads without the layered flag")
        if not (style & WS_EX_LAYERED):
            if (not user32.SetWindowLongW(
                    hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED)
                    and not user32.IsWindow(hwnd)):
                return (f"Windows refused to set the opacity of "
                        f"'{title}'.")
        alpha = round(pct * 255 / 100)
        if not user32.SetLayeredWindowAttributes(hwnd, 0, alpha, LWA_ALPHA):
            return f"Windows refused to set the opacity of '{title}'."
    except Exception as e:  # noqa: BLE001
        return f"Could not set the window's opacity: {e}"
    # R1b: read the alpha back — allow ±1 for the 255-scale
    # rounding.
    from . import tool_outcome as _outcome  # R1b: seam wiring

    read_pct, evidence = _outcome.window_opacity_value(hwnd)
    if read_pct is None:
        return _outcome.unverified(
            f"'{title}' was asked to go to {pct}% opacity, but the "
            "opacity could not be read back.",
            evidence)
    if abs(read_pct - pct) > 1:
        return (f"Windows did not keep the opacity of '{title}' — "
                f"it reads at {read_pct}%, not {pct}%.")
    return _outcome.verified(
        f"'{title}' is now at {pct}% opacity.", evidence)


def mouse_settings(action: str = "get", speed: int | None = None,
                   confirm: bool = False) -> str:
    """Read or set the Windows mouse pointer speed (1 slow – 20 fast).
    'set' writes a persistent user-profile setting, so the
    funnel classification gates it behind the confirmation
    popup; the confirm argument is kept for direct callers and
    no longer refuses, because the declaration cannot carry it
    and the popup is the gate."""
    if action is None:
        act = "get"
    elif isinstance(action, str):
        act = action.strip().lower() or "get"
    else:
        act = ""
    if act not in ("get", "set"):
        return f"Unknown mouse action: '{action}'. Use 'get' or 'set'."
    new_speed = None
    if act == "set":
        from .number_parse import parse_whole_number

        new_speed = parse_whole_number(speed)
        if new_speed is None:
            return "Setting the mouse speed needs a whole number from 1 (slow) to 20 (fast)."
        if new_speed < 1 or new_speed > 20:
            return "Mouse speed must be between 1 (slow) and 20 (fast)."
    if not _is_windows():
        return f"Mouse speed uses Windows system settings — {_NOT_WINDOWS}"
    import ctypes

    user32 = ctypes.windll.user32
    SPI_GETMOUSESPEED, SPI_SETMOUSESPEED = 0x0070, 0x0071
    try:
        if act == "get":
            value = ctypes.c_int(0)
            if not user32.SystemParametersInfoW(SPI_GETMOUSESPEED, 0, ctypes.byref(value), 0):
                return "Could not read the mouse speed."
            if not 1 <= value.value <= 20:
                return (f"Windows reports a mouse pointer speed of "
                        f"{value.value}, outside the usual 1 to 20 "
                        "range.")
            return f"Mouse pointer speed is {value.value} out of 20."
        if not user32.SystemParametersInfoW(
                SPI_SETMOUSESPEED, 0, ctypes.c_void_p(new_speed), 0x0001 | 0x0002):
            return "Windows refused the new mouse speed."
        verify = ctypes.c_int(0)
        if not user32.SystemParametersInfoW(
                SPI_GETMOUSESPEED, 0, ctypes.byref(verify), 0):
            return (f"Windows accepted mouse speed {new_speed} out of "
                    "20, but the speed could not be read back to "
                    "confirm it kept the change.")
        if verify.value != new_speed:
            return (f"Windows didn't keep the new mouse speed - it "
                    f"reads back {verify.value} out of 20, not "
                    f"{new_speed}.")
        return f"Mouse pointer speed set to {new_speed} out of 20."
    except Exception as e:  # noqa: BLE001
        return f"Could not {act} the mouse speed: {e}"


def paste_text(text: str) -> str:
    """Put text on the clipboard and paste it (Ctrl+V) wherever the cursor is."""
    if not isinstance(text, str) or not text.strip():
        return "Nothing to paste: no text was given."
    if "\x00" in text or any(
            0xD800 <= ord(ch) <= 0xDFFF for ch in text):
        return ("Nothing to paste: the text contains a NUL or "
                "broken character, which would cut the pasted "
                "text short, so nothing was pasted.")
    content = text
    # H20 (v5.45): a paste IS typing — the shared password rule in
    # core/input_guard runs before the keystroke is injected, the
    # same helper control.type_text and uia_type_text use.
    try:
        from . import input_guard

        _blocked = input_guard.typing_blocked_reason()
    except Exception:  # noqa: BLE001
        return ("Nothing was pasted: the password-field check "
                "could not run, so pasting was refused rather "
                "than risk typing into a password field.")
    if _blocked:
        return _blocked
    original_len = len(content)
    content = content[:5000]
    collapsed = " ".join(
        "".join(
            ch for ch in content[:400]
            if not (ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F
                    or 0x202A <= ord(ch) <= 0x202E
                    or 0x2066 <= ord(ch) <= 0x2069
                    or ord(ch) in (0x200B, 0x200C, 0x200D,
                                   0xFEFF))).split())
    try:
        from .confirm_gate import _looks_like_secret
        from .distribution_hardening import (
            _contains_secret_shaped, _scrub_text)

        scrubbed = _scrub_text(collapsed)
        secret_shaped = bool(
            _looks_like_secret(content)) \
            or _contains_secret_shaped(content)
        collapsed = scrubbed
    except Exception:
        secret_shaped = True
        collapsed = ""
    history_note = ""
    placed_excluded = False
    if secret_shaped:
        try:
            from .desktop.desktop_clipboard import (
                clipboard_backend_active,
                place_text_excluding_history)

            if _is_windows() or clipboard_backend_active():
                placed, excluded = place_text_excluding_history(content)
                if not placed:
                    return ("Could not reach the clipboard to paste: "
                            "the secret-looking text could not be "
                            "placed with clipboard-history exclusion, "
                            "so nothing was pasted.")
                placed_excluded = True
                history_note = (
                    " It was kept out of clipboard history and "
                    "cloud clipboard sync." if excluded else
                    " The history-exclusion flag could not be set, "
                    "so it may be in clipboard history and cloud "
                    "clipboard sync.")
        except Exception as e:
            return f"Could not reach the clipboard to paste: {e}"
    if secret_shaped and not placed_excluded and not history_note:
        history_note = (
            " Clipboard-history exclusion is not available on "
            "this system, so it may be in clipboard history and "
            "cloud clipboard sync.")
    pyperclip = None
    try:
        if not placed_excluded:
            import pyperclip

            pyperclip.copy(content)
    except ImportError:
        # F-F203: nothing was pasted and nothing reached the
        # clipboard, so the verdict is failed, not a plain string
        # the receipts would read "succeeded". (The other two
        # branches stay plain strings — they name different
        # conditions, not this filed shape.)
        from . import tool_outcome as _outcome  # R1b: seam wiring
        return _outcome.failed(
            "Pasting isn't available in this build of VYUK — the clipboard part didn't make it into the package.",
            "clipboard part not in build")
    except Exception as e:  # noqa: BLE001 — headless / no clipboard mechanism
        return (f"Could not reach the clipboard to paste: {e}. "
                "A desktop session with a clipboard is needed.")
    try:
        current = None
        if placed_excluded:
            from .desktop.desktop_clipboard import (
                read_clipboard_text_prefix)

            current = read_clipboard_text_prefix(len(content) + 1)
        else:
            current = pyperclip.paste()
        if not isinstance(current, str):
            return ("The paste did not happen: the clipboard "
                    "could not be read back after the text was "
                    "placed, so pressing Ctrl+V might have "
                    "pasted the wrong content. The text is on "
                    "the clipboard — press Ctrl+V yourself to "
                    "use it.")
        if current != content:
            return ("The paste did not happen: another app changed "
                    "the clipboard after the text was placed, so "
                    "pressing Ctrl+V would have pasted the wrong "
                    "content.")
    except Exception:
        return ("The paste did not happen: the clipboard could "
                "not be read back after the text was placed, "
                "so pressing Ctrl+V might have pasted the "
                "wrong content. The text is on the clipboard "
                "— press Ctrl+V yourself to use it.")
    try:
        from .desktop.control import press_hotkey  # Phase 3 D4a: control hub moved to core/desktop/

        result = press_hotkey("ctrl+v")
        # R1b: press_hotkey may now return an Outcome — read it
        # through str(...) for the substring checks.
        result_text = str(result)
        if "Could not" in result_text or "requires" in result_text:
            return (f"The text is on the clipboard, but the paste keystroke "
                    f"failed: {result_text}")
    except Exception as e:  # noqa: BLE001
        return f"The text is on the clipboard, but pasting failed: {e} — press Ctrl+V to use it."
    preview = ("(preview hidden \u2014 it looks like a secret)"
               if secret_shaped or not collapsed
               else collapsed[:40])
    # R1b: the clipboard write is verified (R1a paste-back), but the
    # ctrl+v landing cannot be read back — mark it honestly
    # unverified.
    # B13: the vision landing check asks the B5 backend whether the
    # pasted text is on screen (Granite read). Where vision cannot
    # read, the honestly-unverified return stands exactly as before
    # (same message, same kind).
    from . import tool_outcome as _outcome  # R1b: seam wiring

    if original_len > len(content):
        return _outcome.hands_landing_check(
            "paste", content,
            f"Pasted the first {len(content):,} of {original_len:,} characters "
            f"starting with \"{preview}\" into the focused window — the remaining "
            f"{original_len - len(content):,} characters were not pasted. "
            "The pasted text also stays on the clipboard. (Sent as a paste "
            "keystroke; whether it landed was not confirmed.)"
            + history_note)
    return _outcome.hands_landing_check(
        "paste", content,
        f"Pasted {len(content)} character(s) starting with \"{preview}\" "
        "into the focused window (the text also stays on the clipboard). "
        "(Sent as a paste keystroke; whether it landed was not confirmed.)"
        + history_note)
