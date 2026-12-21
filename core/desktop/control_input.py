"""control_input concern extracted from core/control.py (refactor Phase 1 step 4). Behaviour identical; every name here stays importable from core/control."""

import threading
import time

from .control_base import (_DATA_DIR, _is_windows, _routed_backend, _truncate, _input_blocked)
from .cursor_input import (_VK_MAP, _VK_CHAR_MAP, _NAME_BY_VK,
                           _LOCK_VKS, _scan_for_vk,
                           _sendinput_key, _sendinput_scancode,
                           _vk_scan_for_char, _scan_layout_available)
from .control_gesture import (_GESTURE_TAKEOVER_PX, _GESTURE_POLL_S, _GESTURE_REASON, _gesture_lock, _gesture_depth, _gesture_expected, _gesture_watcher, _gesture_position_reader, _gesture_trip_fn, _read_gesture_mouse_pos, _trip_for_gesture, gesture_active, _note_synthetic_mouse_pos, check_gesture_takeover, _gesture_watch_loop, _begin_assistant_gesture, _end_assistant_gesture, assistant_gesture, _foreground_title, _foreground_elevated, _foreground_is_shell, _note_input_pressed, _note_input_released, _expected_lock, _expected_foreground, _foreground_identity_fn, _foreground_identity, note_expected_foreground, get_expected_foreground, clear_expected_foreground, set_expected_foreground, _foreground_label, _foreground_matches, _expectation_refusal, _last_input_tick, _tick_is_newer)


def _password_block() -> str | None:
    """The ONE shared password rule (v5.45, H20 — core/input_guard):
    the refusal text when the focused control is a password field
    (or UIA answered UNKNOWN), else None. A broken guard never
    blocks ordinary typing wholesale: input_guard itself fails
    open only on the no-UIA-at-all path, by design."""
    try:
        from .. import input_guard  # Phase 3 D2b: input_guard stays flat in core/

        return input_guard.typing_blocked_reason()
    except Exception:  # noqa: BLE001
        return None


_TYPE_BATCH_CHARS = 200


def type_text(text: str) -> str:
    """Type text into the currently focused application."""
    _backend = _routed_backend()  # v5.50 (items 41/42)
    if _backend is not None:
        return _backend.type_text(text)
    if text is None:
        return "Nothing to type: no text was given."
    text = str(text)
    if not text:
        return "Nothing to type: text was empty."
    blocked = _input_blocked()
    if blocked:
        return blocked
    # H20: the shared password rule runs BEFORE any keystroke is
    # injected — this path used to have no password check at all.
    password_block = _password_block()
    if password_block:
        return password_block
    # v5.48 (programme item 22): focus discipline — when a
    # focus entry point recorded an expectation, the foreground
    # must STILL be that window before the first keystroke;
    # on a mismatch nothing is typed and the refusal names the
    # window that is focused now. No expectation -> unchanged.
    expectation_block = _expectation_refusal()
    if expectation_block:
        return expectation_block
    # Typing is dispatched with the native Windows SendInput API
    # (core/desktop/uia_send.py's unicode engine — the same
    # keystrokes the UIA typing ladder sends). Off Windows there
    # is no typing engine in this build: the platform backend
    # above already owns non-Windows hosts, so reaching here off
    # Windows means the backend seam failed, and the honest
    # answer is unavailable, not a silent no-op.
    if not _is_windows():
        return ("Typing unavailable: this build of VYUK types with the "
                "native Windows SendInput API, which is not available "
                "on this system.")
    try:
        from .uia_send import _sendinput_type
    except Exception as e:  # noqa: BLE001 — the typing engine is broken
        return f"Could not type text (the typing engine could not be loaded: {e})."
    try:
        _begin_assistant_gesture()
        # Command Deck Phase F: input held for the typing, plus the
        # overlay chip — a character COUNT only, never the text.
        # (Typing into a password field is refused above by the
        # shared password rule, so a type chip never describes
        # password input.) Released in the finally below.
        try:
            from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

            _prod.emit_input_acquired(source="control_type")
            _prod.emit_agent_action("type", chars=len(text))
        except Exception:  # noqa: BLE001 — cosmetic channel, never break
            pass
        # H13: name the destination — captured at dispatch time, so
        # if focus is not where the user thinks it is, the receipt
        # says where the text actually went.
        destination = _foreground_title()
        # v5.46 (programme item 7, A5/D-C3): type in batches and
        # re-check BEFORE EACH batch — (i) the failsafe
        # (_input_blocked) and (ii) the foreground-shell probe.
        # The executor gate decided from the foreground at
        # execute() time, but focus can change before or during
        # typing; if the window that now owns the keyboard has
        # become a terminal/shell, the remaining text must not
        # land in it. The stop is reported honestly, with the
        # number of characters that were actually typed.
        typed_count = 0
        # v5.48 (programme item 22): user-input abort. The
        # last-input tick (core/input_guard.last_input_tick)
        # counts VYUK's OWN synthetic keys too, so the sampling
        # discipline is exact: sample the tick at typing start,
        # then sample it again IMMEDIATELY AFTER each of her
        # batches — that post-batch sample absorbs every tick
        # her own batch produced. Before each SUBSEQUENT batch,
        # only a tick NEWER than the post-batch sample can be
        # the user's own input landing after her typing began,
        # and that stops the type. A None probe (off Windows)
        # skips the check entirely. (SendInput typing itself is
        # transient per-character injection with no hold, so it
        # is not registered with the failsafe — v5.48 item 26.)
        input_baseline = _last_input_tick()
        while typed_count < len(text):
            blocked_now = _input_blocked()
            if blocked_now:
                if typed_count:
                    return (
                        f"{blocked_now} Typing stopped part-way: "
                        f"{typed_count} of {len(text)} character(s) "
                        "had been typed before the stop; the rest "
                        "was not typed."
                    )
                return blocked_now
            if _foreground_is_shell():
                return (
                    "Typing stopped part-way because the focused "
                    "window became a terminal/shell: "
                    f"{typed_count} of {len(text)} character(s) "
                    "were typed before the stop; the rest was "
                    "not typed."
                )
            # Tier 5 L2: re-check the focus expectation before
            # EACH batch, not just once up front — focus moving
            # to a different non-shell window mid-type used to
            # send the remaining batches to the wrong window.
            expectation_now = _expectation_refusal()
            if expectation_now:
                return (
                    "Typing stopped part-way because the focused "
                    "window changed: "
                    f"{typed_count} of {len(text)} character(s) "
                    "were typed before the stop; the rest was "
                    f"not typed. {expectation_now}"
                )
            # Tier 5 L3: check elevation before EACH batch — the
            # old code only checked after the whole text was
            # typed, so earlier batches were sent (and dropped
            # by Windows) yet counted as sent.
            if _foreground_elevated() is True:
                return (
                    "Typing stopped part-way because the focused "
                    "window became elevated: "
                    f"{typed_count} of {len(text)} character(s) "
                    "were typed before the stop; the rest was "
                    "not typed — Windows drops synthetic input "
                    "sent to an elevated process from a "
                    "non-elevated app."
                )
            if typed_count:
                now_tick = _last_input_tick()
                if _tick_is_newer(now_tick, input_baseline):
                    return (
                        "Typing stopped part-way: "
                        f"{typed_count} of {len(text)} character(s) "
                        "had been typed before the stop; the rest "
                        "was not typed — you took over the "
                        "keyboard (new input arrived that wasn't "
                        "VYUK's), so she stopped typing."
                    )
            batch = text[typed_count:typed_count + _TYPE_BATCH_CHARS]
            # SendInput's own return is the accepted-event count:
            # chars_sent counts only fully-sent characters, so a
            # short or aborted batch reports exactly how much
            # landed — the loop never claims the whole batch.
            outcome = _sendinput_type(batch)
            sent_now = getattr(outcome, "chars_sent", None)
            if isinstance(sent_now, bool) \
                    or not isinstance(sent_now, (int, float)) \
                    or sent_now != sent_now \
                    or sent_now in (float("inf"), float("-inf")):
                sent_now = 0
            typed_count += max(0, min(len(batch), int(sent_now)))
            if getattr(outcome, "aborted", None) is True:
                return (
                    "Typing stopped part-way because the focused "
                    "window changed: "
                    f"{typed_count} of {len(text)} character(s) "
                    "had been typed before the stop; the rest "
                    "was not typed."
                )
            if getattr(outcome, "completed", None) is not True:
                if typed_count == 0:
                    return ("Could not type text (SendInput did not "
                            "accept the keystrokes on this system).")
                return (
                    "Typing stopped part-way: "
                    f"{typed_count} of {len(text)} character(s) "
                    "had been typed before the stop; the rest "
                    "was not typed."
                )
            post_batch_tick = _last_input_tick()
            if post_batch_tick is not None:
                input_baseline = post_batch_tick
        # H23a: an elevated foreground window silently DROPS
        # synthetic input from a non-elevated process — claiming
        # "typed" would be a lie, so the receipt says the input
        # could not be delivered instead.
        if _foreground_elevated() is True:
            where = f" ('{destination}')" if destination else ""
            return (
                f"Input could not be delivered to the elevated "
                f"window{where}: Windows drops synthetic input sent "
                "to an elevated process from a non-elevated app, "
                "so the text was not typed there. Run VYUK as "
                "administrator, or type it yourself."
            )
        # R1b: the keystrokes were sent, but the focused app's text
        # cannot be read back — there is no field handle to verify
        # against. The receipt names where the text went (the
        # destination discipline, H13) and says plainly that the
        # landing was not confirmed.
        # B13: the vision landing check asks the B5 backend whether
        # the typed text is on screen (Granite read). Where vision
        # cannot read, the honestly-unverified return stands
        # exactly as before (same message, same kind).
        from .. import tool_outcome as _outcome  # R1b: seam wiring

        result = f"Typed {len(text)} character(s) into the focused app."
        if isinstance(destination, str) and destination.strip():
            shown = "".join(ch for ch in destination
                            if ch.isprintable())
            shown = " ".join(shown.split())[:120]
            if shown:
                result += f" It went to: {shown}."
        return _outcome.hands_landing_check(
            "type", text,
            result + " (Sent as keystrokes; whether the text landed "
            "was not confirmed.)")
    except Exception as e:  # noqa: BLE001
        return f"Could not type text (no display / input access on this system?): {e}"
    finally:
        _end_assistant_gesture()
        try:
            from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

            _prod.emit_input_released(source="control_type")
        except Exception:  # noqa: BLE001 — cosmetic channel, never break
            pass


# Canonical key-name aliases (the gate's normalisation map too —
# core/funnel/tools_gate_shell.py imports this as alias_map):
# "windows" / "super" are the Win key, "return" is Enter, and so
# on, so one spelling never slips past a rule written for another.
_KEY_ALIASES = {
    "enter": "enter", "return": "enter",
    "esc": "esc", "escape": "esc",
    "tab": "tab", "space": "space",
    "backspace": "backspace", "delete": "delete", "del": "delete",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "home": "home", "end": "end",
    "page_up": "page_up", "pageup": "page_up", "pgup": "page_up",
    "page_down": "page_down", "pagedown": "page_down", "pgdn": "page_down",
    "insert": "insert", "caps_lock": "caps_lock", "capslock": "caps_lock",
    "shift": "shift", "ctrl": "ctrl", "control": "ctrl",
    "alt": "alt", "win": "cmd", "windows": "cmd", "cmd": "cmd", "super": "cmd",
    "f1": "f1", "f2": "f2", "f3": "f3", "f4": "f4", "f5": "f5", "f6": "f6",
    "f7": "f7", "f8": "f8", "f9": "f9", "f10": "f10", "f11": "f11", "f12": "f12",
}

# The virtual-key tables live in cursor_input.py now (the ctypes
# hub owns VK resolution); _VK_MAP / _VK_CHAR_MAP are imported
# above and stay re-exportable from here for core/control.


def _key_name(key) -> str:
    """Best-effort display name for a key (for D6 honesty): a
    virtual-key code resolves to its canonical name, a name
    string passes through, a key object reads .char / .name."""
    try:
        if isinstance(key, int):
            return _NAME_BY_VK.get(key, "VK 0x%02X" % key)
        if isinstance(key, str):
            return key
        return str(getattr(key, "char", None) or getattr(key, "name", None)
                   or key)
    except Exception:  # noqa: BLE001 — naming never breaks a call
        return "key"


def _release_failure_note(failed, failsafe: bool) -> str:
    """Honest tail for a hotkey result whose release(s) failed.

    Fix 7 (D6, fail-open audit follow-up): a key whose release raises
    stays physically down while the press itself succeeded, so the
    result must name it. The message keeps the "Pressed hotkey:"
    prefix the control_plus_desktop receipt keys off, and appends
    this note. ``failsafe`` names the rescue: on the failsafe-
    tracked path the failsafe has the key tracked and releases it
    on the next trip; on paths without failsafe registration the
    user taps the key.
    """
    names = ", ".join(failed)
    if failsafe:
        return (" — but the release of %s failed, so %s may still be "
                "physically down. The failsafe has it tracked and will "
                "release it on the next trip (takeover gesture, "
                "heartbeat starvation, or stop)."
                % (names, names))
    return (" — but the release of %s failed, so %s may still be "
            "physically down. Tap the key yourself to release it — "
            "there is no automatic rescue on this path."
            % (names, names))


def _resolve_hotkey_presses(parts, force_scancode: bool = False):
    """Resolve '+'-split key parts to press specs, BEFORE any key
    goes down (a resolution failure refuses the whole combo with
    nothing sent).

    Returns (presses, error): presses is a list of (events, part)
    where events is a list of (kind, code, vk, name) in key-down
    order — kind "vk" or "scan", code the VK or scan code, vk the
    VK registered with the failsafe, name the display name for a
    release-failure note. error is None on success, else the
    refusal string (the exact wording press_hotkey returned
    inline before this extraction — Phase 10d moved the loop
    verbatim so press_hotkey, hold_key and the input ladder
    resolve keys one way).

    GAPS-5 (BLOCKS #8): the scan-code rung — a single
    punctuation character is resolved through the CURRENT
    keyboard layout (VkKeyScanW -> VK + shift, MapVirtualKeyW
    -> scan code) and sent as KEYEVENTF_SCANCODE events. The VK
    path cannot express these characters layout-independently:
    _VK_CHAR_MAP hard-codes US-layout VKs, so e.g. '-' sent as
    VK_OEM_MINUS produces 'ß' on a German layout. Named keys
    and letters/digits stay on the VK path (a hotkey names a
    key by character, and the VK for a letter IS its code —
    the scan-code physical key for 'a' is 'q' on AZERTY, so
    letters must never take this rung). A character the layout
    cannot produce falls back to the VK table when the layout
    API is unavailable (the resolver cannot tell that from
    "unmappable", and the VK path is today's behaviour there);
    when the layout API answers and the character is genuinely
    not on it, the refusal says so instead of mistyping.
    A scan-pressed key is registered with the failsafe under
    its resolved VK: the OS key state is VK-keyed, so a trip
    releases it with the existing VK key-up path.

    force_scancode=True is the input ladder's R3 rung: EVERY
    part must resolve to scan-code events (named keys and
    letters via MapVirtualKeyW on their VK). A part with no
    scan code refuses the whole combo instead of mistyping —
    the ladder then reports the rung as failed, it does not
    fall back silently to VK."""
    presses = []
    for part in parts:
        if part in _VK_MAP:
            vk = _VK_MAP[part]
            if force_scancode:
                scan = _scan_for_vk(vk)
                if not scan:
                    return (None,
                            f"Cannot press '{part}' as a scan-code "
                            "key: this keyboard layout has no scan "
                            "code for it.")
                presses.append(( (("scan", scan, vk,
                                   _key_name(vk)),), part))
            else:
                presses.append(( (("vk", vk, vk, _key_name(vk)),), part))
        elif len(part) == 1 and part.isalnum():
            # Letters/digits: ord(upper) IS the VK code.
            vk = ord(part.upper())
            if force_scancode:
                scan = _scan_for_vk(vk)
                if not scan:
                    return (None,
                            f"Cannot press '{part}' as a scan-code "
                            "key: this keyboard layout has no scan "
                            "code for it.")
                presses.append(( (("scan", scan, vk,
                                   _key_name(vk)),), part))
            else:
                presses.append(( (("vk", vk, vk, _key_name(vk)),), part))
        elif len(part) == 1:
            spec = _vk_scan_for_char(part)
            if spec is not None:
                scan, shift_scan, vk = spec
                if shift_scan:
                    presses.append((
                        (("scan", shift_scan, 0x10, "shift"),
                         ("scan", scan, vk, part)), part))
                else:
                    presses.append((
                        (("scan", scan, vk, part),), part))
            elif part in _VK_CHAR_MAP and not _scan_layout_available() \
                    and not force_scancode:
                # Layout API unavailable: the VK path, today's
                # behaviour — the best effort when the layout
                # cannot be consulted. (Not taken on the
                # force-scancode rung: there, an unmappable
                # character refuses rather than mistyping.)
                vk = _VK_CHAR_MAP[part]
                presses.append(( (("vk", vk, vk, _key_name(vk)),), part))
            elif part in _VK_CHAR_MAP:
                return (None,
                        f"Cannot press '{part}': this keyboard "
                        "layout has no key for it.")
            else:
                return (None,
                        f"Unknown key name: '{part}'. Use names like "
                        "ctrl, alt, shift, enter, tab, esc, f1-f12, "
                        "or a single character.")
        else:
            return (None,
                    f"Unknown key name: '{part}'. Use names like "
                    "ctrl, alt, shift, enter, tab, esc, f1-f12, "
                    "or a single character.")
    return (presses, None)


def _send_key_event(kind, code, key_up: bool = False) -> bool:
    """One key event through the hub, in the event shape the
    press spec names: "scan" sends a scan-code event (VK 0),
    anything else a virtual-key event. True only if Windows
    accepted it; False anywhere else. Never raises."""
    if kind == "scan":
        return _sendinput_scancode(code, key_up=key_up)
    return _sendinput_key(code, key_up=key_up)


def press_hotkey(keys: str, mode: str = "vk") -> str:
    """Press a single key or a '+'-separated combo, e.g. 'ctrl+c', 'alt+tab', 'enter'.

    mode "vk" (default) resolves like always; mode "scancode"
    forces the scan-code rung for every part (Phase 10d — the
    input ladder's R3 for hotkeys), refusing a part with no
    scan code instead of mistyping. The funnel schema does not
    expose mode, so ordinary calls are byte-identical.

    D6 reliability note (fail-open audit; Fix 7 CLOSED it): "Pressed
    hotkey" means the keys were SENT (pressed). A release that raises
    is no longer swallowed: the message names the stuck key(s) and
    the rescue (failsafe-tracked here — the keys are registered
    with the failsafe as they go down; tap-the-key on paths
    without failsafe registration). The control_plus_desktop
    "Sent" receipt keys off this message's prefix and inherits the
    same caveat (sent, not released) — the stuck-key note travels
    with it because the prefix is unchanged.
    """
    _backend = _routed_backend()  # v5.50 (items 41/42)
    # Mode is validated before routing: a backend that ignores
    # mode must never silently press VK for a scan-code request.
    mode = str(mode or "vk").strip().lower()
    if mode not in ("vk", "scancode"):
        return ("Unknown hotkey mode '%s': 'vk' or 'scancode'."
                % mode)
    if _backend is not None:
        return _backend.press_hotkey(keys)
    if not keys or not str(keys).strip():
        return "No keys given. Example: 'ctrl+c', 'alt+tab' or 'enter'."
    # Tier 5 L4(b): the literal "+" key — "ctrl++" means Ctrl
    # plus the "+" key, and "plus" is accepted as its spelling.
    # (A plain split("+") turned "+" into empties and refused
    # with "No keys given".)
    raw_keys = str(keys).strip()
    if raw_keys == "+" or raw_keys.lower() == "plus":
        parts = ["+"]
    else:
        parts = [p.strip().lower()
                 for p in raw_keys.replace("++", "+plus+").split("+")
                 if p.strip()]
        parts = ["+" if p == "plus" else p for p in parts]
    if not parts:
        return "No keys given. Example: 'ctrl+c', 'alt+tab' or 'enter'."
    blocked = _input_blocked()
    if blocked:
        return blocked
    # Tier 5 L4(a): the password gate type_text has — a hotkey
    # (e.g. Enter) must not land in a password field. No shell
    # gate here, by design: hotkeys are the deliberate way to act
    # in a terminal (Ctrl+C to interrupt, Ctrl+L to clear), so a
    # blanket shell refusal would remove a legitimate control
    # path; the expectation gate below still applies.
    password_block = _password_block()
    if password_block:
        return password_block
    # v5.48 (programme item 22): focus discipline, same gate as
    # type_text — a recorded expectation must still match the
    # foreground before the first key goes down.
    expectation_block = _expectation_refusal()
    if expectation_block:
        return expectation_block

    # The one path: native Windows SendInput with virtual-key
    # codes (core/desktop/cursor_input.py). Every key that goes
    # down is released in a finally (v4.4): a mid-combo failure
    # used to leave modifiers physically held — the user's
    # keyboard then "misbehaves" until they tap the stuck key
    # themselves (audit_hands MAJOR). Off Windows there is no
    # hotkey engine in this build (the platform backend above
    # already owns non-Windows hosts).
    if not _is_windows():
        return ("Hotkey control unavailable: this build of VYUK sends "
                "hotkeys with the native Windows SendInput API, which "
                "is not available on this system.")
    # GAPS-5 (BLOCKS #8): resolution — every part becomes a press
    # spec BEFORE any key goes down (a resolution failure refuses
    # the whole combo with nothing sent, as before). The resolver
    # is _resolve_hotkey_presses above; press_hotkey, hold_key
    # and the input ladder share it.
    presses, _resolve_error = _resolve_hotkey_presses(
        parts, force_scancode=(mode == "scancode"))
    if _resolve_error is not None:
        return _resolve_error
    sent = []  # (kind, code, vk, name) per key-down that landed, in order
    _release_failed = []  # Fix 7 (D6): release failures are
    # collected, never swallowed — a key whose release fails
    # stays physically down, and the message must say so.
    _press_error = None
    _begin_assistant_gesture()
    # Command Deck Phase F: input held for the combo, plus the
    # overlay chip (the combo itself — a combo is not text).
    # Released after _end_assistant_gesture below.
    try:
        from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

        _prod.emit_input_acquired(source="control_hotkey")
        _prod.emit_agent_action("hotkey", label="+".join(parts))
    except Exception:  # noqa: BLE001 — cosmetic channel, never break
        pass
    try:
        for events, _spec_name in presses:
            for kind, code, vk, name in events:
                if kind == "scan":
                    ok = _sendinput_scancode(code)
                else:
                    ok = _sendinput_key(code)
                if not ok:
                    raise RuntimeError(
                        "SendInput did not accept the key-down event")
                sent.append((kind, code, vk, name))
                # v5.48 (programme item 26): register the hold
                # with the failsafe — a trip now releases exactly
                # the keys still down, through the same SendInput
                # key-up the finally below uses. Unregistered in
                # the finally as each release lands; a FAILED
                # release leaves the entry tracked, which is
                # precisely the stuck-key case the failsafe
                # exists for. A scan-pressed key registers under
                # its resolved VK (GAPS-5): the OS key state is
                # VK-keyed, so a trip releases it with the
                # existing VK key-up path.
                _note_input_pressed("key", vk)
    except Exception as e:  # noqa: BLE001 — recorded, not
        # returned yet: the finally below still has to release
        # whatever went down, and a release failure there is
        # part of the same answer.
        _press_error = e
    finally:
        for kind, code, vk, name in reversed(sent):
            try:
                if kind == "scan":
                    ok = _sendinput_scancode(code, key_up=True)
                else:
                    ok = _sendinput_key(code, key_up=True)
                if not ok:
                    raise RuntimeError(
                        "SendInput did not accept the key-up event")
            except Exception:  # noqa: BLE001 — Fix 7 (D6):
                # the release failed: leave the failsafe entry
                # tracked (it is the rescue) AND name the key.
                _release_failed.append(name)
            else:
                _note_input_released("key", vk)
        _end_assistant_gesture()
        try:
            from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

            _prod.emit_input_released(source="control_hotkey")
        except Exception:  # noqa: BLE001 — cosmetic channel, never break
            pass
    if _press_error is not None:
        _msg = (f"Could not press hotkey '{keys}' (SendInput did not "
                f"accept the key event: {_press_error})")
        if _release_failed:
            _msg += _release_failure_note(_release_failed,
                                          failsafe=True)
        return _msg
    if _release_failed:
        return ("Pressed hotkey: %s%s"
                % ("+".join(parts),
                   _release_failure_note(_release_failed,
                                         failsafe=True)))
    # R1b: the key event was sent, but no OS read-back exists
    # for whether the app acted on it — mark it honestly
    # unverified. (The release-failed returns above stay plain:
    # they already name the failure, D6.)
    from .. import tool_outcome as _outcome  # R1b: seam wiring

    return _outcome.unverified(
        "Pressed hotkey: %s (sent — whether the app acted on it "
        "was not confirmed.)" % "+".join(parts),
        "no OS read-back exists for a sent key event")


# ---------------------------------------------------------------------------
# Phase 10d — key hold (the one composable gap §4e.1).
#
# press_hotkey always presses AND releases in one call. Games and
# pro apps need the other half: hold a key down for a duration
# ("hold W to walk"), or hold it until a later release call
# ("hold Shift while I drag" is the modifier_drag composition;
# a cross-call hold is hold_key with no duration). The
# primitives existed (_sendinput_key down/up); no brain tool
# composed them. This is a composition, not a new rung: the
# events are the same hub SendInput events press_hotkey sends,
# in the same shapes (VK, or scan-code when mode="scancode").
# ---------------------------------------------------------------------------

#: Hard cap on one hold, seconds. A hold that outlives its step
#: must end by itself: a stuck movement key in a game is a
#: runaway character, not a slow typist. 10 s is the plan's
#: default — NEEDS FIELD CHECK to tune (the field check's
#: "walk forward for three seconds" proof uses 3 s; nothing in
#: the proofs needs more than 10 s).
MAX_HOLD_S = 10.0

#: Minimum hold, seconds. Below this a hold is a press — the
#: caller should use press_hotkey.
MIN_HOLD_S = 0.1

#: The timing rung's longer retry (input ladder R4): a hold
#: retried once at twice the duration, still capped.
_HOLD_RETRY_FACTOR = 2.0

#: Cross-call holds live here: vk -> entry on the Windows path,
#: ("key", label) -> entry on a backend-routed path (M3). An
#: entry is owned by exactly one releaser — hold_key's watchdog
#: thread or an explicit release_key call — whichever pops it
#: from this dict first under _HELD_KEYS_LOCK. The failsafe
#: registry is the OTHER record of the same hold (note_input_pressed
#: at press time); both are cleared on release, and a failsafe
#: trip releases the key through the failsafe's own path — on
#: the Windows path only (see _watchdog_release).
_HELD_KEYS = {}
_HELD_KEYS_LOCK = threading.Lock()


def _hold_keys_down(presses):
    """Send key-down for every event in `presses` (the
    _resolve_hotkey_presses shape), registering each with the
    failsafe as it lands — the same discipline as press_hotkey's
    down loop, minus the release half.

    Returns (sent, error): sent is the flat list of
    (kind, code, vk, name) that went down, in order; error is
    None, or the SendInput failure. On error the keys that
    already went down are released here before returning, so a
    failed hold never leaves a partial combo down."""
    sent = []
    for events, _spec_name in presses:
        for kind, code, vk, name in events:
            if not _send_key_event(kind, code):
                _release_keys_up(sent)
                return ([], "SendInput did not accept the key-down "
                            f"event for '{name}'")
            sent.append((kind, code, vk, name))
            _note_input_pressed("key", vk)
    return (sent, None)


def _release_keys_up(sent):
    """Send key-up for every event in `sent`, in reverse order,
    unregistering each from the failsafe as its release lands
    (press_hotkey's finally, factored out). Returns the list of
    names whose release failed — a failed release stays tracked
    by the failsafe, which is precisely the stuck-key case the
    failsafe exists for. Never raises."""
    failed = []
    for kind, code, vk, name in reversed(sent):
        try:
            ok = _send_key_event(kind, code, key_up=True)
            if not ok:
                raise RuntimeError(
                    "SendInput did not accept the key-up event")
        except Exception:  # noqa: BLE001 — Fix 7 (D6): a release
            # failure is collected, never swallowed.
            failed.append(name)
        else:
            _note_input_released("key", vk)
    return failed


def _watchdog_release(key):
    """The indefinite-hold watchdog: pop this key's entry (if
    still held — release_key may have owned it already) and
    release it. Called from the watchdog thread after
    MAX_HOLD_S. ``key`` is the full ``_HELD_KEYS`` key:
    ``("key", vk)`` on the Windows path, ``("key", label)`` on
    a backend-routed path (M3). A Windows entry releases
    through the SendInput hub (a release failure stays tracked
    by the failsafe and is named in the status surface, never
    swallowed here); a backend entry releases through the
    backend, whose own provider keeps the key recorded when
    its key-up fails so a later explicit release can retry it.
    Never raises."""
    with _HELD_KEYS_LOCK:
        entry = _HELD_KEYS.pop(key, None)
    if entry is None:
        return
    backend = entry.get("backend")
    if backend is not None:
        try:
            backend.release_key(entry.get("label") or "")
        except Exception:  # noqa: BLE001 — watchdog release never raises
            pass
        return
    _release_keys_up(entry["sent"])


def _hold_watchdog(key, stop_event):
    """Wait MAX_HOLD_S for the stop event (an explicit
    release_key), then auto-release. Daemon thread: if the
    process dies mid-hold the thread dies with it — the key
    can then only be released by the user, which the hold
    result says plainly. ``key`` is the full ``_HELD_KEYS``
    key (see :func:`_watchdog_release`)."""
    stop_event.wait(MAX_HOLD_S)
    if stop_event.is_set():
        return
    _watchdog_release(key)


def _hold_key_via_backend(backend, keys, label, duration_s):
    """The backend-routed half of :func:`hold_key` (M3, Mac
    catch-up): the key-down goes through the serving platform
    backend (on macOS: CGEventPost key-down via MacNative),
    and the duration / watchdog / failsafe-trip discipline
    mirrors the Windows path exactly — same cap, same
    sliced sleep so a trip ends a timed hold early, same
    receipts. The one difference the caller must know: a
    failsafe trip does NOT release a CROSS-CALL backend hold
    (the failsafe's release path is SendInput-keyed); the
    watchdog cap is the rescue there, and the receipt says
    so instead of claiming the trip releases it."""
    from .. import tool_outcome as _outcome  # R1b: seam wiring

    _begin_assistant_gesture()
    try:
        from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

        _prod.emit_input_acquired(source="control_hold_key")
        _prod.emit_agent_action("hold_key", label=label)
    except Exception:  # noqa: BLE001 — cosmetic channel, never break
        pass
    try:
        receipt = backend.hold_key(keys)
    except Exception as exc:  # noqa: BLE001 — backend failure: no hold
        _end_assistant_gesture()
        return f"Could not hold '{label}': {exc}."
    if not str(receipt or "").startswith("Holding "):
        # An honest refusal from the backend (unknown key, the
        # trust gate, a failed post) — nothing is down.
        _end_assistant_gesture()
        return str(receipt)
    if duration_s is None:
        # Cross-call hold: one entry for the whole combo (the
        # backend owns the per-key record); the watchdog pops
        # the entry to own the release, and release_key pops it
        # to own it instead.
        stop_event = threading.Event()
        with _HELD_KEYS_LOCK:
            _HELD_KEYS[("key", label)] = {
                "backend": backend, "label": label,
                "stop": stop_event,
            }
        thread = threading.Thread(
            target=_hold_watchdog, args=(("key", label), stop_event),
            daemon=True)
        thread.start()
        _end_assistant_gesture()
        return _outcome.unverified(
            f"Holding {label} (no duration given — call "
            f"release_key('{label}') to end it; it releases "
            f"itself after {MAX_HOLD_S:g} s at the latest. A "
            "failsafe trip does not release a held key on this "
            "system — the watchdog cap is the rescue, so release "
            "it explicitly when done).",
            "no OS read-back exists for a held key event")
    # Timed hold: sleep in slices so a failsafe trip ends the
    # hold early instead of sleeping through it. The release
    # below runs in a finally — a timed hold always ends in
    # this call.
    tripped_early = False
    release_failed_receipt = None
    try:
        deadline = time.monotonic() + duration_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.05, remaining))
            if _input_blocked():
                tripped_early = True
                break
    finally:
        try:
            release_receipt = backend.release_key(keys)
        except Exception as exc:  # noqa: BLE001 — release failure named
            release_failed_receipt = (
                f"Could not release {label}: {exc} — {label} may "
                "still be physically down. Tap the key yourself "
                "to release it.")
        else:
            if str(release_receipt or "").startswith(
                    "Could not release"):
                release_failed_receipt = str(release_receipt)
        _end_assistant_gesture()
        try:
            from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

            _prod.emit_input_released(source="control_hold_key")
        except Exception:  # noqa: BLE001 — cosmetic channel, never break
            pass
    if release_failed_receipt is not None:
        return (f"Held {label} for {duration_s:g} s — "
                f"{release_failed_receipt}")
    if tripped_early:
        return (f"Held {label} until the failsafe tripped, then "
                "released it immediately — the hold ended early "
                "instead of running its full duration.")
    return _outcome.unverified(
        f"Held {label} for {duration_s:g} s (sent — whether the "
        "app acted on it was not confirmed.)",
        "no OS read-back exists for a held key event")


def _release_key_via_backend(backend, keys, label):
    """The backend-routed half of :func:`release_key` (M3):
    cancel the watchdog entry for this combo, then release
    through the backend. The backend's own receipt is the
    answer (it names a stuck key and the rescue); a key-up
    failure stays recorded in the provider, so a later
    explicit release can retry it."""
    with _HELD_KEYS_LOCK:
        entry = _HELD_KEYS.pop(("key", label), None)
    if entry is not None:
        entry["stop"].set()
    try:
        return str(backend.release_key(keys))
    except Exception as exc:  # noqa: BLE001 — backend failure: honest
        return (f"Could not release {label}: the key-up could not "
                f"be sent ({exc}) — {label} may still be physically "
                "down. Tap the key yourself to release it.")


def hold_key(keys: str, duration_s=None, mode: str = "vk") -> str:
    """Hold a key (or '+'-separated combo) down.

    duration_s given: block for that many seconds, then
    release — "hold W for three seconds to walk forward".
    duration_s omitted (None): hold until a later release_key
    call, with a hard auto-release at MAX_HOLD_S (10 s) by a
    watchdog thread — a cross-call hold can never outlive the
    cap. mode "vk" resolves like press_hotkey; mode
    "scancode" forces the scan-code rung for every part (the
    input ladder's R3), refusing a part with no scan code
    instead of mistyping.

    Lock keys (caps_lock, num_lock, scroll_lock) are refused:
    they are state toggles, not held keys (failsafe H23b — a
    release sweep must never send them a key-up).

    The result is marked unverified, exactly like press_hotkey:
    no OS read-back exists for whether the app acted on a held
    key. A hold interrupted by a failsafe trip releases the key
    immediately and says so — the key is never left down after
    a trip. (On a backend-routed host the trip releases a TIMED
    hold the same way; a CROSS-CALL backend hold is released
    only by its watchdog cap or an explicit release_key — the
    failsafe's release path is SendInput-keyed — and the
    cross-call receipt says so.)

    M3 (Mac catch-up): routed through the platform backend
    when one serves (``backend.hold_key`` / ``backend.release_key``
    — on macOS: CGEventPost key-down/up via MacNative). The
    backend resolves key names itself (its CG keycode table);
    ``mode="scancode"`` has no separate rung there — the
    keycode IS the physical key — so a routed hold resolves
    with the plain rung instead of refusing a part with no scan
    code. The Windows path below is unchanged.
    """
    if not keys or not str(keys).strip():
        return "No keys given to hold. Example: hold_key('w', 3)."
    parts = [p.strip().lower() for p in str(keys).split("+") if p.strip()]
    if not parts:
        return "No keys given to hold. Example: hold_key('w', 3)."
    mode = str(mode or "vk").strip().lower()
    if mode not in ("vk", "scancode"):
        return ("Unknown hold mode '%s': 'vk' or 'scancode'."
                % mode)
    if duration_s is not None:
        try:
            duration_s = float(duration_s)
        except (TypeError, ValueError):
            return ("Hold duration must be a number of seconds "
                    f"(got {duration_s!r}).")
        if duration_s < MIN_HOLD_S or duration_s > MAX_HOLD_S:
            return (f"Hold duration must be between {MIN_HOLD_S} "
                    f"and {MAX_HOLD_S} seconds (got {duration_s}). "
                    "A longer hold is refused, not clamped — a "
                    "stuck movement key is a runaway character.")
    # M3: the serving backend is consulted before resolution —
    # a routed hold resolves with the plain rung (see the
    # docstring: no scan-code rung on macOS), and the resolved
    # VKs below are then only the lock-key check + the label.
    # The route fires only for a darwin backend: every backend
    # carries the mixin methods, but only the macOS one has a
    # real hold engine behind them — a Linux backend's hold
    # would answer with its unavailable sentence, and the
    # Windows refusal below stays the honest answer there.
    _backend = _routed_backend()
    _backend_hold = (
        _backend is not None
        and getattr(_backend, "name", "") == "darwin"
        and callable(getattr(_backend, "hold_key", None)))
    # Resolution runs before the platform check: it is pure
    # (VK tables; the layout APIs fail soft off Windows), so an
    # unknown key or a lock key gets its own refusal instead of
    # the generic "not Windows" one.
    presses, _resolve_error = _resolve_hotkey_presses(
        parts, force_scancode=(mode == "scancode" and not _backend_hold))
    if _resolve_error is not None:
        return _resolve_error
    for _events, _part in presses:
        for _kind, _code, vk, name in _events:
            if vk in _LOCK_VKS:
                return (f"Cannot hold '{name}': lock keys are state "
                        "toggles, not held keys — holding one would "
                        "flip the user's lock state instead of "
                        "pressing a key.")
    blocked = _input_blocked()
    if blocked:
        return blocked
    expectation_block = _expectation_refusal()
    if expectation_block:
        return expectation_block
    if _backend_hold:
        return _hold_key_via_backend(
            _backend, keys, "+".join(parts), duration_s)
    if not _is_windows():
        return ("Key hold unavailable: this build of VYUK sends "
                "keys with the native Windows SendInput API, which "
                "is not available on this system.")
    label = "+".join(parts)
    _begin_assistant_gesture()
    try:
        from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

        _prod.emit_input_acquired(source="control_hold_key")
        _prod.emit_agent_action("hold_key", label=label)
    except Exception:  # noqa: BLE001 — cosmetic channel, never break
        pass
    sent, _down_error = _hold_keys_down(presses)
    if _down_error is not None:
        _end_assistant_gesture()
        return f"Could not hold '{label}': {_down_error}."
    if duration_s is None:
        # Cross-call hold: the watchdog owns the cap, NOT this
        # call's finally — returning here must NOT release the
        # keys. One entry per key (a combo holds each part); the
        # watchdog pops the entry to own the release, and
        # release_key pops it to own it instead.
        for _kind, _code, vk, _name in sent:
            stop_event = threading.Event()
            with _HELD_KEYS_LOCK:
                _HELD_KEYS[("key", vk)] = {
                    "sent": [(k, c, v, n) for k, c, v, n in sent
                             if v == vk],
                    "stop": stop_event,
                }
            thread = threading.Thread(
                target=_hold_watchdog, args=(("key", vk), stop_event),
                daemon=True)
            thread.start()
        _end_assistant_gesture()
        from .. import tool_outcome as _outcome  # R1b: seam wiring

        return _outcome.unverified(
            f"Holding {label} (no duration given — call "
            f"release_key('{label}') to end it; it releases "
            f"itself after {MAX_HOLD_S:g} s at the latest, and "
            "a failsafe trip releases it immediately).",
            "no OS read-back exists for a held key event")
    # Timed hold: sleep in slices so a failsafe trip ends the
    # hold early instead of sleeping through it. The release
    # below runs in a finally — a timed hold always ends in
    # this call.
    tripped_early = False
    try:
        deadline = time.monotonic() + duration_s
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.05, remaining))
            if _input_blocked():
                tripped_early = True
                break
    finally:
        _release_failed = _release_keys_up(sent)
        _end_assistant_gesture()
        try:
            from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

            _prod.emit_input_released(source="control_hold_key")
        except Exception:  # noqa: BLE001 — cosmetic channel, never break
            pass
    if _release_failed:
        return ("Held %s for %s s%s"
                % (label, duration_s,
                   _release_failure_note(_release_failed,
                                         failsafe=True)))
    if tripped_early:
        return (f"Held {label} until the failsafe tripped, then "
                "released it immediately — the hold ended early "
                "instead of running its full duration.")
    from .. import tool_outcome as _outcome  # R1b: seam wiring

    return _outcome.unverified(
        f"Held {label} for {duration_s:g} s (sent — whether the "
        "app acted on it was not confirmed.)",
        "no OS read-back exists for a held key event")


def release_key(keys: str) -> str:
    """Release a key (or '+'-separated combo) VYUK is holding —
    the end of a cross-call hold_key with no duration, or the
    rescue for a key whose release failed (the failsafe tracks
    it, but an explicit release is the fastest way out).

    Sends a key-up for each resolved part and unregisters it
    from the failsafe; a held entry's watchdog is cancelled so
    it does not release twice. A key VYUK was not recorded as
    holding still gets a key-up (a no-op in Windows when the
    key is already up) and the result says so — the call is a
    rescue, not a claim. M3 (Mac catch-up): routed through the
    platform backend when one serves (``backend.release_key``
    — on macOS: CGEventPost key-up via MacNative); the backend
    keeps a key recorded when its key-up fails, so a later
    explicit release can retry it.
    """
    if not keys or not str(keys).strip():
        return "No keys given to release. Example: release_key('w')."
    parts = [p.strip().lower() for p in str(keys).split("+") if p.strip()]
    if not parts:
        return "No keys given to release. Example: release_key('w')."
    # Resolution first (pure, same reason as hold_key): an
    # unknown key gets its own refusal.
    presses, _resolve_error = _resolve_hotkey_presses(parts)
    if _resolve_error is not None:
        return _resolve_error
    blocked = _input_blocked()
    if blocked:
        return blocked
    # M3: the serving backend owns the release (the hold it
    # recorded lives in the backend's own record, not in the
    # Windows VK table) — route before the platform check, but
    # only for a darwin backend (see hold_key: only the macOS
    # backend has a real release engine).
    _backend = _routed_backend()
    if _backend is not None and getattr(
            _backend, "name", "") == "darwin" and callable(
            getattr(_backend, "release_key", None)):
        return _release_key_via_backend(_backend, keys, "+".join(parts))
    if not _is_windows():
        return ("Key release unavailable: this build of VYUK sends "
                "keys with the native Windows SendInput API, which "
                "is not available on this system.")
    label = "+".join(parts)
    was_held = []
    for _events, _part in presses:
        for _kind, _code, vk, _name in _events:
            with _HELD_KEYS_LOCK:
                entry = _HELD_KEYS.pop(("key", vk), None)
            if entry is not None:
                entry["stop"].set()
                was_held.append(_key_name(vk))
    sent = [(kind, code, vk, name)
            for events, _part in presses
            for kind, code, vk, name in events]
    _release_failed = _release_keys_up(sent)
    if _release_failed:
        return ("Could not release %s: the key-up was not accepted "
                "for %s — %s may still be physically down. The "
                "failsafe has it tracked and will release it on "
                "the next trip."
                % (label, ", ".join(_release_failed),
                   ", ".join(_release_failed)))
    if was_held:
        return f"Released {label} (was held by VYUK)."
    return (f"Released {label}. It was not recorded as held by "
            "VYUK — a key-up was sent anyway as a rescue, which "
            "is a no-op when the key is already up.")


def mouse_control(action: str, x: int = None, y: int = None, amount: int = 3) -> str:
    """Move/click/scroll the mouse. action: move/click/double_click/right_click/scroll."""
def mouse_control(action: str, x: int = None, y: int = None, amount: int = 3,
                  confirm: bool = False) -> str:
    """Move/click/scroll the mouse. action: move/click/double_click/right_click/scroll.

    Tier 5 M13: a click with no coordinates needs confirm=true
    (it would otherwise click wherever the pointer happens to
    be); the focus expectation is consulted before dispatching,
    as type_text / press_hotkey already do."""
    _backend = _routed_backend()  # v5.50 (items 41/42)
    if _backend is not None:
        return _backend.mouse_control(action, x=x, y=y, amount=amount)
    action = (action or "").strip().lower()
    valid = ("move", "click", "double_click", "right_click", "scroll")
    if action not in valid:
        return f"Unknown mouse action: '{action}'. Use one of: {', '.join(valid)}."
    blocked = _input_blocked()
    if blocked:
        return blocked
    expectation_block = _expectation_refusal()
    if expectation_block:
        return expectation_block
    # v4.4: exactly one coordinate is a caller error, never a silent
    # click wherever the pointer happens to be (audit_core MINOR:
    # mouse_control("click", x=500) clicked at the current position
    # while the brain believed it clicked at x=500).
    if (x is None) != (y is None):
        return (
            "Mouse actions need both x and y coordinates (or neither) "
            f"— got only {'x' if x is not None else 'y'}, so nothing was done."
        )
    # The mouse is driven with the native Windows SendInput API
    # through the cursor hub (core/desktop/cursor_input.py) — the
    # same handle the cursor tools use. Off Windows there is no
    # mouse engine in this build (the platform backend above
    # already owns non-Windows hosts).
    try:
        from .cursor_input import _mouse_controller
    except Exception as e:  # noqa: BLE001 — the cursor hub is broken
        return f"Mouse control unavailable (the cursor engine could not be loaded: {e})."
    mouse, Button, err = _mouse_controller()
    if mouse is None:
        return err
    try:
        _begin_assistant_gesture()
        clamped = False
        if x is not None and y is not None:
            # Same virtual-bounds fence the cursor pack applies
            # (imported, not duplicated — one fence for every hand).
            from .cursor import _fence_point  # Phase 3 D4d: cursor hub now in core/desktop/; D2b interim closed

            fx, fy = _fence_point(int(x), int(y))
            clamped = (fx, fy) != (int(x), int(y))
            # Note the target BEFORE dispatching, so the gesture
            # watcher never mistakes her own move for a takeover.
            _note_synthetic_mouse_pos((fx, fy))
            mouse.position = (fx, fy)
            x, y = fx, fy
        elif action == "move":
            return "Mouse 'move' needs both x and y coordinates."
        note = " (target clamped to the edge of the screen)" if clamped else ""
        if action == "move":
            # R1b: read the position back — setting mouse.position
            # is not proof it landed there. A matching read-back
            # keeps the v5.8 receipt byte-identical; a mismatch or
            # an unreadable position is reported honestly.
            try:
                pos = mouse.position
                landed = (int(pos[0]), int(pos[1]))
            except Exception:  # noqa: BLE001 — position unreadable
                landed = None
            if landed is not None and landed == (int(x), int(y)):
                return f"Moved mouse to ({int(x)}, {int(y)}){note}."
            if landed is not None:
                return (
                    f"Asked the mouse to move to ({int(x)}, {int(y)}), "
                    f"but it reads at ({landed[0]}, {landed[1]}) "
                    "instead — the move did not land where asked."
                )
            return (
                f"Asked the mouse to move to ({int(x)}, {int(y)}), but "
                "the position could not be read back to confirm it."
            )
        # v5.8: click-family actions get the cursor's receipt — the
        # result names the control under the landing point (after the
        # fence above) and notes a focus change. Shared with
        # cursor_control via core/desktop/cursor.py (imported, not
        # duplicated — one receipt for every hand). Move and scroll
        # are untouched. The failsafe already refused above, so this
        # never runs while tripped.
        id_note = ""
        fg_before = None
        if action in ("click", "double_click", "right_click"):
            from .cursor import _focus_change_note, _identify_click_point  # Phase 3 D4d: cursor hub now in core/desktop/; D2b interim closed

            if x is not None and y is not None:
                landing = (int(x), int(y))
            else:
                try:
                    pos = mouse.position
                    landing = (int(pos[0]), int(pos[1]))
                except Exception:  # noqa: BLE001 — position unreadable
                    landing = None
            if landing is not None:
                id_note, fg_before = _identify_click_point(*landing)

            def _receipt() -> str:
                return id_note + _focus_change_note(fg_before)

        if action in ("click", "double_click", "right_click"):
            # Tier 5 M13: no coordinates + no explicit confirm =
            # refuse. The old code silently clicked wherever the
            # pointer happened to be — the case the v4.4 comment
            # above warns about.
            if x is None and y is None and not confirm:
                return (
                    f"Mouse '{action}' needs both x and y "
                    "coordinates — without them it would click "
                    "wherever the pointer happens to be. Pass x "
                    "and y, or say yes to confirm it in VYUK's "
                    "window to click at the current pointer position."
                )
            # H23a: dispatch, then honesty about delivery — an
            # elevated foreground window drops synthetic input
            # from a non-elevated process, so the receipt must not
            # claim the click landed there.
            verb = {"click": ("Clicked (left button)", mouse.click,
                              (Button.left, 1)),
                    "double_click": ("Double-clicked (left button)",
                                     mouse.click, (Button.left, 2)),
                    "right_click": ("Right-clicked", mouse.click,
                                    (Button.right, 1))}[action]
            # v5.48 (programme item 26): mouse.click() presses and
            # releases inside one dispatch, so the registry entry lives
            # only for the call's duration — a trip (or a crash)
            # mid-click still finds the button tracked and
            # releases it; a completed click unregisters.
            _note_input_pressed("button", verb[2][0])
            # Command Deck Phase F: input held around the click,
            # plus the overlay chip (named control when the receipt
            # identified one, else the button). A failed click
            # releases the hold and shows no chip.
            try:
                from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

                _prod.emit_input_acquired(source="control_mouse")
            except Exception:  # noqa: BLE001 — cosmetic channel, never break
                pass
            try:
                verb[1](*verb[2])
            except Exception:
                # A failed click may have left the button down —
                # the entry STAYS tracked so a failsafe trip
                # releases it; the outer handler reports the error.
                try:
                    from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

                    _prod.emit_input_released(source="control_mouse")
                except Exception:  # noqa: BLE001 — cosmetic channel, never break
                    pass
                raise
            else:
                _note_input_released("button", verb[2][0])
                try:
                    from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

                    _prod.emit_input_released(source="control_mouse")
                    chip_label = {"click": "left",
                                  "double_click": "left",
                                  "right_click": "right"}[action]
                    if id_note.startswith(' That point is the "'):
                        rest = id_note[len(' That point is the "'):]
                        if '"' in rest:
                            chip_label = rest.split('"', 1)[0] or chip_label
                    _prod.emit_agent_action(
                        "click", label=chip_label,
                        x=int(landing[0]) if landing is not None else 0,
                        y=int(landing[1]) if landing is not None else 0)
                except Exception:  # noqa: BLE001 — cosmetic channel, never break
                    pass
            if _foreground_elevated() is True:
                return (
                    f"{verb[0]}{note}, but the input could not be "
                    "delivered to the elevated window in front: "
                    "Windows drops synthetic input sent to an "
                    "elevated process from a non-elevated app."
                )
            return f"{verb[0]}{note}." + _receipt()
        # scroll — clamped to a sane range (audit_hands leftover):
        # a raw pass-through let amount=100000 dispatch as-is, which
        # on backends where a scroll is repeated wheel clicks is a
        # long hang. Anything beyond ±50 steps is almost certainly a
        # mistake, so clamp it and SAY so.
        steps = int(amount) if amount is not None else 3
        clamped_steps = max(-50, min(50, steps))
        # Command Deck Phase F: input held around the scroll, plus
        # the overlay chip (direction only). A failed scroll
        # releases the hold and shows no chip.
        try:
            from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

            _prod.emit_input_acquired(source="control_mouse")
        except Exception:  # noqa: BLE001 — cosmetic channel, never break
            pass
        try:
            mouse.scroll(0, clamped_steps)
        except Exception:
            try:
                from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

                _prod.emit_input_released(source="control_mouse")
            except Exception:  # noqa: BLE001 — cosmetic channel, never break
                pass
            raise
        else:
            try:
                from .. import state_bus_producers as _prod  # Phase 3 D2b: state_bus_producers stays flat in core/

                _prod.emit_input_released(source="control_mouse")
                _prod.emit_agent_action(
                    "scroll", label="up" if clamped_steps > 0 else "down")
            except Exception:  # noqa: BLE001 — cosmetic channel, never break
                pass
        # R1b: a scroll has no position to read back — the wheel
        # event was dispatched, and whether the page moved cannot
        # be observed from here. Mark it honestly unverified.
        from .. import tool_outcome as _outcome  # R1b: seam wiring

        if clamped_steps != steps:
            return _outcome.unverified(
                f"Scrolled by {clamped_steps} step(s) "
                f"(asked for {steps} — clamped to the ±50 range). "
                "(Scroll dispatched; the page position was not re-read.)",
                "no position read-back after the scroll")
        return _outcome.unverified(
            f"Scrolled by {steps} step(s). "
            "(Scroll dispatched; the page position was not re-read.)",
            "no position read-back after the scroll")
    except Exception as e:  # noqa: BLE001
        return f"Could not control the mouse (no display / input access on this system?): {e}"
    finally:
        _end_assistant_gesture()
