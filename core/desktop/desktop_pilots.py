# Split from core/desktop/desktop.py (Phase B batch B7) — move only,
# no behaviour change. This module owns the section named below;
# the original file is now a facade re-exporting every name.

# Pilot desktops: licence/pilot tables, pyvda virtual desktops,
# dispatch, easy-uiauto pilot. Override globals live here with
# their readers (_pyvda_override + _pyvda; _easy_uiauto_override
# + easy_uiauto_status/easy_uiauto_find) so the seams resolve
# in one module's globals.

import sys

# ---------------------------------------------------------------------------
# Licence + pilot status table (machine-checkable handoff surface)
# ---------------------------------------------------------------------------

LICENCES = {
    "pyvda": {
        "version_checked": "0.6.0",
        "licence": "MIT",
        "primary_source": "pyvda sdist LICENSE.txt + PKG-INFO classifier",
        "status": "verified — ADOPT (lazy, optional)",
    },
    "pydirectinput": {
        "version_checked": "1.0.4",
        "licence": "MIT (classifier only; sdist ships no LICENSE.txt)",
        "primary_source": "PyDirectInput sdist setup.py classifier",
        "status": "verified-by-classifier — optional engine only, never required",
    },
    "easy-uiauto": {
        "version_checked": "0.9.1",
        "licence": "MIT",
        "primary_source": "easy-uiauto sdist LICENSE + pyproject.toml classifier",
        "status": "verified — PILOT (lazy, optional, fallback only)",
    },
}

# HA-11 / HE-9 are held, not built — see the module docstring.
PILOT_STATUS = {
    "HA-4": "shipped (effect wait inside uia expect path; COM event "
             "subscription evaluated and not shipped — see uia.py)",
    "HA-5": "shipped as staged verbs (pyvda, MIT) — funnel-live once "
             "the window_control enum gains the desktop actions",
    "HA-6": "shipped (clipboard rung inside uia_type_text; OLE "
             "DoDragDrop itself stays STUDY — the drag pilot below "
             "covers the gesture + format discipline, not COM OLE)",
    "HA-2": "shipped (scan-code rung inside uia_type_text; own ctypes "
             "engine primary, PyDirectInput optional)",
    "HA-12/EY-A1": "shipped as ONE pilot (easy-uiauto, MIT, lazy, "
                    "fallback-only inside uia_find_control)",
    "HA-11": "HELD — wave-10 rows naming its package are not in this "
             "tree; no package guessed, no import attempted",
    "PC-C": "shipped as staged cursor pilots (built on cursor.py's "
             "seeded-Bezier planner, never a second planner)",
    "HE-9": "HELD — Everything SDK, app terms owed; no code built",
}


_HIDDEN_CHARS = frozenset(chr(c) for c in (0x00ad, 0x061c, 0x180e, 0x200b, 0x200c, 0x200d, 0x200e, 0x200f, 0x202a, 0x202b, 0x202c, 0x202d, 0x202e, 0x2060, 0x2061, 0x2062, 0x2063, 0x2064, 0x2066, 0x2067, 0x2068, 0x2069, 0xfeff))


def pilot_status() -> dict:
    """{item: status} for every Wave 4 desktop-track item, plus
    the licence table. Never raises."""
    return {"licences": {k: dict(v) for k, v in LICENCES.items()},
            "items": dict(PILOT_STATUS)}


def _is_windows() -> bool:
    return sys.platform.startswith("win")


# ---------------------------------------------------------------------------
# HA-5 — virtual desktops via pyvda (lazy, optional, ADOPT)
# ---------------------------------------------------------------------------
# pyvda's own API (read from the 0.6.0 sdist):
#   get_virtual_desktops() -> [VirtualDesktop] (.number, .name, .go())
#   VirtualDesktop(number=1-based) / VirtualDesktop(current=True)
#   AppView(hwnd=hwnd) — .move(desktop), .pin(), .unpin(),
#     .is_pinned()
# A test seam replaces the module wholesale; production leaves it
# None and the import below runs lazily.

_pyvda_override = None  # test seam: a fake module-like object


def _pyvda():
    """The pyvda module, or None (not Windows / not installed /
    import failed). Never raises."""
    if _pyvda_override is not None:
        return _pyvda_override
    if not _is_windows():
        return None
    try:
        import pyvda  # noqa: PLC0415 — lazy, optional, never required
    except Exception:  # noqa: BLE001
        return None
    return pyvda


def _pyvda_unavailable() -> str:
    if not _is_windows():
        return ("Virtual desktops aren't available on this PC yet — "
                "they only work on Windows, and this system isn't "
                "Windows.")
    return ("Virtual desktops aren't available in this build of "
            "VYUK — the pyvda part (MIT, optional) isn't installed. "
            "Install pyvda to enable them; nothing else changes.")


def _parse_desktop_target(spec, desktops):
    """(desktop, error) for a switch/move target: an int (1-based
    desktop number) or a name substring. `desktops` is the pyvda
    list. Neither form is guessed: an out-of-range number and an
    unmatched name are both refusals naming the desktops that do
    exist."""
    if isinstance(spec, bool) or not isinstance(spec, (str, int)):
        if spec is not None:
            return None, ("A desktop target must be a number or a "
                          "name — nothing was switched or moved.")
    if isinstance(spec, int) and abs(spec) > 1000000000:
        return None, ("That desktop target is too long to be a "
                      "number or a name - nothing was switched "
                      "or moved.")
    if not isinstance(desktops, (list, tuple)):
        desktops = []
    raw = str(spec or "").strip()
    if len(raw) > 200:
        return None, ("That desktop target is too long to be a "
                      "number or a name - nothing was switched "
                      "or moved.")
    if not raw:
        return None, "No desktop was named — give a desktop number (1, 2, …) or part of its name."
    try:
        number = int(raw)
    except (TypeError, ValueError):
        number = None
    if number is not None:
        found = [d for d in desktops
                 if _desk_number(d) == number]
        if len(found) == 1:
            return found[0], None
        names = ", ".join(_desk_label(d) for d in desktops) or "none"
        if len(found) > 1:
            return None, (f"More than one desktop is numbered "
                          f"{number}: {names} — give a name "
                          "instead.")
        return None, (f"There is no virtual desktop {number} "
                      f"(desktops: {names}).")
    needle = _match_key(raw)
    exact = [d for d in desktops
             if _match_key(_desk_name(d)) == needle]
    if len(exact) == 1:
        return exact[0], None
    if len(exact) > 1:
        names = ", ".join(_desk_label(d) for d in exact)
        return None, (f"More than one desktop is named '{_clean_text(raw)}': {names} "
                      "— give a number instead.")
    matches = [d for d in desktops
               if needle in _match_key(_desk_name(d))]
    if len(matches) == 1:
        return matches[0], None
    if len(matches) > 1:
        names = ", ".join(_desk_label(d) for d in matches)
        return None, (f"More than one desktop matches '{_clean_text(raw)}': {names} "
                      "— give a more specific name or a number.")
    names = ", ".join(_desk_label(d) for d in desktops) or "none"
    return None, (f"No virtual desktop matches '{_clean_text(raw)}' "
                  f"(desktops: {names}).")


def _match_key(text) -> str:
    import unicodedata

    cleaned = "".join(
        ch if ord(ch) >= 32 and ord(ch) != 127
        and not 128 <= ord(ch) <= 159
        and ch not in _HIDDEN_CHARS else " "
        for ch in str(text or ""))
    return " ".join(
        unicodedata.normalize("NFC", cleaned).casefold().split())


def _clean_text(text) -> str:
    if text is None:
        return ""
    if not isinstance(text, str):
        try:
            text = str(text)
        except Exception:
            return type(text).__name__
        if len(text) > 1000:
            text = text[:1000]
    cleaned = "".join(
        ch if ord(ch) >= 32 and ord(ch) != 127 and not 128 <= ord(ch) <= 159 and ch not in _HIDDEN_CHARS else " "
        for ch in text)
    return " ".join(cleaned.split())[:200]


def _desk_number(desk):
    try:
        number = desk.number
    except Exception:
        return None
    if type(number) is int and 1 <= number <= 1000:
        return number
    return None


def _desk_name(desk) -> str:
    try:
        name = desk.name
        if callable(name):
            name = name()
        return _clean_text(name)
    except Exception:  # noqa: BLE001
        return ""


def _desk_label(desk) -> str:
    number = _desk_number(desk)
    name = _desk_name(desk)
    if number is not None and name:
        return f"{number} ('{name}')"
    if number is not None:
        return str(number)
    return name or "?"


def virtual_desktop_list() -> str:
    """List the virtual desktops (read-only — no failsafe gate,
    like window_control's list)."""
    mod = _pyvda()
    if mod is None:
        return _pyvda_unavailable()
    try:
        desktops = mod.get_virtual_desktops()
        current = None
        try:
            current = mod.VirtualDesktop(current=True)
        except Exception:  # noqa: BLE001 — current is best-effort
            current = None
        if not isinstance(desktops, (list, tuple)):
            return "Could not list virtual desktops: the desktop list could not be read."
        cur_number = _desk_number(current) \
            if current is not None else None
        numbers = [_desk_number(desk) for desk in desktops]
        lines = []
        for desk, desk_number in zip(desktops, numbers):
            mark = " (current)" if (
                cur_number is not None
                and desk_number == cur_number
                and numbers.count(cur_number) == 1) else ""
            lines.append(f"• Desktop {_desk_label(desk)}{mark}")
        if not lines:
            return "No virtual desktops were found."
        header = f"Virtual desktops ({len(lines)}):"
        if len(lines) > 50:
            header = (f"Virtual desktops ({len(lines)}, "
                      "showing first 50):")
            lines = lines[:50]
        return header + "\n" + "\n".join(lines)
    except Exception as e:  # noqa: BLE001
        return f"Could not list virtual desktops: {_clean_text(e)}"


def _current_desktop_number(mod):
    """The current virtual desktop's number, or None when it
    cannot be read back (the read-back for a switch)."""
    try:
        current = mod.VirtualDesktop(current=True)
        return _desk_number(current)
    except Exception:  # noqa: BLE001 — unreadable is not a number
        return None


def virtual_desktop_switch(spec) -> str:
    """Switch to one virtual desktop (by number or name)."""
    mod = _pyvda()
    if mod is None:
        return _pyvda_unavailable()
    try:
        desktops = mod.get_virtual_desktops()
        desk, err = _parse_desktop_target(spec, desktops)
        if err:
            return err
        target_number = _desk_number(desk)
        if (target_number is not None
                and _current_desktop_number(mod) == target_number):
            return (f"Already on virtual desktop "
                    f"{_desk_label(desk)} — nothing to switch.")
        desk.go()
        # Tier 5 L26: read the current desktop back — desk.go()
        # not raising is not proof the switch took (pyvda calls
        # can no-op silently on COM quirks).
        target_number = _desk_number(desk)
        current = _current_desktop_number(mod)
        if current is None:
            return (f"Sent switch to virtual desktop "
                    f"{_desk_label(desk)}, but the current desktop "
                    "could not be read back to confirm it — the "
                    "switch is unverified, not confirmed.")
        if target_number is None:
            return (f"Sent switch to virtual desktop "
                    f"{_desk_label(desk)}, but that desktop's "
                    "number could not be read back to confirm "
                    "the switch landed there - unverified, not "
                    "confirmed.")
        if current != target_number:
            return (f"Sent switch to virtual desktop "
                    f"{_desk_label(desk)}, but the current desktop "
                    f"is still {current} — the switch did not take.")
        return f"Switched to virtual desktop {_desk_label(desk)}."
    except Exception as e:  # noqa: BLE001
        return f"Could not switch virtual desktops: {_clean_text(e)}"


def _valid_hwnd(hwnd):
    return isinstance(hwnd, int) and not isinstance(hwnd, bool) \
        and hwnd > 0


def virtual_desktop_move(hwnd, spec) -> str:
    """Move one window (by hwnd) to a virtual desktop."""
    if not _valid_hwnd(hwnd):
        return ("That window handle is not a whole number - "
                "nothing was moved.")
    mod = _pyvda()
    if mod is None:
        return _pyvda_unavailable()
    try:
        desktops = mod.get_virtual_desktops()
        desk, err = _parse_desktop_target(spec, desktops)
        if err:
            return err
        view = mod.AppView(hwnd=int(hwnd))
        try:
            pinned = view.is_pinned()
        except Exception:
            return ("The window's pinned state could not be "
                    "read, so it was not moved.")
        if pinned is True:
            return ("The window is pinned so it already shows "
                    "on all virtual desktops — unpin it first "
                    "if you want it on one desktop only.")
        if pinned is not None and not isinstance(pinned, bool):
            return ("The window's pinned state could not be "
                    "read, so it was not moved.")
        before = None
        try:
            getter = getattr(view, "get_desktop", None)
            if callable(getter):
                before = getter()
            elif getattr(view, "desktop", None) is not None:
                before = view.desktop
        except Exception:
            before = None
        if before is not None:
            before_number = _desk_number(before)
            target_number = _desk_number(desk)
            if (before_number is not None
                    and before_number == target_number):
                return (f"The window is already on virtual desktop "
                        f"{_desk_label(desk)} — nothing to move.")
        view.move(desk)
        # Tier 5 L26: read the window's desktop back where the
        # API offers one. pyvda's AppView exposes no documented
        # window-to-desktop read-back, so when none is available
        # the result says "sent, not confirmed" instead of
        # claiming a move nobody checked.
        read_back = None
        try:
            getter = getattr(view, "get_desktop", None)
            if callable(getter):
                read_back = getter()
            elif getattr(view, "desktop", None) is not None:
                read_back = view.desktop
        except Exception:  # noqa: BLE001 — no read-back available
            read_back = None
        if read_back is not None:
            moved_number = _desk_number(read_back)
            target_number = _desk_number(desk)
            if moved_number is None or target_number is None:
                return (f"Sent the window to virtual desktop "
                        f"{_desk_label(desk)}, but the window's "
                        "desktop could not be read back to "
                        "confirm it landed there - unverified, "
                        "not confirmed.")
            if moved_number != target_number:
                return (f"Sent the window to virtual desktop "
                        f"{_desk_label(desk)}, but it is still on "
                        f"desktop {moved_number} — the move did not "
                        "take.")
            return (f"Moved the window to virtual desktop "
                    f"{_desk_label(desk)}.")
        return (f"Sent the window to virtual desktop "
                f"{_desk_label(desk)} — the move could not be read "
                "back to confirm it landed there (no "
                "window-to-desktop read-back is available), so it "
                "is unverified, not confirmed.")
    except Exception as e:  # noqa: BLE001
        return f"Could not move the window to another desktop: {_clean_text(e)}"


def virtual_desktop_pin(hwnd, pin: bool = True) -> str:
    """Pin (show on all desktops) or unpin one window (by hwnd)."""
    if pin is not True and pin is not False:
        return ("Pinning needs a plain yes or no - nothing "
                "was changed.")
    if not _valid_hwnd(hwnd):
        return ("That window handle is not a whole number - "
                "nothing was changed.")
    mod = _pyvda()
    if mod is None:
        return _pyvda_unavailable()
    try:
        view = mod.AppView(hwnd=int(hwnd))
        try:
            already = view.is_pinned()
            if not isinstance(already, bool):
                already = None
        except Exception:
            already = None
        if already is not None and already == pin:
            if pin:
                return ("The window is already pinned so it shows "
                        "on all virtual desktops.")
            return ("The window is already unpinned — it shows "
                    "only on its own desktop.")
        if pin:
            view.pin()
        else:
            view.unpin()
        # Tier 5 L26: read the pinned state back via the
        # AppView.is_pinned() the module header documents.
        try:
            pinned_now = view.is_pinned()
            if not isinstance(pinned_now, bool):
                pinned_now = None
        except Exception:  # noqa: BLE001 — unreadable is unverified
            pinned_now = None
        if pinned_now is None:
            return (f"Sent {'pin' if pin else 'unpin'} for the "
                    "window, but the pinned state could not be read "
                    "back to confirm it — unverified, not confirmed.")
        if pinned_now != pin:
            return (f"Sent {'pin' if pin else 'unpin'} for the "
                    "window, but it is still "
                    f"{'pinned' if pinned_now else 'unpinned'} — the "
                    "request did not take.")
        if pin:
            return "Pinned the window so it shows on all virtual desktops."
        return "Unpinned the window — it now shows only on its own desktop."
    except Exception as e:  # noqa: BLE001
        return f"Could not {'pin' if pin else 'unpin'} the window: {_clean_text(e)}"


# ---------------------------------------------------------------------------
# HA-5 dispatch — the window_control branch (core/desktop/control.py)
# ---------------------------------------------------------------------------
# Identify-first window matching, mirroring control.window_control's
# own discipline (exact title beats substring; several candidates
# refuse listing them). `windows` is control._enum_windows()'s
# [(hwnd, title)] list, injected so the suite can fake it.
# desktop_move's target rides in the title argument as a suffix:
#   "Notepad @2"  — window "Notepad", desktop 2
#   "Notepad @Work" — window "Notepad", desktop named like "Work"
# The suffix exists ONLY because the shipped window_control schema
# has no desktop parameter (see the module docstring); a later
# declaration-growing wave should replace it with a real one.


def _split_move_target(title_substring: str, desktops=None):
    """(window_title, desktop_spec) splitting a trailing " @X"
    suffix, or (title, None) when there is none.

    Tier 5 L27: the suffix is only split off when it names an
    EXISTING desktop (checked against `desktops` with the same
    parser the move itself uses). "Notes @Home" used to parse as
    window "Notes" + desktop "Home" even when " @Home" was part
    of the window's real title — moving the wrong window to the
    wrong desktop. With no desktop list available (pyvda absent)
    the old split is kept, and the move then fails honestly at
    the pyvda-unavailable step."""
    raw = str(title_substring or "")
    if " @" in raw:
        head, tail = raw.rsplit(" @", 1)
        if head.strip() and tail.strip():
            if desktops is None:
                return head.strip(), tail.strip()
            desk, _err = _parse_desktop_target(tail.strip(), desktops)
            if desk is not None:
                return head.strip(), tail.strip()
    return raw.strip(), None


def _match_window(windows, needle):
    """(hwnd, title, refusal) — identify-first, like
    control.window_control. refusal is None on a unique match."""
    needle = _match_key(needle) if isinstance(needle, str) else ""
    if not needle:
        return None, None, "A window title is needed to match a window."
    pairs = []
    seen_hwnds = set()
    if isinstance(windows, (list, tuple)):
        for entry in windows:
            try:
                h, t = entry
            except Exception:
                continue
            if type(h) is not int or h <= 0:
                continue
            if not isinstance(t, str):
                continue
            if h in seen_hwnds:
                continue
            seen_hwnds.add(h)
            pairs.append((h, t))
    exact = [(h, t) for h, t in pairs if _match_key(t) == needle]
    partial = [(h, t) for h, t in pairs if needle in _match_key(t)]
    candidates = exact if exact else partial
    if not candidates:
        return None, None, f"No window found with title containing '{_clean_text(needle)}'."
    if len(candidates) > 1:
        lines = [f"{i}. {_clean_text(t)}"
                 for i, (_h, t) in enumerate(candidates[:20], 1)]
        if len(candidates) > 20:
            lines.append(f"... and {len(candidates) - 20} more")
        kind = "with that exact title" if exact else "containing that text"
        if exact:
            advice = ("\nThose windows share the identical title, so "
                      "the title alone cannot tell them apart — focus "
                      "or minimize all but the right one yourself, "
                      "then ask again.")
        else:
            advice = ("\nAsk again with the exact full title of "
                      "the right window.")
        return None, None, (
            f"{len(candidates)} windows match '{_clean_text(needle)}' ({kind}) — "
            "I won't guess which one to act on.\n" + "\n".join(lines)
            + advice)
    hwnd, title = candidates[0]
    return hwnd, title, None


def desktop_action(action: str, title_substring: str = "",
                   windows=None) -> str:
    """HA-5 dispatch for control.window_control's desktop actions:
    desktop_list, desktop_switch, desktop_move, desktop_pin,
    desktop_unpin. `windows` is the [(hwnd, title)] enumeration
    (control._enum_windows in production). Never raises."""
    if not isinstance(action, str):
        return ("Unknown desktop action. Use desktop_list, "
                "desktop_switch, desktop_move, desktop_pin or "
                "desktop_unpin.")
    if title_substring is not None and not isinstance(
            title_substring, str):
        return ("That needs part of a window's title as text - "
                "nothing was changed.")
    act = action.strip().lower()
    if act == "desktop_list":
        return virtual_desktop_list()
    if act == "desktop_switch":
        # The switch target rides in title_substring (a number or
        # a desktop name) because the schema has no desktop field.
        return virtual_desktop_switch(title_substring)
    if act not in ("desktop_move", "desktop_pin", "desktop_unpin"):
        return (f"Unknown desktop action: '{_clean_text(action)}'. Use desktop_list, "
                "desktop_switch, desktop_move, desktop_pin or "
                "desktop_unpin.")
    if windows is None:
        try:
            from .control import _enum_windows  # Phase 3 D4a: control hub now in core/desktop/; S7a interim closed

            windows = _enum_windows()
        except Exception:  # noqa: BLE001
            windows = []
    if act == "desktop_move":
        # Tier 5 L27: fetch the live desktop list first, so the
        # " @X" suffix is only split off when X names a real
        # desktop (see _split_move_target).
        _desktops = None
        _mod = _pyvda()
        if _mod is not None:
            try:
                _desktops = _mod.get_virtual_desktops()
            except Exception:  # noqa: BLE001 — no list: unsplit check below still applies
                _desktops = None
        title, spec = _split_move_target(title_substring, _desktops)
        if spec is not None:
            full_hwnd, _full_title, full_refusal = _match_window(
                windows, str(title_substring or "").strip())
            head_hwnd, _head_title, head_refusal = _match_window(
                windows, title)
            if (full_refusal is None and head_refusal is None
                    and full_hwnd != head_hwnd):
                return (
                    f"'{_clean_text(title_substring)}' is the "
                    f"exact title of one window, and '{_clean_text(title)}' "
                    f"matches another, so the ' @{_clean_text(spec)}' "
                    "could be part of the title or the desktop "
                    "to move to - nothing was moved. Rename one "
                    "window or focus the right one first.")
        if spec is None:
            return ("desktop_move needs a desktop: give the window as "
                    "'Window title @2' (desktop number) or "
                    "'Window title @Name' (desktop name).")
    else:
        title, spec = str(title_substring or "").strip(), None
    hwnd, window_title, refusal = _match_window(windows, title)
    if refusal:
        return refusal
    window_title = _clean_text(window_title)
    if act == "desktop_move":
        result = virtual_desktop_move(hwnd, spec)
        if result.startswith("Moved the window to virtual desktop "):
            return (f"Moved '{window_title}' to virtual desktop "
                    + result.split("virtual desktop ", 1)[1])
        if result.startswith("The window is already on virtual desktop "):
            return (f"'{window_title}' is already on virtual "
                    "desktop "
                    + result.split("virtual desktop ", 1)[1])
        return result
    if act == "desktop_pin":
        result = virtual_desktop_pin(hwnd, True)
        if result.startswith("Pinned the window"):
            return f"Pinned '{window_title}' so it shows on all virtual desktops."
        if result.startswith("The window is already pinned"):
            return (f"'{window_title}' is already pinned so it "
                    "shows on all virtual desktops.")
        return result
    result = virtual_desktop_pin(hwnd, False)
    if result.startswith("Unpinned the window"):
        return f"Unpinned '{window_title}' — it now shows only on its own desktop."
    if result.startswith("The window is already unpinned"):
        return (f"'{window_title}' is already unpinned — it shows "
                "only on its own desktop.")
    return result


# ---------------------------------------------------------------------------
# HA-12 / EY-A1 — easy-uiauto pilot (lazy, optional, fallback only)
# ---------------------------------------------------------------------------
# easy-uiauto 0.9.1's own surface (read from its sdist):
#   easy_uiauto.utils.package_location(WindowName, Name, ClassName,
#       ControlType, foundIndex, AutomationId, Xpath, Img, PARAMETERS)
#   easy_uiauto.utils.find_control(LOCATION) -> control | None-ish
#   easy_uiauto.ctrl.locate_and_prepare(LOCATION, PARAMETERS,
#       timeout, interval) -> (control, x, y), (None, None, None)
#       on timeout. The pilot uses locate_and_prepare: it is the
#       package's own wait-and-locate, and its (control, x, y)
#       triple is exactly what a fallback report needs. It is
#       called ONLY after pywinauto found nothing (uia.py), so it
#       can never shadow a pywinauto match, and its result is
#       labelled "easy-uiauto pilot" wherever it appears.

_easy_uiauto_override = None  # test seam: a fake locate function


def easy_uiauto_status() -> str:
    """Availability of the easy-uiauto pilot (MIT, optional)."""
    if _easy_uiauto_override is not None:
        return "easy-uiauto pilot: test seam active."
    if not _is_windows():
        return ("easy-uiauto pilot isn't available on this PC yet — "
                "it only works on Windows, and this system isn't "
                "Windows.")
    try:
        import easy_uiauto  # noqa: PLC0415, F401 — presence probe
    except ImportError:
        return ("easy-uiauto pilot isn't installed in this build of "
                "VYUK — the pilot part didn't make it into the package.")
    except Exception as e:  # noqa: BLE001
        return f"easy-uiauto pilot failed to load ({e})."
    return "easy-uiauto pilot is available."


def easy_uiauto_find(name: str, window_title: str = "",
                     control_type: str = "") -> str | None:
    """Fallback find via the easy-uiauto pilot, or None.

    Returns a pilot-labelled report string when the pilot locates
    a control, else None (pilot absent, or pilot found nothing) —
    so callers keep their own not-found wording untouched. Never
    raises, never echoes anything but the control's name/type/
    coordinates (the caller already knows the name it searched)."""
    if _easy_uiauto_override is not None:
        try:
            return _easy_uiauto_override(name, window_title, control_type)
        except Exception:  # noqa: BLE001
            return None
    if not _is_windows():
        return None
    try:
        from easy_uiauto.ctrl import locate_and_prepare  # noqa: PLC0415
        from easy_uiauto.utils import package_location  # noqa: PLC0415
    except Exception:  # noqa: BLE001 — pilot absent
        return None
    try:
        location = package_location(
            window_title or "", name, None,
            control_type or "", 0, "", [], "", {})
        control, x, y = locate_and_prepare(location, {}, timeout=3.0,
                                           interval=0.2)
    except Exception:  # noqa: BLE001 — pilot failure is not a find
        return None
    if control is None:
        return None
    label = ""
    try:
        ctrl_name = getattr(control, "Name", "") or ""
        ctrl_type = getattr(control, "ControlTypeName", "") or ""
        if ctrl_name:
            label = f"'{ctrl_name}'"
            if ctrl_type:
                label += f" ({ctrl_type})"
    except Exception:  # noqa: BLE001
        label = ""
    where = f" at ({x}, {y})" if x is not None and y is not None else ""
    found = label or "a control"
    return (f"pywinauto found no match, but the easy-uiauto pilot "
            f"(HA-12/EY-A1, MIT, fallback only) located {found}"
            f"{where} — it was not clicked or typed into, this is "
            f"a find report only.")
